"""Write a CheckResult as CSV: one row per line in a duplicate group."""

import csv
from collections.abc import Iterator
from typing import Any, TextIO

from echo_check.engine import CheckResult

# Characters that make Excel (and other spreadsheets) treat a cell as a formula.
FORMULA_CHARS = ("=", "+", "-", "@", "\t", "\r")

FIXED_COLUMNS = ["rule", "group", "line"]


def safe_cell(value: Any) -> Any:
    """Make one value safe for a CSV cell.

    None becomes "". Text that starts with a formula character gets a leading
    "'" so a spreadsheet shows it as text instead of running it. Numbers pass
    through unchanged, so a negative amount stays a number.
    """
    if value is None:
        return ""
    if isinstance(value, str) and value.startswith(FORMULA_CHARS):
        return "'" + value
    return value


def key_columns(result: CheckResult) -> list[str]:
    """Every key field name across all rules, in first-seen order, no repeats."""
    seen: dict[str, None] = {}
    for rule in result.rules:
        for group in rule.groups:
            for name in group.key:
                seen[name] = None
    return list(seen)


def iter_rows(result: CheckResult, columns: list[str]) -> Iterator[dict[str, Any]]:
    """Yield one row per duplicate line, with groups numbered from 1 per rule.

    A rule that doesn't use a key field leaves that column empty.
    """
    for rule in result.rules:
        for group_number, group in enumerate(rule.groups, start=1):
            for line in group.lines:
                row: dict[str, Any] = {
                    "rule": safe_cell(rule.name),
                    "group": group_number,
                    "line": line,
                }
                for name in columns:
                    row[name] = safe_cell(group.key.get(name))
                yield row


def write_csv(result: CheckResult, stream: TextIO) -> None:
    """Write the header and one row per duplicate line to `stream`.

    Open the file with newline="" so the csv module controls line endings.
    """
    columns = key_columns(result)
    writer = csv.DictWriter(stream, fieldnames=FIXED_COLUMNS + columns, restval="")
    writer.writeheader()
    writer.writerows(iter_rows(result, columns))
