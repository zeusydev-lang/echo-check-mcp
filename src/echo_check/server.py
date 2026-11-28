"""The echo-check MCP server: duplicate checks as tools for an AI assistant.

Run it over stdio:
  uv run echo-check-mcp

Environment variables:
  ECHO_CHECK_ALLOWED_DIRS  folders the server may read files from, separated
                           by ";" on Windows and ":" elsewhere. Required:
                           when it's unset, every file is refused.
  ECHO_CHECK_CONFIG_DIR    folder with the YAML configs (default: configs/).
  ECHO_CHECK_OUTPUT_DIR    the one folder export_duplicates_csv may write to.
                           When it's unset, exporting is refused. Every other
                           tool is read-only.

Results are always masked. The assistant sees counts, line numbers and the
last few characters of sensitive values, never full account numbers or names.
"""

import os
import re
from datetime import datetime
from pathlib import Path
from typing import Annotated

import anthropic
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from echo_check import export, summary
from echo_check.config import ConfigError, LayoutConfig, load_config
from echo_check.engine import (
    BadLine,
    BatchBreakdown,
    CheckResult,
    Group,
    Stats,
    check_file,
)
from echo_check.summary import SummaryResult

ALLOWED_DIRS_VAR = "ECHO_CHECK_ALLOWED_DIRS"
CONFIG_DIR_VAR = "ECHO_CHECK_CONFIG_DIR"
OUTPUT_DIR_VAR = "ECHO_CHECK_OUTPUT_DIR"
DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "configs"
DEFAULT_MAX_GROUPS = 20
MAX_GROUPS_LIMIT = 100
MAX_NAME_ATTEMPTS = 100
MAX_STEM_LENGTH = 50

# Parameter types with descriptions, shared so every tool describes its
# inputs the same way. The assistant reads these in each tool's input schema.
FilePath = Annotated[
    str,
    Field(
        description=(
            "Full path to the fixed-width file to check, such as an .ach or .efw2 file. "
            f"It must be inside one of the folders in {ALLOWED_DIRS_VAR}."
        )
    ),
]
ConfigName = Annotated[
    str,
    Field(
        description=(
            "A config name from list_configs, such as 'nacha' or 'efw2_w2'. "
            "A name, not a file path."
        )
    ),
]
MaxGroups = Annotated[
    int,
    Field(
        ge=1,
        le=MAX_GROUPS_LIMIT,
        description=(
            f"Most duplicate groups to return per rule (1-{MAX_GROUPS_LIMIT}). "
            "Counts and totals are always complete; `truncated` says when "
            "groups were left out."
        ),
    ),
]

server = MCPServer(
    name="echo-check",
    instructions=(
        "Finds duplicate records in fixed-width files such as NACHA (ACH) payment "
        "files and SSA EFW2 (Form W-2) wage files. "
        "Call list_configs to see the layouts, describe_layout to see fields and "
        "rules, then check_duplicates on a file for line-level groups, or "
        "check_and_summarize for a short written overview (not both). "
        "Only call export_duplicates_csv when the user asks for a file or "
        "spreadsheet; it is the one tool that writes to disk. "
        "Sensitive values are masked."
    ),
)


# ---------- result models (what the assistant receives) ----------


class ConfigInfo(BaseModel):
    """One config the server can use."""

    config_name: str = Field(description="Pass this as config_name to the other tools.")
    layout_name: str | None = Field(description="The layout's name from inside the config.")
    description: str | None = Field(description="What the config is for, if it says.")
    problem: str | None = Field(
        default=None,
        description="Set when the config file is broken: what's wrong with it. "
        "A config with a problem can't be used until it's fixed.",
    )


class CappedRule(BaseModel):
    """One rule's groups, cut to a maximum count."""

    name: str
    description: str | None
    total_groups: int
    truncated: bool
    groups: list[Group]


class CappedResult(BaseModel):
    """A check result small enough to hand to an assistant."""

    file: str
    config: str
    total_lines: int
    records_checked: int
    bad_line_count: int
    bad_lines_truncated: bool
    bad_lines: list[BadLine]
    rules: list[CappedRule]
    stats: Stats
    batches: BatchBreakdown | None


class ExportResult(BaseModel):
    """Where a CSV export was saved and what's in it."""

    saved_path: str
    row_count: int
    groups_per_rule: dict[str, int]


# ---------- which files may be read ----------


def allowed_dirs() -> list[Path]:
    """Read the allowed folders from ECHO_CHECK_ALLOWED_DIRS."""
    raw = os.environ.get(ALLOWED_DIRS_VAR, "")
    parts = [part.strip() for part in raw.split(os.pathsep)]
    return [Path(part).resolve() for part in parts if part]


def resolve_allowed_file(file_path: str, dirs: list[Path]) -> Path:
    """Return the full path of `file_path` if it's inside an allowed folder.

    The path is resolved first, so "..", relative parts and symlinks can't
    be used to step outside the allowed folders.
    """
    if not dirs:
        raise ToolError(
            f"No folders are allowed. Set {ALLOWED_DIRS_VAR} to the folders "
            "this server may read."
        )
    path = Path(file_path).expanduser().resolve()
    if not any(path.is_relative_to(folder) for folder in dirs):
        raise ToolError(f"{file_path}: not inside an allowed folder ({ALLOWED_DIRS_VAR}).")
    if not path.is_file():
        raise ToolError(f"{file_path}: file not found.")
    return path


# ---------- where exports may be written ----------


def output_dir() -> Path:
    """The one folder exports may go to, from ECHO_CHECK_OUTPUT_DIR. It must exist."""
    raw = os.environ.get(OUTPUT_DIR_VAR, "").strip()
    if not raw:
        raise ToolError(
            f"Exporting is turned off. Set {OUTPUT_DIR_VAR} to the folder this "
            "server may write CSV files to."
        )
    folder = Path(raw).expanduser().resolve()
    if not folder.is_dir():
        raise ToolError(f"{OUTPUT_DIR_VAR} is {raw}, but that folder doesn't exist.")
    return folder


def export_file_name(input_path: Path, config_name: str, now: datetime) -> str:
    """`<input name>-<config>-<YYYYMMDD-HHMMSS>`, using only safe characters.

    The server picks the name, so the assistant can't choose where to write.
    """
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", input_path.stem)[:MAX_STEM_LENGTH] or "file"
    return f"{stem}-{config_name}-{now:%Y%m%d-%H%M%S}"


def save_csv(result: CheckResult, folder: Path, base_name: str) -> Path:
    """Write the CSV to a new file in `folder`. Never overwrites a file.

    Exclusive create ("x") fails if the name is taken, so a clash gets "-2",
    "-3"... A write that fails partway leaves no half-written file behind.
    """
    for attempt in range(1, MAX_NAME_ATTEMPTS + 1):
        suffix = "" if attempt == 1 else f"-{attempt}"
        path = folder / f"{base_name}{suffix}.csv"
        try:
            stream = path.open("x", newline="", encoding="utf-8")
        except FileExistsError:
            continue
        try:
            with stream:
                export.write_csv(result, stream)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path
    raise ToolError(f"Couldn't find a free file name for {base_name}.csv in {folder}.")


# ---------- which configs exist ----------


def config_dir() -> Path:
    """The folder that holds the YAML configs."""
    return Path(os.environ.get(CONFIG_DIR_VAR) or DEFAULT_CONFIG_DIR)


def list_config_names() -> list[str]:
    """Config names are the YAML file names without ".yaml"."""
    return sorted(path.stem for path in config_dir().glob("*.yaml"))


def find_config_path(config_name: str) -> Path:
    """Turn a config name into its file. Only listed names are accepted."""
    names = list_config_names()
    if config_name not in names:
        raise ToolError(f"Unknown config {config_name!r}. Available: {', '.join(names)}.")
    return config_dir() / f"{config_name}.yaml"


def load_named_config(config_name: str) -> LayoutConfig:
    """Load a config by name, turning config problems into tool errors."""
    try:
        return load_config(find_config_path(config_name))
    except ConfigError as error:
        raise ToolError(str(error)) from error


# ---------- keeping results small ----------


def cap_result(result: CheckResult, max_groups: int) -> CappedResult:
    """Keep the first `max_groups` groups per rule (and bad lines), plus the totals."""
    rules = []
    for rule in result.rules:
        capped_rule = CappedRule(
            name=rule.name,
            description=rule.description,
            total_groups=len(rule.groups),
            truncated=len(rule.groups) > max_groups,
            groups=rule.groups[:max_groups],
        )
        rules.append(capped_rule)
    return CappedResult(
        file=result.file,
        config=result.config,
        total_lines=result.total_lines,
        records_checked=result.records_checked,
        bad_line_count=len(result.bad_lines),
        bad_lines_truncated=len(result.bad_lines) > max_groups,
        bad_lines=result.bad_lines[:max_groups],
        rules=rules,
        stats=result.stats,
        batches=result.batches,
    )


# ---------- the tools ----------


@server.tool()
def list_configs() -> list[ConfigInfo]:
    """List the layout configs this server can check files with.

    Call this first: every other tool needs a config_name from this list.
    Each entry has the config_name, the layout name and a description. If a
    config file is broken, its entry has `problem` set to what's wrong, so
    this also checks that the configs are valid. Read-only; takes no input.
    """
    infos = []
    for name in list_config_names():
        try:
            config = load_config(config_dir() / f"{name}.yaml")
        except ConfigError as error:
            infos.append(
                ConfigInfo(config_name=name, layout_name=None, description=None, problem=str(error))
            )
            continue
        infos.append(
            ConfigInfo(config_name=name, layout_name=config.name, description=config.description)
        )
    return infos


@server.tool()
def describe_layout(config_name: ConfigName) -> LayoutConfig:
    """Show how a config reads a file and what it counts as a duplicate.

    Use this before checking a file, or to explain results: it tells you
    which fields the rules compare. Returns the record length; each field's
    name, 1-based start position, length, normalization and whether it's
    sensitive (sensitive fields are masked in every result); the filter that
    picks which lines are checked; the duplicate rules and their key fields;
    and the batch header layout, if any. Read-only; doesn't open any data file.
    """
    return load_named_config(config_name)


@server.tool()
def check_duplicates(
    file_path: FilePath,
    config_name: ConfigName,
    max_groups: MaxGroups = DEFAULT_MAX_GROUPS,
) -> CappedResult:
    """Find duplicate records in a fixed-width file and return structured results.

    Use this when you need the actual duplicate groups: line numbers, masked
    keys, counts per rule. Use check_and_summarize instead when the user wants
    a plain-English overview. Do not call both for the same question.
    Read-only; sensitive values are masked. Up to `max_groups` groups per rule;
    `truncated` is true when more exist.
    """
    path = resolve_allowed_file(file_path, allowed_dirs())
    config = load_named_config(config_name)
    result = check_file(path, config, mask=True)
    return cap_result(result, max_groups)


@server.tool()
def check_and_summarize(file_path: FilePath, config_name: ConfigName) -> SummaryResult:
    """Run a fresh duplicate check on a file and return a short written summary.

    Use this when the user wants an overview (what happened, likely cause,
    next step) rather than line-level detail. It does NOT read earlier results;
    it re-checks the file itself, so there is no need to call check_duplicates
    first. Use check_duplicates when you need specific lines or groups.
    Claude sees only counts, the batch breakdown and masked samples.
    Needs ANTHROPIC_API_KEY; makes one paid LLM call.
    """
    path = resolve_allowed_file(file_path, allowed_dirs())
    config = load_named_config(config_name)
    result = check_file(path, config, mask=True)
    try:
        return summary.summarize(result)
    except summary.MissingCredentialsError as error:
        raise ToolError(str(error)) from error
    except (anthropic.AnthropicError, summary.SummaryError) as error:
        raise ToolError(f"Summary failed: {error}") from error


@server.tool()
def export_duplicates_csv(file_path: FilePath, config_name: ConfigName) -> ExportResult:
    """Check a file for duplicates and save the groups as a CSV spreadsheet.

    Only use this when the user asks for a file or spreadsheet. It is the one
    tool that writes to disk: it saves a new file in the server's output
    folder (ECHO_CHECK_OUTPUT_DIR), picks the file name itself and never
    overwrites anything. The CSV has one row per duplicate line, always
    masked. Returns the saved path and row count, not the CSV contents.
    """
    path = resolve_allowed_file(file_path, allowed_dirs())
    config = load_named_config(config_name)
    folder = output_dir()
    result = check_file(path, config, mask=True)
    saved = save_csv(result, folder, export_file_name(path, config_name, datetime.now()))
    return ExportResult(
        saved_path=str(saved),
        row_count=sum(len(group.lines) for rule in result.rules for group in rule.groups),
        groups_per_rule=result.stats.groups_per_rule,
    )


def main() -> None:
    """Start the server over stdio."""
    server.run("stdio")


if __name__ == "__main__":
    main()
