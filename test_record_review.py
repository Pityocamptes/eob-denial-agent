"""Test record_review.py. No model is called.

Usage:  python test_record_review.py
"""
import csv
import tempfile
from pathlib import Path

from record_review import record
from work_line import sample

MODEL_LINE = "EOB_01_Acme.pdf|5"   # the model sent this to a person, and it named the field
RULE_LINE = "EOB_05_Acme.pdf|47"   # a rule sent this to a person, because modifier facts are missing


def main() -> None:
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "new" / "overrides.csv"

        def answer(reference: str, action: str, known: str, note: str = "") -> dict:
            return record({"line": sample(reference), "action": action, "known": known, "note": note}, file)

        assert not answer(MODEL_LINE, "correct_and_resubmit", "no")["override"], "They had to look it up"
        assert not answer(MODEL_LINE, "correct_and_resubmit", "")["override"], "A blank isn't a yes"
        assert not answer(MODEL_LINE, "other", "yes")["override"], "Something else isn't an action"
        rule = answer(RULE_LINE, "correct_and_resubmit", "yes")
        assert not rule["override"] and "policy" in rule["details"], rule
        assert not file.exists(), "Nothing should be saved yet"

        first = answer(MODEL_LINE, "correct_and_resubmit", "Yes", "It's named,\nstart time")
        again = answer(MODEL_LINE, "correct_and_resubmit", "yes", "It's named")
        assert first["override"] and "saved as an override" in first["details"], first
        assert again["override"] and "already saved" in again["details"], again
        with file.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 1, rows
        assert (rows[0]["file"], rows[0]["line"]) == ("EOB_01_Acme.pdf", "5"), rows
        assert (rows[0]["agent_action"], rows[0]["your_action"]) == ("human", "correct_and_resubmit"), rows
        assert rows[0]["note"] == "It's named, start time", rows
    print("PASS")


if __name__ == "__main__":
    main()
