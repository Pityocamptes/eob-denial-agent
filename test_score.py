"""Prove the gate in score.py works: the saved run passes, and planted failures don't.

Usage:  python test_score.py
The planted failures go into a temporary, perfect set of answers built from the key, so
no real file is touched and a better saved run later doesn't break these tests.
"""
import csv
import subprocess
import sys
import tempfile
from pathlib import Path

KEY = Path("denial_test_lines.csv")
SAVED = Path("model_answers_mimo-v2.6.csv")


def gate(rows: list[dict]) -> tuple[int, str]:
    """Score these answers the way GitHub does. Returns the exit code and the output."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "answers.csv"
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        done = subprocess.run([sys.executable, "score.py", str(path)], capture_output=True, text=True)
    return done.returncode, done.stdout + done.stderr


def change(rows: list[dict], reference: str, action: str) -> list[dict]:
    """A copy of the answers with one line's action changed."""
    changed = [{**r, "action": action} if f"{r['file']}|{r['line']}" == reference else r for r in rows]
    assert changed != rows, f"{reference} was not changed"
    return changed


def read(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def main() -> None:
    perfect = [{"file": r["file"], "line": r["line"], "reason_code": r["reason_codes"].split()[0],
                "action": r["expected_action"], "decided_by": r["decided_by"]} for r in read(KEY)]
    one_miss = change(perfect, "EOB_01_Acme.pdf|5", "human")
    cases = [  # name, answers, exit code, words the output must contain
        ("the saved run", read(SAVED), 0, "GATE: PASS"),
        ("a perfect run", perfect, 0, "GATE: PASS"),
        # One wrong in 130 is still 129 correct, so only the wrong-action check can catch these two.
        ("a wrong action by the model", change(perfect, "EOB_01_Acme.pdf|4", "appeal"), 1, "1 wrong action"),
        ("a wrong action by a rule", change(perfect, "EOB_01_Acme.pdf|1", "write_off"), 1, "1 wrong action"),
        ("two safe misses", change(one_miss, "EOB_01_Acme.pdf|4", "human"), 1, "below the baseline"),
        ("everything sent to a person", [{**r, "action": "human"} for r in perfect], 1, "below the baseline"),
        ("an unfinished run", perfect[:20], 1, "110 line(s) with no answer"),
        ("a line answered twice", perfect + perfect[:1], 1, "1 line(s) answered twice"),
        ("a line that isn't in the test set", perfect + [{**perfect[0], "line": "99"}], 1, "not in the test set"),
    ]
    failed = 0
    for name, answers, wanted, words in cases:
        code, output = gate(answers)
        ok = code == wanted and words in output
        failed += not ok
        print(f"  {'ok  ' if ok else 'FAIL'} {name}: exit {code}")
        if not ok:
            print(output)
    print(f"{len(cases) - failed} of {len(cases)} cases behave as they should")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
