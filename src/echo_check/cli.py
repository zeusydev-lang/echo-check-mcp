"""The `dupcheck` command-line tool.

Usage:
  uv run dupcheck data/sample.ach --config configs/nacha.yaml
  uv run dupcheck data/sample.ach --config configs/nacha.yaml --out results.json
  uv run dupcheck data/sample.ach --config configs/nacha.yaml --out results.csv
  uv run dupcheck data/sample.ach --config configs/nacha.yaml --format csv

  uv run dupcheck data/sample.ach --config configs/nacha.yaml --summary

Without --out, the result goes to stdout. With --out, it goes to the file and
a short summary goes to stdout.

The format is JSON unless --format csv is given or the --out name ends in
.csv; --format always wins over the extension. CSV has one row per duplicate
line, masked the same way as JSON. Bad lines, stats and the batch breakdown
are JSON only. With --format csv and no --out, the --summary headline goes
to stderr so stdout stays pure CSV.

--summary asks Claude for a short written summary (needs ANTHROPIC_API_KEY).
Claude only sees counts and masked samples.

Exit codes: 0 = the check ran (even if it found duplicates),
            1 = the check ran, but the summary failed,
            2 = a problem with the input (missing file, bad config, bad
                arguments, missing API key).
"""

import argparse
import io
import json
import sys
from pathlib import Path
from typing import Any

import anthropic

from echo_check import export, summary
from echo_check.config import ConfigError, load_config
from echo_check.engine import CheckResult, check_file

EXIT_OK = 0
EXIT_SUMMARY_ERROR = 1
EXIT_INPUT_ERROR = 2


def build_parser() -> argparse.ArgumentParser:
    """Describe the command-line arguments."""
    parser = argparse.ArgumentParser(
        prog="dupcheck",
        description="Find duplicate records in a fixed-width file.",
    )
    parser.add_argument("file", type=Path, help="the fixed-width file to check")
    parser.add_argument("--config", type=Path, required=True, help="the YAML layout config")
    parser.add_argument(
        "--out",
        type=Path,
        help="write the result to this file instead of the screen",
    )
    parser.add_argument(
        "--format",
        choices=["json", "csv"],
        help="output format (default: csv if --out ends in .csv, otherwise json)",
    )
    parser.add_argument(
        "--unmasked",
        action="store_true",
        help="show sensitive values in full (for local investigation only)",
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help="add a short summary written by Claude (needs ANTHROPIC_API_KEY)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the `dupcheck` command and return its exit code."""
    args = build_parser().parse_args(argv)

    try:
        config = load_config(args.config)
    except ConfigError as error:
        print(error, file=sys.stderr)
        return EXIT_INPUT_ERROR

    if not args.file.is_file():
        print(f"{args.file}: file not found", file=sys.stderr)
        return EXIT_INPUT_ERROR

    if args.summary and args.unmasked:
        print("--summary can't be used with --unmasked.", file=sys.stderr)
        return EXIT_INPUT_ERROR

    result = check_file(args.file, config, mask=not args.unmasked)
    output: dict[str, Any] = result.model_dump(mode="json")
    exit_code = EXIT_OK

    if args.summary:
        summary_output, exit_code = run_summary(result)
        if summary_output is not None:
            output["summary"] = summary_output

    output_format = choose_format(args.format, args.out)
    if output_format == "csv":
        buffer = io.StringIO(newline="")
        export.write_csv(result, buffer)
        text = buffer.getvalue()
    else:
        text = json.dumps(output, indent=2) + "\n"
    headline = output["summary"]["summary"]["headline"] if "summary" in output else None

    if args.out is None:
        if output_format == "csv":
            # stdout is in text mode, which turns "\n" into the right line
            # ending itself; the csv module's "\r\n" would come out doubled.
            print(text.replace("\r\n", "\n"), end="")
            if headline is not None:
                # Keep stdout pure CSV, so the headline goes to stderr.
                print(f"Summary: {headline}", file=sys.stderr)
        else:
            print(text, end="")
    else:
        newline = "" if output_format == "csv" else None
        with args.out.open("w", newline=newline, encoding="utf-8") as stream:
            stream.write(text)
        print(summary_text(result))
        if headline is not None:
            print(f"Summary: {headline}")
        print(f"Wrote {args.out}")
    return exit_code


def choose_format(requested: str | None, out: Path | None) -> str:
    """--format wins; otherwise an --out name ending in .csv means CSV, else JSON."""
    if requested is not None:
        return requested
    if out is not None and out.suffix.lower() == ".csv":
        return "csv"
    return "json"


def run_summary(result: CheckResult) -> tuple[dict[str, Any] | None, int]:
    """Ask for the summary. Return (summary as JSON-ready dict or None, exit code)."""
    try:
        written = summary.summarize(result)
    except summary.MissingCredentialsError as error:
        print(error, file=sys.stderr)
        return None, EXIT_INPUT_ERROR
    except anthropic.AuthenticationError:
        print("Summary failed: the API key was rejected. Check ANTHROPIC_API_KEY.", file=sys.stderr)
        return None, EXIT_INPUT_ERROR
    except (anthropic.AnthropicError, summary.SummaryError) as error:
        print(f"Summary failed: {error}", file=sys.stderr)
        return None, EXIT_SUMMARY_ERROR
    return written.model_dump(mode="json"), EXIT_OK


def summary_text(result: CheckResult) -> str:
    """A few human-readable lines about the result."""
    first_line = (
        f"Checked {result.records_checked} records out of {result.total_lines} lines "
        f"in {result.file} (config {result.config}), "
        f"{result.stats.bad_line_count} bad line(s)."
    )
    lines = [first_line]
    for rule in result.rules:
        line_count = result.stats.lines_in_groups_per_rule[rule.name]
        lines.append(f"  {rule.name}: {len(rule.groups)} group(s), {line_count} lines")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
