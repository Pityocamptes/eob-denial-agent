"""Decide if a person's answer shows that the model made a mistake, and save it as an override.

A robot runs this after it collects the answers people gave.

Usage:
    python record_review.py --in reviews.json --overrides overrides_to_add.csv

reviews.json is a list. Each review has:
    line     the claim line, with the same fields work_line.py gets
    action   what the person chose
    known    "yes" if everything needed was already on the claim line
    note     the person's comment

Prints one result per review, in the same order: {"override": true or false, "details": "..."}
If something breaks it prints {"error": "..."} and nothing in the list should be trusted.

An override is saved only if all of these are true:
    the person says the robot could have known
    the person chose a real action, not "something else"
    the model made the decision. If a rule did, the policy needs a look instead.
Sending a line to a person because a fact was missing is the right call, so it isn't saved.
Running this twice on the same answer saves it once.
"""
import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

ACTIONS = ("post", "bill_patient", "appeal", "correct_and_resubmit", "write_off")
COLUMNS = ["when", "file", "line", "reason_code", "agent_action", "your_action", "decided_by", "note"]


def model_was_asked(line: dict) -> bool:
    """Did the model decide this line, or did a rule? Runs the real decision without the model."""
    from run_lines import decide

    class Asked(Exception):
        pass

    class NoModel:
        def invoke(self, prompt):
            raise Asked

    try:
        decide(line, NoModel())
    except Asked:
        return True
    return False


def save_override(path: Path, row: dict) -> bool:
    """Add one override. Returns False if the same answer is already in the file."""
    new = not path.exists()
    if not new:
        with path.open(newline="", encoding="utf-8") as f:
            same = ("file", "line", "agent_action", "your_action")
            if any(all(old[k] == row[k] for k in same) for old in csv.DictReader(f)):
                return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        if new:
            writer.writeheader()
        writer.writerow(row)
    return True


def record(review: dict, overrides: Path) -> dict:
    from work_line import clean

    if str(review.get("known", "")).strip().lower() != "yes" or review["action"] not in ACTIONS:
        return {"override": False, "details": ""}
    line = clean(review["line"])
    if not model_was_asked(line):
        return {"override": False, "details": "A rule decided this one, not the model. Check whether the policy is right."}
    added = save_override(overrides, {
        "when": datetime.now().isoformat(timespec="seconds"), "file": line["file"], "line": line["line"],
        "reason_code": line["reason_codes"].split()[0], "agent_action": "human", "your_action": review["action"],
        "decided_by": "model", "note": " ".join(str(review.get("note", "")).split())})
    return {"override": True, "details": "The model got it wrong, so it was saved as an override." if added
            else "The model got it wrong. The override was already saved."}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--in", dest="source", required=True, help="JSON file with the list of reviews")
    parser.add_argument("--overrides", required=True, help="CSV file to add overrides to")
    args = parser.parse_args()
    try:
        reviews = json.loads(Path(args.source).read_text(encoding="utf-8-sig"))
        print(json.dumps([record(review, Path(args.overrides)) for review in reviews]))
    except Exception as error:
        print(json.dumps({"error": f"{type(error).__name__}: {error}"}))
        sys.exit(1)


if __name__ == "__main__":
    main()
