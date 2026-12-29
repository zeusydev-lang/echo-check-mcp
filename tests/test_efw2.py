"""End-to-end tests for the EFW2 (Form W-2) config and generator.

Each test generates a synthetic file, checks it with configs/efw2_w2.yaml and
compares the result with the generator's answer key.
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from echo_check.config import load_config
from echo_check.engine import CheckResult, check_file

PROJECT_ROOT = Path(__file__).resolve().parent.parent
GENERATOR = PROJECT_ROOT / "generator" / "generate_efw2.py"
EFW2_CONFIG = PROJECT_ROOT / "configs" / "efw2_w2.yaml"

# Which rule must catch each planted type.
EXPECTED_RULE = {
    "exact_line": "exact_line",
    "same_w2": "same_w2",
    "same_ssn": "same_ssn",
    "near_wages": "near_wages",
}


def generate(tmp_path: Path, *flags: str) -> tuple[Path, dict[str, Any]]:
    """Run the generator and return the .efw2 path and the parsed answer key."""
    out = tmp_path / "w2"
    command = [sys.executable, str(GENERATOR), "--out", str(out), *flags]
    subprocess.run(command, check=True, capture_output=True)
    key = json.loads(out.with_suffix(".answers.json").read_text(encoding="utf-8"))
    return out.with_suffix(".efw2"), key


def check(path: Path, mask: bool = True) -> CheckResult:
    return check_file(path, load_config(EFW2_CONFIG), mask=mask)


def groups(result: CheckResult, rule_name: str) -> list[list[int]]:
    """The line numbers of every group one rule found."""
    [rule] = [rule for rule in result.rules if rule.name == rule_name]
    return [group.lines for group in rule.groups]


@pytest.fixture
def sample(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    """Seed 42 with two of each duplicate type."""
    return generate(tmp_path, "--seed", "42", "--dupes", "2")


# ---------- the generated file ----------


def test_every_record_is_512_characters_with_crlf(sample: tuple[Path, dict[str, Any]]) -> None:
    path, key = sample
    raw = path.read_bytes()
    assert raw.endswith(b"\r\n")
    lines = raw.decode("ascii").split("\r\n")[:-1]
    assert len(lines) == key["total_lines"]
    for number, line in enumerate(lines, start=1):
        assert len(line) == 512, f"line {number} is {len(line)} characters"


def test_record_sequence(sample: tuple[Path, dict[str, Any]]) -> None:
    """RA first, RF last, and every RE block closed by an RT."""
    path, key = sample
    types = [line[:2] for line in path.read_text(encoding="ascii").splitlines()]
    assert types[0] == "RA" and types[-1] == "RF"
    assert types.count("RE") == types.count("RT") == key["employers"]
    assert types.count("RW") == key["wage_records"]


def test_ssns_are_in_the_never_issued_range(sample: tuple[Path, dict[str, Any]]) -> None:
    path, _ = sample
    for line in path.read_text(encoding="ascii").splitlines():
        if line.startswith("RW"):
            ssn = line[2:11]
            assert ssn.isdigit() and 900 <= int(ssn[:3]) <= 999, ssn


def test_totals_match_the_wage_records(sample: tuple[Path, dict[str, Any]]) -> None:
    """Each RT record's count and Box 1 total match the RW records above it."""
    path, _ = sample
    count = wages = 0
    for line in path.read_text(encoding="ascii").splitlines():
        if line.startswith("RW"):
            count += 1
            wages += int(line[187:198])
        elif line.startswith("RT"):
            assert int(line[2:9]) == count
            assert int(line[9:24]) == wages
            count = wages = 0


# ---------- the check finds what was planted ----------


def test_every_planted_duplicate_is_found_by_its_rule(sample: tuple[Path, dict[str, Any]]) -> None:
    path, key = sample
    result = check(path)
    assert result.bad_lines == []
    assert result.records_checked == key["wage_records"]
    for planted in key["planted"]:
        rule = EXPECTED_RULE[planted["type"]]
        for duplicate in planted["duplicate_lines"]:
            pair = sorted([planted["original_line"], duplicate])
            assert any(set(pair) <= set(lines) for lines in groups(result, rule)), (
                f"{rule} missed planted {planted['type']} at lines {pair}"
            )


def test_two_employers_with_one_ssn_is_not_flagged(sample: tuple[Path, dict[str, Any]]) -> None:
    """One person working for two employers is legitimate: same_ssn keys on the EIN."""
    path, key = sample
    [control] = key["not_duplicates"]
    result = check(path)
    for rule in ("exact_line", "same_w2", "same_ssn", "near_wages"):
        for lines in groups(result, rule):
            assert not set(control["lines"]) <= set(lines), f"{rule} flagged the control"


def test_same_ssn_groups_name_their_employer(sample: tuple[Path, dict[str, Any]]) -> None:
    path, key = sample
    [rule] = [rule for rule in check(path).rules if rule.name == "same_ssn"]
    assert rule.groups
    for group in rule.groups:
        assert group.key["_batch"] in key["employer_eins"]


def test_clean_file_has_no_duplicates(tmp_path: Path) -> None:
    path, key = generate(tmp_path, "--seed", "5", "--dupes", "0")
    result = check(path)
    assert key["planted"] == []
    assert all(rule.groups == [] for rule in result.rules)


def test_batches_are_employers(sample: tuple[Path, dict[str, Any]]) -> None:
    """The breakdown has one batch per employer EIN, holding every wage record."""
    path, key = sample
    assert any(ein.startswith("0") for ein in key["employer_eins"])
    result = check(path)
    assert result.batches is not None
    assert set(result.batches.records_per_batch) == set(key["employer_eins"])
    assert sum(result.batches.records_per_batch.values()) == key["wage_records"]


def test_leading_zero_ein_is_preserved_in_counts_and_group_keys(
    sample: tuple[Path, dict[str, Any]], tmp_path: Path,
) -> None:
    path, _ = sample
    lines = path.read_text(encoding="ascii").splitlines()
    header = next(line for line in lines if line.startswith("RE"))
    wage = next(line for line in lines if line.startswith("RW"))
    header = header[:7] + "041234567" + header[16:]
    example = tmp_path / "leading-zero.efw2"
    example.write_bytes(f"{header}\r\n{wage}\r\n{wage}\r\n".encode("ascii"))

    result = check(example)
    assert result.batches is not None
    assert result.batches.records_per_batch == {"041234567": 2}
    assert result.batches.groups_by_batches["same_ssn"] == {"041234567": 1}
    [rule] = [rule for rule in result.rules if rule.name == "same_ssn"]
    assert rule.groups[0].key["_batch"] == "041234567"


# ---------- privacy ----------


def test_ssns_and_names_are_masked(sample: tuple[Path, dict[str, Any]]) -> None:
    path, _ = sample
    config = load_config(EFW2_CONFIG)
    sensitive_values = set()
    for line in path.read_text(encoding="ascii").splitlines():
        if line.startswith("RW"):
            for spec in config.fields:
                value = line[spec.start - 1 : spec.end].strip()
                if spec.sensitive and len(value) > 4:
                    sensitive_values.add(value)
    assert sensitive_values  # the test must actually check something

    output = check(path).model_dump_json()
    leaked = [value for value in sensitive_values if value in output]
    assert leaked == []
