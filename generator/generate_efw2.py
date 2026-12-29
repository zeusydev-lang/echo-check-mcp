#!/usr/bin/env python3
"""Generate synthetic SSA EFW2 (Form W-2) wage files with planted duplicates.

All data is fake. SSNs come from the 900-999 range, which SSA never issues.
For each run it writes two files:
  <out>.efw2          the fixed-width file (every record is 512 characters)
  <out>.answers.json  the answer key: every planted duplicate and its line numbers

Record sequence (SSA Publication 42-007, simplified):
  RA submitter, then for each employer: RE employer, RW employee wage records,
  RT totals. RF final record at the end. Lines end in CRLF.

Only the RW fields that configs/efw2_w2.yaml reads, plus a few for realism,
are filled. Other positions are blanks or zeros.

Usage:
  uv run python generator/generate_efw2.py --out data/sample_w2 --seed 42
"""

import argparse
import copy
import json
import random
from pathlib import Path

RECORD_LENGTH = 512
TAX_YEAR = "2026"
SOCIAL_SECURITY_RATE = 0.062
MEDICARE_RATE = 0.0145

FIRST_NAMES = [
    "AVA", "LIAM", "NOAH", "EMMA", "OLIVIA", "MASON", "MIA", "LUCAS", "ARJUN",
    "PRIYA", "SOFIA", "ETHAN", "CHLOE", "DIEGO", "HANA", "OMAR", "LEILA", "KAI",
    "NINA", "RAVI", "ZOE", "LEO", "MAYA", "IVAN", "ANIKA", "SAM", "ELLA", "JADE",
]
LAST_NAMES = [
    "SMITH", "GARCIA", "NGUYEN", "PATEL", "KIM", "JOHNSON", "LOPEZ", "MENON",
    "BROWN", "DAVIS", "MARTIN", "WILSON", "CHEN", "TAYLOR", "SINGH", "WRIGHT",
    "NAIR", "KHAN", "ROSSI", "MOORE", "CLARK", "HALL", "YOUNG", "REYES",
]
STREETS = ["MAIN ST", "OAK AVE", "PINE RD", "LAKE DR", "HILL ST", "PARK AVE", "ELM ST"]
CITIES = [("SPRINGFIELD", "IL", "62701"), ("AUSTIN", "TX", "73301"), ("SALEM", "OR", "97301"),
          ("DOVER", "DE", "19901"), ("MADISON", "WI", "53701")]
EMPLOYER_NAMES = ["ECHO CHECK DEMO CO", "SAMPLE WIDGETS INC", "TEST FOODS LLC",
                  "PLACEHOLDER LOGISTICS", "EXAMPLE HEALTH GROUP"]


# ---------- field helpers ----------

def alpha(value, length):
    """Left-justify text and pad with spaces (alphanumeric EFW2 fields)."""
    return str(value)[:length].ljust(length)


def num(value, length):
    """Right-justify a number and pad with zeros (numeric and money fields)."""
    text = str(value)
    if len(text) > length:
        raise ValueError(f"{value} does not fit in {length} digits")
    return text.rjust(length, "0")


def checked(line):
    """Make sure a record is exactly 512 characters."""
    if len(line) != RECORD_LENGTH:
        raise ValueError(f"record is {len(line)} chars, expected {RECORD_LENGTH}: {line[:20]!r}")
    return line


def pad(line):
    """Fill the rest of a record with blanks, up to 512 characters."""
    return checked(line.ljust(RECORD_LENGTH))


# ---------- record builders ----------

def submitter_record(ein):
    return pad(
        "RA"                              # 1-2     record identifier
        + ein                             # 3-11    submitter EIN
        + alpha("ECHOCHK1", 8)            # 12-19   user ID
        + alpha("", 4)                    # 20-23   software vendor code
        + alpha("", 5)                    # 24-28   blank
        + "0"                             # 29      resub indicator
        + alpha("", 6)                    # 30-35   resub WFID
        + "99"                            # 36-37   software code (in-house)
        + alpha("ECHO CHECK DEMO SUBMITTER", 57)  # 38-94 company name
    )


def employer_record(employer):
    city, state, zip_code = employer["city"]
    return pad(
        "RE"                              # 1-2     record identifier
        + TAX_YEAR                        # 3-6     tax year
        + " "                             # 7       agent indicator code
        + employer["ein"]                 # 8-16    employer EIN (the batch id)
        + alpha("", 9)                    # 17-25   agent for EIN
        + "0"                             # 26      terminating business indicator
        + alpha("", 4)                    # 27-30   establishment number
        + alpha("", 9)                    # 31-39   other EIN
        + alpha(employer["name"], 57)     # 40-96   employer name
        + alpha(employer["street"], 22)   # 97-118  location address
        + alpha("", 22)                   # 119-140 delivery address
        + alpha(city, 22)                 # 141-162 city
        + state                           # 163-164 state
        + zip_code                        # 165-169 ZIP code
    )


def wage_record(w):
    """RW record. Positions match configs/efw2_w2.yaml."""
    city, state, zip_code = w["city"]
    return pad(
        "RW"                              # 1-2     record identifier
        + w["ssn"]                        # 3-11    SSN
        + alpha(w["first"], 15)           # 12-26   first name
        + alpha("", 15)                   # 27-41   middle name
        + alpha(w["last"], 20)            # 42-61   last name
        + alpha("", 4)                    # 62-65   suffix
        + alpha("", 22)                   # 66-87   location address
        + alpha(w["street"], 22)          # 88-109  delivery address
        + alpha(city, 22)                 # 110-131 city
        + state                           # 132-133 state
        + zip_code                        # 134-138 ZIP code
        + alpha("", 4)                    # 139-142 ZIP extension
        + alpha("", 5)                    # 143-147 blank
        + alpha("", 23)                   # 148-170 foreign state/province
        + alpha("", 15)                   # 171-185 foreign postal code
        + alpha("", 2)                    # 186-187 country code
        + num(w["wages"], 11)             # 188-198 Box 1 wages, tips, other
        + num(w["federal"], 11)           # 199-209 Box 2 federal income tax
        + num(w["ss_wages"], 11)          # 210-220 Box 3 Social Security wages
        + num(w["ss_tax"], 11)            # 221-231 Box 4 Social Security tax
        + num(w["medicare_wages"], 11)    # 232-242 Box 5 Medicare wages
        + num(w["medicare_tax"], 11)      # 243-253 Box 6 Medicare tax
    )


def total_record(employees):
    return pad(
        "RT"                                                # 1-2     record identifier
        + num(len(employees), 7)                            # 3-9     number of RW records
        + num(sum(w["wages"] for w in employees), 15)       # 10-24   total wages
        + num(sum(w["federal"] for w in employees), 15)     # 25-39   total federal tax
        + num(sum(w["ss_wages"] for w in employees), 15)    # 40-54   total SS wages
        + num(sum(w["ss_tax"] for w in employees), 15)      # 55-69   total SS tax
        + num(sum(w["medicare_wages"] for w in employees), 15)  # 70-84 total Medicare wages
        + num(sum(w["medicare_tax"] for w in employees), 15)    # 85-99 total Medicare tax
    )


def final_record(employee_count):
    return pad(
        "RF"                              # 1-2     record identifier
        + alpha("", 5)                    # 3-7     blank
        + num(employee_count, 9)          # 8-16    total number of RW records
    )


# ---------- synthetic data ----------

class Generator:
    def __init__(self, seed):
        self.rng = random.Random(seed)
        self.uid = 0
        self.used_ssns = set()
        self.used_eins = set()

    def next_uid(self):
        self.uid += 1
        return self.uid

    def unique(self, used, make):
        while True:
            value = make()
            if value not in used:
                used.add(value)
                return value

    def new_ssn(self):
        """A fake SSN: area 900-999 is never issued by SSA."""
        r = self.rng
        return self.unique(
            self.used_ssns,
            lambda: f"{r.randint(900, 999)}{r.randint(1, 99):02d}{r.randint(1, 9999):04d}",
        )

    def new_employer(self, number):
        r = self.rng
        # Include one leading-zero EIN in every sample.
        prefix = r.randint(1, 6) if number == 1 else r.randint(10, 99)
        return {
            "ein": self.unique(self.used_eins, lambda: f"{prefix:02d}{r.randint(0, 9_999_999):07d}"),
            "name": EMPLOYER_NAMES[(number - 1) % len(EMPLOYER_NAMES)],
            "street": f"{r.randint(1, 9999)} {r.choice(STREETS)}",
            "city": r.choice(CITIES),
            "employees": [],
        }

    def new_employee(self):
        r = self.rng
        employee = {
            "uid": self.next_uid(),
            "ssn": self.new_ssn(),
            "first": r.choice(FIRST_NAMES),
            "last": r.choice(LAST_NAMES),
            "street": f"{r.randint(1, 9999)} {r.choice(STREETS)}",
            "city": r.choice(CITIES),
        }
        set_wages(employee, r.randint(20_000_00, 150_000_00), r.uniform(0.10, 0.22))
        return employee

    def clone(self, employee):
        dup = copy.deepcopy(employee)
        dup["uid"] = self.next_uid()
        return dup

    def new_address(self, employee):
        """Change the delivery address, so the line differs but the W-2 doesn't."""
        r = self.rng
        while True:
            street = f"{r.randint(1, 9999)} {r.choice(STREETS)}"
            if street != employee["street"]:
                employee["street"] = street
                return


def set_wages(employee, wages, federal_rate):
    """Set Box 1 and derive the other boxes from it (all in cents)."""
    employee["wages"] = wages
    employee["federal"] = round(wages * federal_rate)
    employee["ss_wages"] = wages
    employee["ss_tax"] = round(wages * SOCIAL_SECURITY_RATE)
    employee["medicare_wages"] = wages
    employee["medicare_tax"] = round(wages * MEDICARE_RATE)


def change_wages(employee, delta):
    """Move Box 1 by delta cents, keeping the same withholding rate."""
    rate = employee["federal"] / employee["wages"]
    set_wages(employee, max(1, employee["wages"] + delta), rate)


def insert_after(employees, original, dup, rng):
    """Insert dup somewhere after the original, in the same employer block."""
    start = employees.index(original) + 1
    employees.insert(rng.randint(start, len(employees)), dup)


def build(args):
    g = Generator(args.seed)
    r = g.rng
    submitter_ein = f"{r.randint(10, 99)}{r.randint(0, 9_999_999):07d}"
    employers = [g.new_employer(n) for n in range(1, args.employers + 1)]
    for employer in employers:
        employer["employees"] = [g.new_employee() for _ in range(args.employees)]

    # Pick distinct originals so planted groups never overlap.
    pool = [(e, w) for e in employers for w in e["employees"]]
    r.shuffle(pool)
    planted = []
    not_duplicates = []

    def take():
        return pool.pop()

    # Control case (not a duplicate): one person works for two employers, so
    # the same SSN appears under two EINs with different wages. same_ssn keys
    # on _batch, so it must not flag this.
    control = None
    if len(employers) >= 2:
        first_employer, person = take()
        second_employer = r.choice([e for e in employers if e is not first_employer])
        control = g.clone(person)
        change_wages(control, r.choice([-1, 1]) * r.randint(1_000_00, 10_000_00))
        second_employer["employees"].append(control)
        not_duplicates.append({"type": "cross_employer_ssn", "original": person["uid"],
                               "other": control["uid"],
                               "rule": "same SSN under two employers: legitimate, not flagged"})

    for _ in range(args.dupes):
        # 1. exact_line: the same RW record twice
        employer, orig = take()
        dup = g.clone(orig)
        insert_after(employer["employees"], orig, dup, r)
        planted.append({"type": "exact_line", "original": orig["uid"], "duplicates": [dup["uid"]],
                        "rule": "identical RW record"})

        # 2. same_w2: same SSN, wages and withholding, different address
        employer, orig = take()
        dup = g.clone(orig)
        g.new_address(dup)
        insert_after(employer["employees"], orig, dup, r)
        planted.append({"type": "same_w2", "original": orig["uid"], "duplicates": [dup["uid"]],
                        "rule": "same ssn + wages + federal_tax_withheld"})

        # 3. same_ssn: same SSN under the same employer, clearly different wages
        employer, orig = take()
        dup = g.clone(orig)
        change_wages(dup, r.choice([-1, 1]) * r.randint(1_000_00, 10_000_00))
        insert_after(employer["employees"], orig, dup, r)
        planted.append({"type": "same_ssn", "original": orig["uid"], "duplicates": [dup["uid"]],
                        "rule": "same ssn twice under one employer"})

        # 4. near_wages: a corrected record added without removing the original
        employer, orig = take()
        dup = g.clone(orig)
        delta = r.choice([-1, 1]) * r.randint(1, 500)  # up to $5.00
        change_wages(dup, delta)
        insert_after(employer["employees"], orig, dup, r)
        planted.append({"type": "near_wages", "original": orig["uid"], "duplicates": [dup["uid"]],
                        "rule": f"same ssn + last_name, wages differ by {abs(delta)} cents"})

    # ---------- assemble the file ----------
    lines = [submitter_record(submitter_ein)]
    line_of = {}
    for employer in employers:
        lines.append(employer_record(employer))
        for w in employer["employees"]:
            lines.append(wage_record(w))
            line_of[w["uid"]] = len(lines)  # 1-based line number
        lines.append(total_record(employer["employees"]))
    employee_count = sum(len(e["employees"]) for e in employers)
    lines.append(final_record(employee_count))

    # ---------- answer key with line numbers ----------
    answers = [{
        "type": p["type"], "rule": p["rule"],
        "original_line": line_of[p["original"]],
        "duplicate_lines": [line_of[u] for u in p["duplicates"]],
    } for p in planted]
    controls = [{
        "type": c["type"], "rule": c["rule"],
        "lines": sorted([line_of[c["original"]], line_of[c["other"]]]),
    } for c in not_duplicates]

    key = {
        "seed": args.seed,
        "record_length": RECORD_LENGTH,
        "total_lines": len(lines),
        "employers": len(employers),
        "employer_eins": [e["ein"] for e in employers],
        "wage_records": employee_count,
        "planted_count": len(answers),
        "planted": answers,
        "not_duplicates": controls,
    }
    return lines, key


def main():
    parser = argparse.ArgumentParser(description="Generate a synthetic EFW2 (W-2) file with planted duplicates.")
    parser.add_argument("--out", default="data/sample_w2", help="output path without extension")
    parser.add_argument("--employers", type=int, default=3, help="number of employers (RE records)")
    parser.add_argument("--employees", type=int, default=8, help="employees per employer before duplicates")
    parser.add_argument("--dupes", type=int, default=1, help="how many of each duplicate type to plant")
    parser.add_argument("--seed", type=int, default=42, help="random seed (same seed = same file)")
    args = parser.parse_args()

    needed = 4 * args.dupes + (1 if args.employers >= 2 else 0)
    if args.employers * args.employees < needed:
        parser.error(f"need at least {needed} employees in total to plant every case")

    lines, key = build(args)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # EFW2 records end in CR LF. newline="" writes them exactly as given.
    out.with_suffix(".efw2").write_text("\r\n".join(lines) + "\r\n", encoding="ascii", newline="")
    out.with_suffix(".answers.json").write_text(json.dumps(key, indent=2), encoding="utf-8")
    print(f"Wrote {out.with_suffix('.efw2')} ({key['total_lines']} lines, "
          f"{key['wage_records']} wage records, {key['planted_count']} planted duplicates)")
    print(f"Wrote {out.with_suffix('.answers.json')}")


if __name__ == "__main__":
    main()
