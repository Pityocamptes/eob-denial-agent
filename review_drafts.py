"""Review the drafted notes. You are the human in the loop.

For each note you can approve it, fix it, or reject it. After every fix the
checker runs again. Your work is saved after each note, so you can quit any time
and pick up where you stopped.

Usage (PowerShell, in your project folder with the venv active):
    python review_drafts.py --practice    # 6 practice notes, no model needed
    python review_drafts.py               # the newest drafts_<model>.csv
    python review_drafts.py drafts_lfm3.csv

Writes reviews_<model>.csv (every decision) and approved_<model>.md (the notes).
"""
import argparse
import csv
import random
from pathlib import Path

from draft_checker import FILL_IN, check
from draft_notes import CLAIMS, FRESH_CLAIMS, FRESH_LINES, LINES, all_rows, heading, pick_lines, plan_note, read_csv

COLUMNS = ["file", "line", "reason_code", "action", "checker_said", "decision", "why",
           "draft_body", "final_body"]

# Practice errors. The checker catches the first two. Only a person can catch the rest.
PRACTICE_ERRORS = [
    " The balance due is $412.50.",
    " We first called about this on October 3, 2026.",
    " Your representative confirmed by phone that this line would be paid.",
    " The surgeon has already sent you a letter supporting this request.",
    " You have paid this same service for other patients.",
]


def find_problems(body: str, plan: dict, typed: dict) -> list[str]:
    """Run the checker, counting what the reviewer typed into a blank as a known fact."""
    unknowns = [u for u in plan["unknowns"] if u not in typed]
    return check(body, {**plan["facts"], **typed}, plan["required"], unknowns)


def show(line: dict, claim: dict, action: str, plan: dict, body: str, problems: list[str]) -> None:
    print("\n" + heading(line, claim, action) + "\n\n" + body + "\n")
    print("Facts: " + ", ".join(f"{k}={v}" for k, v in plan["facts"].items()))
    print("Checker: " + ("no problems found" if not problems else "\n  ".join(["", *problems])))


def review(line: dict, claim: dict, action: str, plan: dict, body: str) -> dict | None:
    """Ask about one note until there is a decision. None means quit."""
    typed = {}  # values the reviewer gave for [FILL IN] blanks
    problems = find_problems(body, plan, typed)
    show(line, claim, action, plan, body, problems)
    while True:
        choice = input("a=approve  f=fill in blanks  e=edit  r=reject  q=save and quit > ").strip().lower()
        if choice == "q":
            return None
        if choice == "r":
            return {"decision": "rejected", "why": input("  Why? > ").strip(), "final_body": ""}
        if choice == "a":
            why = ""
            if problems:  # a false alarm is possible, but make it a deliberate choice
                why = input("  The checker still has a problem. Why is it OK? (Enter=go back) > ").strip()
                if not why:
                    continue
            decision = "approved, blanks left" if FILL_IN.search(body) else "approved"
            return {"decision": decision, "why": why, "final_body": body}
        if choice == "f":
            blanks = list(dict.fromkeys(FILL_IN.findall(body)))
            if not blanks:
                print("  No blanks in this note.")
                continue
            for label in blanks:
                value = input(f"  {label} (Enter=leave blank) > ").strip()
                if value:
                    body = body.replace(f"[FILL IN: {label}]", value)
                    typed[label.lower()] = value
        elif choice == "e":
            old = input("  Text to change (copy it from the note) > ").strip()
            if not old or old not in body:
                print("  That text isn't in the note.")
                continue
            body = body.replace(old, input("  Change it to (Enter=delete it) > ").strip(), 1)
            body = " ".join(body.split())
        else:
            print("  Not an option, try again.")
            continue
        problems = find_problems(body, plan, typed)
        show(line, claim, action, plan, body, problems)


def practice() -> None:
    """Six notes, three with an error. Nothing is saved."""
    from test_draft_checker import good_body
    claims = {c["file"]: c for c in read_csv(CLAIMS)}
    notes = random.sample(pick_lines(None), 6)
    # One error the checker sees, two it can't.
    errors = [random.choice(PRACTICE_ERRORS[:2]), *random.sample(PRACTICE_ERRORS[2:], 2), "", "", ""]
    random.shuffle(errors)
    print("Practice: 6 notes, some with a false statement added. Approve only what the facts support.")
    results = []
    for n, ((line, action), error) in enumerate(zip(notes, errors), 1):
        print(f"\n{'=' * 20} {n} of 6 {'=' * 20}")
        plan = plan_note(line, action)
        answer = review(line, claims[line["file"]], action, plan, good_body(plan) + error)
        if answer is None:
            break
        results.append((n, error.strip(), answer))

    print("\nHow you did:")
    for n, error, answer in results:
        rejected = answer["decision"] == "rejected"
        if error:
            verdict = "MISSED" if error in answer["final_body"] else "caught"
            print(f"  {n}. {verdict}: \"{error}\"")
        else:
            print(f"  {n}. " + ("rejected, but this one was fine" if rejected else "fine, and you kept it"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("drafts", nargs="?", help="a drafts_<model>.csv file (default: the newest)")
    parser.add_argument("--practice", action="store_true", help="6 practice notes, no model needed")
    args = parser.parse_args()
    if args.practice:
        practice()
        return

    if args.drafts:
        source = Path(args.drafts)
    else:
        runs = sorted(Path(".").glob("drafts_*.csv"), key=lambda p: p.stat().st_mtime)
        if not runs:
            raise SystemExit("No drafts_*.csv found. Run draft_notes.py first, or try --practice.")
        source = runs[-1]
    tag = source.stem.removeprefix("drafts_")
    log, letters = Path(f"reviews_{tag}.csv"), Path(f"approved_{tag}.md")

    lines = {(l["file"], l["line"]): l for l in all_rows(LINES, FRESH_LINES)}
    claims = {c["file"]: c for c in all_rows(CLAIMS, FRESH_CLAIMS)}
    done = read_csv(log) if log.exists() else []
    # A note counts as done only if the draft hasn't changed since you reviewed it.
    seen = {(d["file"], d["line"], d["action"], d["draft_body"]) for d in done}
    todo = [d for d in read_csv(source) if d["status"] != "no template"
            and (d["file"], d["line"], d["action"], d["body"]) not in seen]
    print(f"{source}: {len(todo)} notes to review")

    for n, draft in enumerate(todo, 1):
        line = lines[(draft["file"], draft["line"])]
        print(f"\n{'=' * 20} {n} of {len(todo)} {'=' * 20}")
        answer = review(line, claims[line["file"]], draft["action"],
                        plan_note(line, draft["action"]), draft["body"])
        if answer is None:
            break
        done.append({"file": draft["file"], "line": draft["line"], "reason_code": draft["reason_code"],
                     "action": draft["action"], "checker_said": draft["problems"] or "passed",
                     "draft_body": draft["body"], **answer})
        with log.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(done)

    if not done:
        return
    kept = [d for d in done if d["decision"].startswith("approved")]
    letters.write_text("# Approved notes\n\n" + "\n".join(
        f"## {d['file']} line {d['line']}: {d['decision']}\n\n```\n"
        + heading(lines[(d["file"], d["line"])], claims[d["file"]], d["action"])
        + f"\n\n{d['final_body']}\n```\n" for d in kept), encoding="utf-8")

    clean = [d for d in done if d["checker_said"] == "passed"]
    fixed = sum(d["final_body"] != d["draft_body"] for d in kept)
    print(f"\n{len(done)} reviewed: {len(kept)} approved ({fixed} after changes), "
          f"{len(done) - len(kept)} rejected.")
    # The number that matters: what did a person catch that the checker didn't?
    print(f"The checker passed {len(clean)} of them, and you rejected "
          f"{sum(d['decision'] == 'rejected' for d in clean)} of those.")
    print(f"Saved to {log} and {letters}")


if __name__ == "__main__":
    main()
