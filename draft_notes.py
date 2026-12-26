"""Draft an appeal or correction note for each approved line, then check it.

Code writes the heading, because it is all known facts. The model writes only
the body, and only sees the facts the body needs (no patient name, member ID or
claim number). Code then checks the body. If the check finds a problem, the model
gets one chance to fix it. A draft that still has a problem is marked for a person.

Usage (PowerShell, in your project folder with the venv active):
    python draft_notes.py --limit 5       # try 5 notes first
    python draft_notes.py                 # every appeal and correction in the test set
    python draft_notes.py --triage triage_results_mimo-v2.6.csv
                                          # only lines you approved in agent.py
    python draft_notes.py --model lfm3    # any model from `ollama list`
    python draft_notes.py --recheck drafts_first_run.csv
                                          # run today's checker on saved drafts, no model

Writes drafts_<model>.md (to read) and drafts_<model>.csv (one row per note).
"""
import argparse
import csv
import json
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from draft_checker import check

MODEL = "mimo-v2.6"  # same default as run_lines.py
LINES = Path("denial_test_lines.csv")
CLAIMS = Path("answer_key.csv")
DRAFTED = ("appeal", "correct_and_resubmit")

PROMPT = """You write the body of a short note to a health insurance payer about a denied anesthesia claim line.

Rules:
- Use only the FACTS. Do not add any number, date, code, medical detail, law, contract term or event that is not in them.
- Write every item under INCLUDE exactly as shown.
- For every item under UNKNOWN, write it exactly as shown, brackets included. Never guess it.
- Each item under UNKNOWN gets its own sentence, such as "The invoice number is [FILL IN: invoice number]."
- Match note_type. Never call a corrected claim an appeal, or an appeal a corrected claim.
- The denial code is why the line was denied. It is not the name of the line.
- Nothing is attached or enclosed, so don't say that it is.
- 2 to 4 sentences of plain, professional English. No greeting, heading, list or signature.

PURPOSE: {purpose}
FACTS: {facts}
INCLUDE: {include}
UNKNOWN: {unknown}

Body:"""

RETRY = """{prompt} {body}

A check of that body found these problems:
{problems}

Write the whole body again with every problem fixed. Follow all the rules above.

Body:"""

# What each kind of problem means, in words the model can act on.
FIXES = {
    "missing": "You left out a required item. Include it exactly as shown",
    "unmarked": "You left out a required placeholder. Add a sentence containing it exactly",
    "invented": "This is not in the FACTS. Remove it",
    "unsupported": "The FACTS don't support this wording. Remove it",
    "wrong type": "Wrong kind of note",
}


def read_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def plan_note(line: dict, action: str) -> dict | None:
    """Decide what the note must say. None means there is no template for this case.

    required: values the body has to contain.   unknowns: things only a person knows.
    """
    code = line["reason_codes"].split()[0] if line["reason_codes"] else ""
    facts = {"note_type": "appeal" if action == "appeal" else "corrected claim",
             "denial_code": code, "procedure": f"{line['code']} {line['description']}"}
    required, unknowns = [code, line["code"]], []

    if code == "CO-97" and line["modifier_billed"] and line["modifier_expected"]:
        facts["modifier_billed"] = line["modifier_billed"]
        required.append(line["modifier_billed"])
        if action == "appeal":
            purpose = ("Appeal the bundling denial. The modifier that was billed is correct, "
                       "so the line should be paid separately.")
        else:
            facts["modifier_correct"] = line["modifier_expected"]
            required.append(line["modifier_expected"])
            purpose = ("Submit a corrected claim. The wrong modifier was billed, "
                       "and the line now has the correct one.")
    elif code == "CO-29" and action == "appeal" and line["original_submit_date"]:
        sent = datetime.strptime(line["original_submit_date"], "%m/%d/%Y")
        days = (sent - datetime.strptime(line["dos"], "%m/%d/%Y")).days  # code does the math
        facts.update(date_of_service=line["dos"], claim_submitted=line["original_submit_date"],
                     days_from_service_to_submission=days,
                     filing_limit_days=line["payer_filing_limit_days"])
        required += [line["dos"], line["original_submit_date"], str(days), line["payer_filing_limit_days"]]
        unknowns = ["proof of submission"]
        purpose = "Appeal the timely filing denial. The claim was submitted within the filing limit."
    elif code == "CO-197" and line["auth_on_file"] == "yes":
        facts["authorization_on_file"] = "yes"
        unknowns = ["authorization number"]
        purpose = "Ask the payer to process the line. An authorization is on file but was not on the claim."
    elif code == "CO-197" and action == "appeal" and line["service_urgent"] == "yes":
        facts.update(authorization_on_file="no", service_was_urgent="yes")
        unknowns = ["clinical reason the service was urgent"]
        purpose = ("Appeal the authorization denial. There was no authorization because the service was "
                   "urgent. Say so openly.")
    elif code == "CO-50" and action == "appeal" and line["records_available"] == "yes":
        facts["medical_records_available"] = "yes"
        unknowns = ["clinical reason the service was necessary"]
        purpose = "Appeal the medical necessity denial. Medical records are available to support it."
    elif code == "CO-16" and action == "correct_and_resubmit" and line["remark"]:
        facts["payer_remark"] = line["remark"]
        unknowns = ["corrected information"]
        purpose = "Submit a corrected claim that fixes the item named in the payer's remark."
    else:
        return None
    return {"purpose": purpose, "facts": facts, "required": required, "unknowns": unknowns}


def build_prompt(plan: dict) -> str:
    return PROMPT.format(purpose=plan["purpose"], facts=json.dumps(plan["facts"]),
                         include=", ".join(plan["required"]),
                         unknown=", ".join(f"[FILL IN: {u}]" for u in plan["unknowns"]) or "none")


def build_retry(plan: dict, body: str, problems: list[str]) -> str:
    notes = []
    for problem in problems:
        kind, detail = problem.split(": ", 1)
        if kind == "unmarked" and detail in plan["unknowns"]:
            detail = f"[FILL IN: {detail}]"
        notes.append(f"- {FIXES[kind]}: {detail}")
    return RETRY.format(prompt=build_prompt(plan), body=body, problems="\n".join(notes))


def heading(line: dict, claim: dict, action: str) -> str:
    """The part with no writing in it, so code fills it in."""
    kind = "Appeal" if action == "appeal" else "Corrected claim"
    return "\n".join([
        "To: [FILL IN: payer name and address]",
        f"Re: {kind}, claim {claim['claim_number']}",
        f"Patient: {claim['patient_name']}, member ID {claim['member_id']}",
        f"Provider: {claim['provider']}",
        f"Date of service: {line['dos']}",
        f"Procedure: {line['code']} {line['description']}, billed ${float(line['billed']):,.2f}",
        f"Denial code: {line['reason_codes']}",
    ])


def pick_lines(triage: str | None) -> list[tuple[dict, str]]:
    """Pair each line with the action to write for.

    With --triage, use the final action a person approved. Without it, use the
    test set's expected action, so a bad draft can't be blamed on a bad triage.
    """
    lines = read_csv(LINES)
    if triage:
        final = {(r["file"], r["line"]): r["final_action"] for r in read_csv(Path(triage))}
        pairs = [(l, final.get((l["file"], l["line"]), "")) for l in lines]
    else:
        pairs = [(l, l["expected_action"]) for l in lines]
    return [(l, action) for l, action in pairs if action in DRAFTED]


def print_kinds(problem_lists: list[list[str]]) -> None:
    kinds = Counter(p.split(":")[0] for problems in problem_lists for p in problems)
    for kind in FIXES:
        print(f"  {kind:12}{kinds[kind]:>4}")


def recheck(path: Path) -> None:
    """Score saved drafts with the current checker, so two runs can be compared fairly."""
    lines = {(l["file"], l["line"]): l for l in read_csv(LINES)}
    found = []
    for row in read_csv(path):
        plan = plan_note(lines[(row["file"], row["line"])], row["action"])
        if plan is None:
            continue
        found.append(check(row["body"], plan["facts"], plan["required"], plan["unknowns"]))
        if found[-1]:
            print(f"{row['file']} line {row['line']}: {row['reason_code']} {row['action']}")
            for problem in found[-1]:
                print(f"      {problem}")
    print(f"\n{path}: {len(found)} notes, {sum(not p for p in found)} pass today's check.")
    print_kinds(found)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="only draft the first N notes")
    parser.add_argument("--model", default=MODEL, help="Ollama model name")
    parser.add_argument("--triage", help="a triage_results file from agent.py")
    parser.add_argument("--recheck", help="score a saved drafts csv with today's checker, no model")
    args = parser.parse_args()
    if args.recheck:
        recheck(Path(args.recheck))
        return
    tag = args.model.replace(":", "-")

    from langchain_ollama import ChatOllama  # here, so the tests run without Ollama
    llm = ChatOllama(model=args.model, temperature=0, reasoning=False, num_predict=300)

    claims = {c["file"]: c for c in read_csv(CLAIMS)}
    pairs = pick_lines(args.triage)[:args.limit]
    rows, pages, firsts, lasts = [], [], [], []
    for n, (line, action) in enumerate(pairs, 1):
        code = line["reason_codes"].split()[0]
        name = f"{line['file']} line {line['line']}"
        plan = plan_note(line, action)
        if plan is None:
            print(f"[{n}/{len(pairs)}] {name}: {code} {action}: no template, needs a person")
            rows.append([line["file"], line["line"], code, action, "no template", "", "", 0, 0, ""])
            continue
        started = time.time()
        body = llm.invoke(build_prompt(plan)).content.strip()
        problems = first = check(body, plan["facts"], plan["required"], plan["unknowns"])
        if first:  # one chance to fix it, and keep the better of the two
            again = llm.invoke(build_retry(plan, body, first)).content.strip()
            left = check(again, plan["facts"], plan["required"], plan["unknowns"])
            if len(left) < len(first):
                body, problems = again, left
        seconds = round(time.time() - started, 1)
        firsts.append(first)
        lasts.append(problems)
        status = "needs a person" if problems else "passed"
        fixed = " after a retry" if first and not problems else ""
        print(f"[{n}/{len(pairs)}] {name}: {code} {action}: {status}{fixed} ({seconds}s)")
        for problem in problems:
            print(f"      {problem}")
        rows.append([line["file"], line["line"], code, action, status, "; ".join(problems),
                     "; ".join(first), 2 if first else 1, seconds, body])
        pages.append(f"## {name}: {code} {action}\n\n**Check: {status}**"
                     + "".join(f"\n- {p}" for p in problems)
                     + f"\n\n```\n{heading(line, claims[line['file']], action)}\n\n{body}\n```\n")

    out = Path(f"drafts_{tag}.csv")
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["file", "line", "reason_code", "action", "status", "problems",
                         "first_try_problems", "tries", "seconds", "body"])
        writer.writerows(rows)
    out.with_suffix(".md").write_text(f"# Drafts from {args.model}\n\n" + "\n".join(pages), encoding="utf-8")

    passed_first, passed = sum(not p for p in firsts), sum(not p for p in lasts)
    print(f"\n{len(lasts)} notes drafted. {passed_first} passed on the first try, "
          f"{passed} after one retry. {len(lasts) - passed} need a person.")
    print("Problems left:")
    print_kinds(lasts)
    print(f"Read them in {out.with_suffix('.md')}. Passing the check does not mean ready to send.")


if __name__ == "__main__":
    main()
