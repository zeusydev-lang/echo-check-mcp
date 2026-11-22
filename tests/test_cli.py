"""Tests for the `dupcheck` command."""

import csv
import io
import json
from pathlib import Path

import pytest

from echo_check.cli import EXIT_INPUT_ERROR, EXIT_OK, main

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLE = str(PROJECT_ROOT / "data" / "sample.ach")
NACHA_CONFIG = str(PROJECT_ROOT / "configs" / "nacha.yaml")


def test_json_goes_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main([SAMPLE, "--config", NACHA_CONFIG])

    result = json.loads(capsys.readouterr().out)
    assert exit_code == EXIT_OK
    assert result["config"] == "nacha_entry"
    assert result["masked"] is True
    assert [rule["name"] for rule in result["rules"]] == [
        "exact_line", "trace_number", "same_payment", "near_amount",
    ]


def test_out_writes_a_file_and_prints_a_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "results.json"

    exit_code = main([SAMPLE, "--config", NACHA_CONFIG, "--out", str(out)])

    printed = capsys.readouterr().out
    assert exit_code == EXIT_OK
    assert "near_amount: 1 group(s), 2 lines" in printed
    assert json.loads(out.read_text(encoding="utf-8"))["records_checked"] == 36


def test_out_csv_writes_one_row_per_duplicate_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "results.csv"

    exit_code = main([SAMPLE, "--config", NACHA_CONFIG, "--out", str(out)])

    assert exit_code == EXIT_OK
    assert f"Wrote {out}" in capsys.readouterr().out
    with out.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0].keys() >= {"rule", "group", "line"}
    near = [row for row in rows if row["rule"] == "near_amount"]
    assert len(near) == 2  # 1 group, 2 lines (as in the JSON test above)


def test_out_csv_is_masked(tmp_path: Path) -> None:
    """No account number from the sample file shows up in the CSV."""
    out = tmp_path / "results.CSV"  # the extension check ignores case

    main([SAMPLE, "--config", NACHA_CONFIG, "--out", str(out)])
    output = out.read_text(encoding="utf-8")

    assert output.startswith("rule,group,line")
    for line in Path(SAMPLE).read_text(encoding="ascii").splitlines():
        if line.startswith("6"):
            account = line[12:29].strip()
            assert account not in output


def read_csv(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text, newline="")))


def test_format_csv_without_out_goes_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main([SAMPLE, "--config", NACHA_CONFIG, "--format", "csv"])

    printed = capsys.readouterr().out
    assert exit_code == EXIT_OK
    assert "\r" not in printed  # no doubled line endings on Windows
    rows = read_csv(printed)
    assert len(rows) == 28  # 2 + 4 + 20 + 2 lines in groups, as in summary_text
    assert "Checked" not in printed  # no screen summary mixed into the CSV


def test_format_wins_over_the_out_extension(tmp_path: Path) -> None:
    as_json = tmp_path / "results.csv"
    as_csv = tmp_path / "results.json"

    main([SAMPLE, "--config", NACHA_CONFIG, "--out", str(as_json), "--format", "json"])
    main([SAMPLE, "--config", NACHA_CONFIG, "--out", str(as_csv), "--format", "csv"])

    assert json.loads(as_json.read_text(encoding="utf-8"))["config"] == "nacha_entry"
    assert as_csv.read_text(encoding="utf-8").startswith("rule,group,line")


def test_unknown_format_exits_with_2() -> None:
    with pytest.raises(SystemExit) as caught:
        main([SAMPLE, "--config", NACHA_CONFIG, "--format", "xml"])
    assert caught.value.code == EXIT_INPUT_ERROR


def test_unmasked_csv_shows_full_account_numbers(capsys: pytest.CaptureFixture[str]) -> None:
    main([SAMPLE, "--config", NACHA_CONFIG, "--format", "csv", "--unmasked"])

    rows = read_csv(capsys.readouterr().out)
    accounts = {row["account"] for row in rows if row["account"]}
    assert accounts
    assert not any("*" in account for account in accounts)


def test_unmasked_flag(capsys: pytest.CaptureFixture[str]) -> None:
    main([SAMPLE, "--config", NACHA_CONFIG, "--unmasked"])

    assert json.loads(capsys.readouterr().out)["masked"] is False


def test_masked_output_has_no_full_account_numbers(capsys: pytest.CaptureFixture[str]) -> None:
    """No account number from the sample file shows up in masked output."""
    main([SAMPLE, "--config", NACHA_CONFIG])
    output = capsys.readouterr().out

    for line in Path(SAMPLE).read_text(encoding="ascii").splitlines():
        if line.startswith("6"):
            account = line[12:29].strip()
            assert account not in output


def test_bad_config_exits_with_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = tmp_path / "bad.yaml"
    config.write_text("name: x\n", encoding="utf-8")

    exit_code = main([SAMPLE, "--config", str(config)])

    assert exit_code == EXIT_INPUT_ERROR
    assert "problem(s) in config" in capsys.readouterr().err


def test_missing_file_exits_with_2(capsys: pytest.CaptureFixture[str]) -> None:
    exit_code = main(["no_such_file.ach", "--config", NACHA_CONFIG])

    assert exit_code == EXIT_INPUT_ERROR
    assert "file not found" in capsys.readouterr().err


def test_missing_config_argument_exits_with_2() -> None:
    with pytest.raises(SystemExit) as caught:
        main([SAMPLE])
    assert caught.value.code == EXIT_INPUT_ERROR
