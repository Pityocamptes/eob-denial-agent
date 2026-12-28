"""Turn reviewed overrides into permanent test cases for the gate.

Usage:
    python add_cases.py                                # add new overrides from overrides.csv
    python add_cases.py --fixed "EOB_01_Acme.pdf|5"    # the saved run gets it right now, so lock it

Each case in override_cases.csv keeps its own copy of the claim line, so the gate
can tell if rebuilding the test set changed or dropped it. A new case starts as:
    known_miss   sending it to a person is allowed, a wrong action is not
Once a run gets it right, mark it:
    fixed        it has to stay right, so even sending it to a person fails the gate
"""
import argparse
import csv
import sys
from pathlib import Path

KEY = Path("denial_test_lines.csv")
OVERRIDES = Path("overrides.csv")
CASES = Path("override_cases.csv")
ANSWERS = Path("model_answers_mimo-v2.6.csv")
# Everything about the line that the rules or the model can see.
FROZEN = ["code", "description", "billed", "reason_codes", "dos", "auth_on_file", "service_urgent",
          "original_submit_date", "payer_filing_limit_days", "original_paid", "modifier_billed",
          "modifier_expected", "records_available", "remark"]
COLUMNS = ["file", "line", "status", "right_action", "agent_action", "reviewed", "note"] + FROZEN


def read(path: Path) -> dict:
    """Rows by (file, line). If a line repeats, the last one wins."""
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as f:
        return {(r["file"], r["line"]): r for r in csv.DictReader(f)}


def save(cases: dict) -> None:
    with CASES.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(cases.values())


def add(cases: dict) -> int:
    """Add each override that isn't a case yet. Returns how many need a person to sort out."""
    key, added, problems = read(KEY), 0, 0
    for ref, override in read(OVERRIDES).items():
        name, action = "|".join(ref), override["your_action"]
        if ref in cases:
            if cases[ref]["right_action"] != action:
                problems += 1
                print(f"NOT CHANGED {name}: the case says {cases[ref]['right_action']}, "
                      f"but the newer override says {action}")
        elif ref not in key:
            problems += 1
            print(f"NOT ADDED {name}: it isn't in {KEY}")
        elif action not in key[ref]["acceptable_actions"].split("|"):
            problems += 1
            print(f"NOT ADDED {name}: you chose {action}, but {KEY} accepts "
                  f"{key[ref]['acceptable_actions']}. One of them is wrong.")
        else:
            cases[ref] = {"file": ref[0], "line": ref[1], "status": "known_miss", "right_action": action,
                          "agent_action": override["agent_action"], "reviewed": override["when"][:10],
                          "note": override["note"], **{k: key[ref][k] for k in FROZEN}}
            added += 1
            print(f"Added {name}: {action}")
    save(cases)
    print(f"{added} added, {len(cases)} case(s) in {CASES}")
    return problems


def mark_fixed(cases: dict, name: str) -> int:
    file, _, line = name.partition("|")
    case, answer = cases.get((file, line)), read(ANSWERS).get((file, line))
    if case is None:
        print(f"No case for {name} in {CASES}")
        return 1
    if answer is None or answer["action"] != case["right_action"]:
        print(f"NOT CHANGED {name}: {ANSWERS} says {answer['action'] if answer else 'nothing'}, "
              f"and the right action is {case['right_action']}")
        return 1
    case["status"] = "fixed"
    save(cases)
    print(f"{name} is fixed. Any miss on it now fails the gate.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixed", metavar="REF", help='mark a case fixed, such as "EOB_01_Acme.pdf|5"')
    args = parser.parse_args()
    cases = read(CASES)
    return mark_fixed(cases, args.fixed) if args.fixed else min(add(cases), 1)


if __name__ == "__main__":
    sys.exit(main())
