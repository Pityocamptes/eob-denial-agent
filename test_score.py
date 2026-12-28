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
CASES = Path("override_cases.csv")
KNOWN = "EOB_01_Acme.pdf|5"  # the first override case


def gate(rows: list[dict], key: list[dict], overrides: list[dict]) -> tuple[int, str]:
    """Score these answers the way GitHub does. Returns the exit code and the output."""
    with tempfile.TemporaryDirectory() as folder:
        for name, content in (("answers.csv", rows), (KEY, key), (CASES, overrides)):
            if content:
                with (Path(folder) / name).open("w", newline="", encoding="utf-8") as f:
                    writer = csv.DictWriter(f, fieldnames=list(content[0]))
                    writer.writeheader()
                    writer.writerows(content)
        done = subprocess.run([sys.executable, str(Path("score.py").resolve()), "answers.csv"],
                              cwd=folder, capture_output=True, text=True)
    return done.returncode, done.stdout + done.stderr


def change(rows: list[dict], reference: str, value: str, column: str = "action") -> list[dict]:
    """A copy of the rows with one value changed on one line."""
    changed = [{**r, column: value} if f"{r['file']}|{r['line']}" == reference else r for r in rows]
    assert changed != rows, f"{reference} was not changed"
    return changed


def read(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def main() -> None:
    key, real_cases = read(KEY), read(CASES)
    perfect = [{"file": r["file"], "line": r["line"], "reason_code": r["reason_codes"].split()[0],
                "action": r["expected_action"], "decided_by": r["decided_by"]} for r in key]
    one_miss = change(perfect, KNOWN, "human")
    # One case, set to each status here, so the tests don't depend on what's marked fixed today.
    case = next(c for c in real_cases if f"{c['file']}|{c['line']}" == KNOWN)
    known, fixed = [{**case, "status": "known_miss"}], [{**case, "status": "fixed"}]
    cases = [  # name, answers, exit code, words the output must contain, and any other key or cases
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
        ("a known miss sent to a person", one_miss, 0, "1 known miss", key, known),
        ("a known miss given a wrong action", change(perfect, KNOWN, "appeal"), 1, "1 wrong action", key, known),
        ("a known miss that's right now", perfect, 0, "To lock it", key, known),
        # 129 of 130 with nothing wrong, so only the case check can catch this one.
        ("a fixed case missed again", one_miss, 1, "missed again", key, fixed),
        ("a case whose facts were changed", perfect, 1, "changed in the test set: remark",
         change(key, KNOWN, "Additional information required", "remark"), known),
        ("a case dropped from the test set", perfect, 1, "dropped from the test set",
         [r for r in key if f"{r['file']}|{r['line']}" != KNOWN], known),
        ("the case file deleted", perfect, 1, "missing or empty", key, []),
    ]
    failed = 0
    for name, answers, wanted, words, *other in cases:
        code, output = gate(answers, *(other or (key, real_cases)))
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
