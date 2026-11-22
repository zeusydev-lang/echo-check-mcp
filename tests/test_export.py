"""Tests for writing results as CSV."""

import csv
import io

from echo_check.engine import CheckResult, Group, RuleResult
from echo_check.export import iter_rows, key_columns, safe_cell, write_csv


def make_result(*rules: RuleResult) -> CheckResult:
    """A CheckResult with only `rules` filled in, which is all the export reads."""
    return CheckResult.model_construct(rules=list(rules))


def rule(name: str, *groups: Group) -> RuleResult:
    return RuleResult(name=name, description=None, groups=list(groups))


def read_back(result: CheckResult) -> list[dict[str, str]]:
    stream = io.StringIO(newline="")
    write_csv(result, stream)
    stream.seek(0)
    return list(csv.DictReader(stream))


def test_safe_cell_guards_formula_text() -> None:
    for text in ["=SUM(A1)", "+1", "-1", "@cmd", "\tx", "\rx"]:
        assert safe_cell(text) == "'" + text


def test_safe_cell_leaves_ordinary_values_alone() -> None:
    assert safe_cell("****1409") == "****1409"
    assert safe_cell(-500) == -500
    assert safe_cell(0) == 0
    assert safe_cell(None) == ""


def test_key_columns_in_first_seen_order_without_repeats() -> None:
    result = make_result(
        rule("a", Group(key={"account": "x", "amount": 1}, lines=[1, 2])),
        rule("b", Group(key={"trace": "t", "account": "y"}, lines=[3, 4])),
    )

    assert key_columns(result) == ["account", "amount", "trace"]


def test_one_row_per_line_with_groups_numbered_per_rule() -> None:
    result = make_result(
        rule(
            "same_payment",
            Group(key={"account": "****1409"}, lines=[4, 9]),
            Group(key={"account": "****2210"}, lines=[12, 15, 20]),
        ),
        rule("trace_number", Group(key={"trace": "091000019"}, lines=[30, 31])),
    )

    rows = list(iter_rows(result, key_columns(result)))

    assert [(r["rule"], r["group"], r["line"]) for r in rows] == [
        ("same_payment", 1, 4),
        ("same_payment", 1, 9),
        ("same_payment", 2, 12),
        ("same_payment", 2, 15),
        ("same_payment", 2, 20),
        ("trace_number", 1, 30),
        ("trace_number", 1, 31),
    ]
    # A rule that doesn't use a key field leaves that column empty.
    assert rows[0]["trace"] == ""
    assert rows[-1]["account"] == ""


def test_write_csv_header_and_values() -> None:
    result = make_result(
        rule("near_amount", Group(key={"account": "****1409", "amount": 1500}, lines=[7, 8]))
    )

    rows = read_back(result)

    assert list(rows[0]) == ["rule", "group", "line", "account", "amount"]
    assert rows[0] == {
        "rule": "near_amount", "group": "1", "line": "7",
        "account": "****1409", "amount": "1500",
    }


def test_write_csv_guards_key_values_and_rule_names() -> None:
    result = make_result(rule("=bad", Group(key={"name": "=HYPERLINK(1)"}, lines=[1, 2])))

    rows = read_back(result)

    assert rows[0]["rule"] == "'=bad"
    assert rows[0]["name"] == "'=HYPERLINK(1)"


def test_rule_without_duplicates_adds_no_rows() -> None:
    result = make_result(
        rule("exact_line"),
        rule("trace_number", Group(key={"trace": "091000019"}, lines=[30, 31])),
    )

    rows = read_back(result)

    assert [row["rule"] for row in rows] == ["trace_number", "trace_number"]


def test_no_duplicates_gives_just_the_header() -> None:
    stream = io.StringIO(newline="")
    write_csv(make_result(rule("exact_line")), stream)

    assert stream.getvalue() == "rule,group,line\r\n"
