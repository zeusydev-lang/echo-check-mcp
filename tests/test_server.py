"""Tests for the MCP server: file access, config names, size caps and the tools."""

import json
import os
from datetime import datetime
from pathlib import Path

import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

from echo_check.config import load_config
from echo_check.engine import check_file
from echo_check.server import (
    ALLOWED_DIRS_VAR,
    OUTPUT_DIR_VAR,
    allowed_dirs,
    cap_result,
    export_file_name,
    find_config_path,
    output_dir,
    resolve_allowed_file,
    save_csv,
    server,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
SAMPLE = DATA_DIR / "sample.ach"
SAMPLE_W2 = DATA_DIR / "sample_w2.efw2"
NACHA_CONFIG = PROJECT_ROOT / "configs" / "nacha.yaml"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def allow_data_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ALLOWED_DIRS_VAR, str(DATA_DIR))


# ---------- which files may be read ----------


def test_unset_variable_allows_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ALLOWED_DIRS_VAR, raising=False)

    with pytest.raises(ToolError, match=ALLOWED_DIRS_VAR):
        resolve_allowed_file(str(SAMPLE), allowed_dirs())


def test_several_folders_are_split(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ALLOWED_DIRS_VAR, f"{DATA_DIR}{os.pathsep}{tmp_path}")

    assert allowed_dirs() == [DATA_DIR.resolve(), tmp_path.resolve()]


def test_file_inside_an_allowed_folder() -> None:
    assert resolve_allowed_file(str(SAMPLE), [DATA_DIR]) == SAMPLE.resolve()


def test_file_outside_is_refused() -> None:
    with pytest.raises(ToolError, match="not inside an allowed folder"):
        resolve_allowed_file(str(NACHA_CONFIG), [DATA_DIR])


def test_dot_dot_cannot_escape() -> None:
    sneaky = str(DATA_DIR / ".." / "configs" / "nacha.yaml")

    with pytest.raises(ToolError, match="not inside an allowed folder"):
        resolve_allowed_file(sneaky, [DATA_DIR])


def test_missing_file_inside_allowed_folder() -> None:
    with pytest.raises(ToolError, match="file not found"):
        resolve_allowed_file(str(DATA_DIR / "nope.ach"), [DATA_DIR])


# ---------- config names ----------


def test_known_config_name() -> None:
    assert find_config_path("nacha").name == "nacha.yaml"


@pytest.mark.parametrize("name", ["missing", "../configs/nacha", "nacha.yaml", str(NACHA_CONFIG)])
def test_only_listed_config_names_are_accepted(name: str) -> None:
    with pytest.raises(ToolError, match="Unknown config"):
        find_config_path(name)


# ---------- size cap ----------


def test_cap_keeps_totals_and_marks_truncation() -> None:
    result = check_file(SAMPLE, load_config(NACHA_CONFIG))

    capped = cap_result(result, max_groups=1)

    for full_rule, capped_rule in zip(result.rules, capped.rules):
        assert capped_rule.total_groups == len(full_rule.groups)
        assert len(capped_rule.groups) == min(1, len(full_rule.groups))
        assert capped_rule.truncated == (len(full_rule.groups) > 1)
    assert capped.stats == result.stats


# ---------- the tools, through a real MCP client ----------


@pytest.mark.anyio
async def test_lists_the_tools() -> None:
    async with Client(server) as client:
        tools = await client.list_tools()

    assert sorted(tool.name for tool in tools.tools) == [
        "check_and_summarize", "check_duplicates", "describe_layout",
        "export_duplicates_csv", "list_configs",
    ]


@pytest.mark.anyio
async def test_list_configs() -> None:
    async with Client(server) as client:
        result = await client.call_tool("list_configs", {})

    infos = {info["config_name"]: info for info in result.structured_content["result"]}
    assert list(infos) == ["efw2_w2", "nacha"]  # sorted by name
    assert infos["nacha"]["layout_name"] == "nacha_entry"
    assert infos["efw2_w2"]["layout_name"] == "efw2_w2"


@pytest.mark.anyio
async def test_describe_layout() -> None:
    async with Client(server) as client:
        result = await client.call_tool("describe_layout", {"config_name": "nacha"})

    layout = result.structured_content
    assert layout["record_length"] == 94
    sensitive = [field["name"] for field in layout["fields"] if field["sensitive"]]
    assert sensitive == ["account", "individual_id", "name"]


@pytest.mark.anyio
async def test_describe_efw2_layout() -> None:
    async with Client(server) as client:
        result = await client.call_tool("describe_layout", {"config_name": "efw2_w2"})

    layout = result.structured_content
    assert layout["record_length"] == 512
    sensitive = [field["name"] for field in layout["fields"] if field["sensitive"]]
    assert sensitive == ["ssn", "first_name", "last_name"]


@pytest.mark.anyio
async def test_check_duplicates_on_efw2(allow_data_dir: None) -> None:
    arguments = {"file_path": str(SAMPLE_W2), "config_name": "efw2_w2"}
    async with Client(server) as client:
        result = await client.call_tool("check_duplicates", arguments)

    assert not result.is_error
    rules = {rule["name"]: rule for rule in result.structured_content["rules"]}
    assert list(rules) == ["exact_line", "same_w2", "same_ssn", "near_wages"]
    assert all(rule["total_groups"] > 0 for rule in rules.values())


@pytest.mark.anyio
async def test_check_duplicates_finds_every_rule(allow_data_dir: None) -> None:
    arguments = {"file_path": str(SAMPLE), "config_name": "nacha"}
    async with Client(server) as client:
        result = await client.call_tool("check_duplicates", arguments)

    assert not result.is_error
    rules = {rule["name"]: rule for rule in result.structured_content["rules"]}
    assert list(rules) == ["exact_line", "trace_number", "same_payment", "near_amount"]
    assert all(rule["total_groups"] > 0 for rule in rules.values())


@pytest.mark.anyio
async def test_disallowed_file_is_an_error(allow_data_dir: None) -> None:
    arguments = {"file_path": str(NACHA_CONFIG), "config_name": "nacha"}
    async with Client(server) as client:
        result = await client.call_tool("check_duplicates", arguments)

    assert result.is_error
    assert "not inside an allowed folder" in result.content[0].text


@pytest.mark.anyio
async def test_max_groups_is_limited(allow_data_dir: None) -> None:
    arguments = {"file_path": str(SAMPLE), "config_name": "nacha", "max_groups": 1000}
    async with Client(server) as client:
        result = await client.call_tool("check_duplicates", arguments)

    assert result.is_error


@pytest.mark.anyio
async def test_no_sensitive_value_leaves_the_server(allow_data_dir: None) -> None:
    config = load_config(NACHA_CONFIG)
    sensitive_values = set()
    for line in SAMPLE.read_text(encoding="ascii").splitlines():
        if not line.startswith("6"):
            continue
        for spec in config.fields:
            value = line[spec.start - 1 : spec.end].strip()
            if spec.sensitive and len(value) > 4:
                sensitive_values.add(value)
    assert sensitive_values  # the test must actually check something

    arguments = {"file_path": str(SAMPLE), "config_name": "nacha", "max_groups": 100}
    async with Client(server) as client:
        result = await client.call_tool("check_duplicates", arguments)

    output = json.dumps(result.structured_content) + result.content[0].text
    leaked = [value for value in sensitive_values if value in output]
    assert leaked == []


# ---------- CSV export: where files may be written ----------


@pytest.fixture
def output_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    folder = tmp_path / "exports"
    folder.mkdir()
    monkeypatch.setenv(OUTPUT_DIR_VAR, str(folder))
    return folder


def test_unset_output_dir_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(OUTPUT_DIR_VAR, raising=False)

    with pytest.raises(ToolError, match=OUTPUT_DIR_VAR):
        output_dir()


def test_missing_output_dir_refuses(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(OUTPUT_DIR_VAR, str(tmp_path / "not_there"))

    with pytest.raises(ToolError, match="doesn't exist"):
        output_dir()
    assert not (tmp_path / "not_there").exists()  # the server doesn't create folders


def test_export_file_name_uses_only_safe_characters() -> None:
    now = datetime(2026, 11, 22, 9, 5, 7)

    assert export_file_name(Path("sample.ach"), "nacha", now) == "sample-nacha-20261122-090507"
    assert export_file_name(Path("../we ird;$name.ach"), "nacha", now) == (
        "we_ird__name-nacha-20261122-090507"
    )


def test_save_csv_never_overwrites(tmp_path: Path) -> None:
    result = check_file(SAMPLE, load_config(NACHA_CONFIG), mask=True)
    taken = tmp_path / "out.csv"
    taken.write_text("keep me", encoding="utf-8")

    first = save_csv(result, tmp_path, "out")
    second = save_csv(result, tmp_path, "out")

    assert taken.read_text(encoding="utf-8") == "keep me"
    assert [first.name, second.name] == ["out-2.csv", "out-3.csv"]


def test_failed_write_leaves_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_write(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("echo_check.export.write_csv", broken_write)
    result = check_file(SAMPLE, load_config(NACHA_CONFIG), mask=True)

    with pytest.raises(OSError, match="disk full"):
        save_csv(result, tmp_path, "out")
    assert list(tmp_path.iterdir()) == []


# ---------- CSV export: the tool, through a real MCP client ----------


@pytest.mark.anyio
async def test_export_writes_a_masked_csv(allow_data_dir: None, output_folder: Path) -> None:
    arguments = {"file_path": str(SAMPLE), "config_name": "nacha"}
    async with Client(server) as client:
        result = await client.call_tool("export_duplicates_csv", arguments)

    assert not result.is_error
    saved = Path(result.structured_content["saved_path"])
    assert saved.parent == output_folder.resolve()
    assert saved.name.startswith("sample-nacha-")
    text = saved.read_text(encoding="utf-8")
    assert text.startswith("rule,group,line")
    assert result.structured_content["row_count"] == 28
    assert result.structured_content["groups_per_rule"]["same_payment"] == 10
    assert "rule,group,line" not in result.content[0].text  # the CSV itself isn't returned

    config = load_config(NACHA_CONFIG)
    for line in SAMPLE.read_text(encoding="ascii").splitlines():
        if line.startswith("6"):
            for spec in config.fields:
                value = line[spec.start - 1 : spec.end].strip()
                if spec.sensitive and len(value) > 4:
                    assert value not in text


@pytest.mark.anyio
async def test_export_refused_without_output_dir(
    allow_data_dir: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(OUTPUT_DIR_VAR, raising=False)
    arguments = {"file_path": str(SAMPLE), "config_name": "nacha"}
    async with Client(server) as client:
        result = await client.call_tool("export_duplicates_csv", arguments)

    assert result.is_error
    assert OUTPUT_DIR_VAR in result.content[0].text


@pytest.mark.anyio
async def test_export_still_limits_what_it_reads(
    allow_data_dir: None, output_folder: Path
) -> None:
    arguments = {"file_path": str(NACHA_CONFIG), "config_name": "nacha"}
    async with Client(server) as client:
        result = await client.call_tool("export_duplicates_csv", arguments)

    assert result.is_error
    assert "not inside an allowed folder" in result.content[0].text
    assert list(output_folder.iterdir()) == []


@pytest.mark.anyio
async def test_export_takes_no_path_argument() -> None:
    """The assistant can't choose where the file goes."""
    async with Client(server) as client:
        tools = await client.list_tools()

    [tool] = [tool for tool in tools.tools if tool.name == "export_duplicates_csv"]
    assert set(tool.input_schema["properties"]) == {"file_path", "config_name"}


# ---------- tool descriptions (what the assistant reads in tools/list) ----------


@pytest.mark.anyio
async def test_every_tool_and_parameter_is_described() -> None:
    """A new tool or parameter without a description fails here."""
    async with Client(server) as client:
        tools = await client.list_tools()

    missing = []
    for tool in tools.tools:
        if not (tool.description or "").strip():
            missing.append(tool.name)
        for name, schema in tool.input_schema.get("properties", {}).items():
            if not schema.get("description", "").strip():
                missing.append(f"{tool.name}.{name}")
    assert missing == []


@pytest.mark.anyio
async def test_list_configs_output_fields_are_described() -> None:
    async with Client(server) as client:
        tools = await client.list_tools()

    [tool] = [tool for tool in tools.tools if tool.name == "list_configs"]
    info = tool.output_schema["$defs"]["ConfigInfo"]["properties"]
    assert all(field.get("description") for field in info.values())
