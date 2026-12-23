"""Score model_answers.csv against the answer key in denial_test_lines.csv.

Usage:  python score.py                            # scores the newest model_answers_*.csv
        python score.py model_answers_lfm3.csv     # scores that file
A line is correct if its action is in acceptable_actions. A miss is "safe" when
the answer was human (a person looks at it) and "wrong" when it took the wrong
action (costs money or an appeal window).
"""
import csv
import sys
from collections import defaultdict
from pathlib import Path

KEY = Path("denial_test_lines.csv")
if len(sys.argv) > 1:
    ANSWERS = Path(sys.argv[1])
else:
    runs = sorted(Path(".").glob("model_answers*.csv"), key=lambda p: p.stat().st_mtime)
    if not runs:
        sys.exit("No model_answers*.csv found. Run run_lines.py first.")
    ANSWERS = runs[-1]
print(f"Scoring {ANSWERS}\n")

with KEY.open(newline="", encoding="utf-8") as f:
    key = {(r["file"], r["line"]): r for r in csv.DictReader(f)}

totals = defaultdict(lambda: {"lines": 0, "correct": 0, "safe": 0, "wrong": 0})
wrong_lines = []

with ANSWERS.open(newline="", encoding="utf-8") as f:
    for ans in csv.DictReader(f):
        exp = key[(ans["file"], ans["line"])]
        ok = exp["acceptable_actions"].split("|")
        if ans["action"] in ok:
            result = "correct"
        elif ans["action"] == "human":
            result = "safe"
        else:
            result = "wrong"
        for group in (f"{ans['decided_by']:5} {ans['reason_code']}", "ALL"):
            totals[group]["lines"] += 1
            totals[group][result] += 1
        if result != "correct":
            wrong_lines.append((result, ans["file"], ans["line"], ans["reason_code"],
                                ans["action"], exp["expected_action"], exp["case"]))

print(f"{'group':18}{'lines':>6}{'correct':>9}{'safe miss':>11}{'wrong':>7}{'accuracy':>10}")
for group in sorted(totals, key=lambda g: (g == "ALL", g)):
    t = totals[group]
    print(f"{group:18}{t['lines']:>6}{t['correct']:>9}{t['safe']:>11}{t['wrong']:>7}"
          f"{t['correct'] / t['lines']:>10.0%}")

if wrong_lines:
    print("\nMisses:")
    for result, file, line, code, got, exp, case in sorted(wrong_lines):
        print(f"  [{result}] {file} line {line} {code}: got {got}, expected {exp} ({case})")
