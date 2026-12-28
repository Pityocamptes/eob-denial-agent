"""Draft an appeal or correction note for each approved line, then check it.

Code writes the heading, because it is all known facts. It writes the whole CO-97
note for the same reason. For the other codes the model writes the body, and only sees the facts the body needs (no patient name, member ID or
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
    python draft_notes.py --fresh         # 40 new claims the prompt was never tuned on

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
FRESH_LINES = Path("fresh_lines.csv")  # from make_fresh_lines.py
FRESH_CLAIMS = Path("fresh_claims.csv")
DRAFTED = ("appeal", "correct_and_resubmit")

# Official meanings, from the Medicare Claims Processing Manual, chapter 12,
# sections 50 and 140.3.3. Without these, the model made up its own.
MODIFIER_MEANINGS = {
    "AA": "anesthesia services performed personally by the anesthesiologist",
    "QK": "medical direction of two, three or four concurrent anesthesia procedures involving qualified individuals",
    "QX": "qualified nonphysician anesthetist service with medical direction by a physician",
    "QY": "medical direction of one qualified nonphysician anesthetist by an anesthesiologist",
    "QZ": "CRNA service without medical direction by a physician",
}

PROMPT = """You write the body of a short note to a health insurance payer about a denied anesthesia claim line.

Rules:
- Use only the FACTS. Do not add any number, date, code, medical detail, law, contract term or event that is not in them.
- Write every item under INCLUDE exactly as shown.
- For every item under UNKNOWN, write it exactly as shown, brackets included. Never guess it.
- Each item under UNKNOWN gets its own sentence, such as "The invoice number is [FILL IN: invoice number]."
- Match note_type. Never call a corrected claim an appeal, or an appeal a corrected claim.
- The denial code belongs to the denial. Never use it as the name of the line, as in "line CO-97".
- Don't mention attachments, enclosures or anything the note leaves out.
- If you say what a modifier means, use only its meaning from the FACTS. Never give any other reason it was billed.
- Don't say why the payer denied the line, unless the FACTS include a payer_remark.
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
    "explanation": "The FACTS don't support this explanation. Remove it, or use the modifier's meaning from the FACTS",
}


def read_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def plan_note(line: dict, action: str) -> dict | None:
    """Decide what the note must say. None means there is no plan for this case.

    required: values the body has to contain.   unknowns: things only a person knows.
    body: the finished text, when code knows every fact and no model is needed.
    """
    code = line["reason_codes"].split()[0] if line["reason_codes"] else ""
    facts = {"note_type": "appeal" if action == "appeal" else "corrected claim",
             "denial_code": code, "procedure": f"{line['code']} {line['description']}"}
    required, unknowns, body = [code, line["code"]], [], ""

    if code == "CO-97" and {line["modifier_billed"], line["modifier_expected"]} <= MODIFIER_MEANINGS.keys():
        facts["modifier_billed"] = line["modifier_billed"]
        facts["modifier_billed_meaning"] = MODIFIER_MEANINGS[line["modifier_billed"]]
        required.append(line["modifier_billed"])
        if action == "appeal":
            purpose = ("Appeal the bundling denial. The modifier that was billed is correct, "
                       "so the line should be paid separately.")
            body = (f"We are appealing the {code} denial of procedure {facts['procedure']}. "
                    f"The line was billed with modifier {line['modifier_billed']}, meaning "
                    f"{facts['modifier_billed_meaning']}. That modifier is correct, so the line should be paid "
                    "separately. Please reprocess it.")
        else:
            facts["modifier_correct"] = line["modifier_expected"]
            facts["modifier_correct_meaning"] = MODIFIER_MEANINGS[line["modifier_expected"]]
            required.append(line["modifier_expected"])
            purpose = ("Submit a corrected claim. The wrong modifier was billed, "
                       "and the line now has the correct one.")
            body = (f"This is a corrected claim for procedure {facts['procedure']}, which was denied with code {code}. "
                    f"The line was billed with modifier {line['modifier_billed']}, meaning "
                    f"{facts['modifier_billed_meaning']}. The correct modifier is {line['modifier_expected']}, meaning "
                    f"{facts['modifier_correct_meaning']}. Please process the line with modifier "
                    f"{line['modifier_expected']}.")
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
    return {"purpose": purpose, "facts": facts, "required": required, "unknowns": unknowns, "body": body}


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


def draft(llm, plan: dict) -> tuple[str, list[str], list[str]]:
    """Write one note. Returns the body, its problems, and the first try's problems."""
    def problems_in(text: str) -> list[str]:
        return check(text, plan["facts"], plan["required"], plan["unknowns"])

    if plan["body"]:  # code wrote it. Check it anyway, in case the template is ever changed
        problems = problems_in(plan["body"])
        return plan["body"], problems, problems
    body = llm.invoke(build_prompt(plan)).content.strip()
    problems = first = problems_in(body)
    if first:  # one chance to fix it, and keep the better of the two
        again = llm.invoke(build_retry(plan, body, first)).content.strip()
        left = problems_in(again)
        if len(left) < len(first):
            body, problems = again, left
    return body, problems, first


def model_tries(plan: dict, first: list[str]) -> int:
    """How many times the model wrote the note. 0 means code wrote it."""
    return 0 if plan["body"] else 2 if first else 1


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


def all_rows(*paths: Path) -> list[dict]:
    """Rows from every file that exists, so saved drafts from either set can be read."""
    return [row for path in paths if path.exists() for row in read_csv(path)]


def pick_lines(triage: str | None, source: Path = LINES) -> list[tuple[dict, str]]:
    """Pair each line with the action to write for.

    With --triage, use the final action a person approved. Without it, use the
    test set's expected action, so a bad draft can't be blamed on a bad triage.
    """
    lines = read_csv(source)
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
    lines = {(l["file"], l["line"]): l for l in all_rows(LINES, FRESH_LINES)}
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


def save(out: Path, model: str, rows: list[list], pages: list[str]) -> bool:
    """Write everything drafted so far. False means the file is open in another program."""
    try:
        with out.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["file", "line", "reason_code", "action", "status", "problems",
                             "first_try_problems", "tries", "seconds", "body"])
            writer.writerows(rows)
        out.with_suffix(".md").write_text(f"# Drafts from {model}\n\n" + "\n".join(pages), encoding="utf-8")
        return True
    except PermissionError:
        print(f"      Couldn't save {out}. Is it open in Excel?")
        return False


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="only draft the first N notes")
    parser.add_argument("--model", default=MODEL, help="Ollama model name")
    parser.add_argument("--triage", help="a triage_results file from agent.py")
    parser.add_argument("--fresh", action="store_true", help="draft for the new claims in fresh_lines.csv")
    parser.add_argument("--recheck", help="score a saved drafts csv with today's checker, no model")
    args = parser.parse_args()
    if args.recheck:
        recheck(Path(args.recheck))
        return
    tag = args.model.replace(":", "-") + ("_fresh" if args.fresh else "")
    if args.fresh and not FRESH_LINES.exists():
        raise SystemExit("No fresh_lines.csv found. Run make_fresh_lines.py first.")

    from langchain_ollama import ChatOllama  # here, so the tests run without Ollama
    llm = ChatOllama(model=args.model, temperature=0, reasoning=False, num_predict=300)

    claims = {c["file"]: c for c in read_csv(FRESH_CLAIMS if args.fresh else CLAIMS)}
    pairs = pick_lines(args.triage, FRESH_LINES if args.fresh else LINES)[:args.limit]
    rows, pages, firsts, lasts = [], [], [], []
    out = Path(f"drafts_{tag}.csv")
    for n, (line, action) in enumerate(pairs, 1):
        code = line["reason_codes"].split()[0]
        name = f"{line['file']} line {line['line']}"
        plan = plan_note(line, action)
        if plan is None:
            print(f"[{n}/{len(pairs)}] {name}: {code} {action}: no template, needs a person")
            rows.append([line["file"], line["line"], code, action, "no template", "", "", 0, 0, ""])
            continue
        started = time.time()
        body, problems, first = draft(llm, plan)
        seconds = round(time.time() - started, 1)
        firsts.append(first)
        lasts.append(problems)
        status = "needs a person" if problems else "passed"
        fixed = " after a retry" if first and not problems else ""
        print(f"[{n}/{len(pairs)}] {name}: {code} {action}: {status}{fixed} ({seconds}s)")
        for problem in problems:
            print(f"      {problem}")
        rows.append([line["file"], line["line"], code, action, status, "; ".join(problems),
                     "; ".join(first), model_tries(plan, first), seconds, body])
        pages.append(f"## {name}: {code} {action}\n\n**Check: {status}**"
                     + "".join(f"\n- {p}" for p in problems)
                     + f"\n\n```\n{heading(line, claims[line['file']], action)}\n\n{body}\n```\n")
        save(out, args.model, rows, pages)  # after every note, so a crash loses at most one

    while not save(out, args.model, rows, pages):
        input("Close it, then press Enter to try again. > ")

    passed_first, passed = sum(not p for p in firsts), sum(not p for p in lasts)
    print(f"\n{len(lasts)} notes drafted. {passed_first} passed on the first try, "
          f"{passed} after one retry. {len(lasts) - passed} need a person.")
    print("Problems left:")
    print_kinds(lasts)
    print(f"Read them in {out.with_suffix('.md')}. Passing the check does not mean ready to send.")


if __name__ == "__main__":
    main()
