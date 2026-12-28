"""Write an appeal or correction note for each approved line, then check it.

Code writes the whole note from known facts, with a [FILL IN: ...] blank for each thing
only a person would know. Code then checks it, and a person reads it before it goes out.

The model used to write the body. --by-model still does that, so the results in the
README can be reproduced. It only sees the facts the body needs (no patient name,
member ID or claim number), and gets one chance to fix what the check finds.

Usage (PowerShell, in your project folder with the venv active):
    python draft_notes.py                 # every appeal and correction in the test set
    python draft_notes.py --triage triage_results_mimo-v2.6.csv
                                          # only lines you approved in agent.py
    python draft_notes.py --fresh         # the 40 claims from make_fresh_lines.py
    python draft_notes.py --by-model --limit 5
                                          # have the model write 5 notes instead
    python draft_notes.py --by-model --model lfm3   # any model from `ollama list`
    python draft_notes.py --recheck drafts_first_run.csv
                                          # run today's checker on saved drafts

Writes drafts_template.md (to read) and drafts_template.csv (one row per note).
With --by-model, the model's name takes the place of "template".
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
    """Decide what the note must say, and write it. None means there is no template for this case.

    required: values the body has to contain.   unknowns: things only a person knows.
    body: the finished text. It says only what the facts say, with a blank for each unknown.
    purpose: only used in the prompt, when the model writes the note instead (--by-model).
    """
    code = line["reason_codes"].split()[0] if line["reason_codes"] else ""
    procedure = f"{line['code']} {line['description']}"
    facts = {"note_type": "appeal" if action == "appeal" else "corrected claim",
             "denial_code": code, "procedure": procedure}
    required, unknowns = [code, line["code"]], []
    if action == "appeal":
        opening, closing = f"We are appealing the {code} denial of procedure {procedure}.", "Please reprocess the line."
    else:
        opening = f"This is a corrected claim for procedure {procedure}, which was denied with code {code}."
        closing = "Please process the line."

    if code == "CO-97" and {line["modifier_billed"], line["modifier_expected"]} <= MODIFIER_MEANINGS.keys():
        billed, correct = line["modifier_billed"], line["modifier_expected"]
        facts.update(modifier_billed=billed, modifier_billed_meaning=MODIFIER_MEANINGS[billed])
        required.append(billed)
        details = f"The line was billed with modifier {billed}, meaning {MODIFIER_MEANINGS[billed]}."
        if action == "appeal":
            purpose = ("Appeal the bundling denial. The modifier that was billed is correct, "
                       "so the line should be paid separately.")
            details += " That modifier is correct, so the line should be paid separately."
            closing = "Please reprocess it."
        else:
            facts.update(modifier_correct=correct, modifier_correct_meaning=MODIFIER_MEANINGS[correct])
            required.append(correct)
            purpose = ("Submit a corrected claim. The wrong modifier was billed, "
                       "and the line now has the correct one.")
            details += f" The correct modifier is {correct}, meaning {MODIFIER_MEANINGS[correct]}."
            closing = f"Please process the line with modifier {correct}."
    elif code == "CO-29" and action == "appeal" and line["original_submit_date"]:
        sent, limit = line["original_submit_date"], line["payer_filing_limit_days"]
        days = (datetime.strptime(sent, "%m/%d/%Y") - datetime.strptime(line["dos"], "%m/%d/%Y")).days
        facts.update(date_of_service=line["dos"], claim_submitted=sent,
                     days_from_service_to_submission=days, filing_limit_days=limit)
        required += [line["dos"], sent, str(days), limit]
        unknowns = ["proof of submission"]
        purpose = "Appeal the timely filing denial. The claim was submitted within the filing limit."
        details = (f"The date of service was {line['dos']} and the claim was submitted on {sent}, {days} "
                   f"day{'' if days == 1 else 's'} later. That is within the {limit}-day filing limit. "
                   "The proof of submission is [FILL IN: proof of submission].")
    elif code == "CO-197" and line["auth_on_file"] == "yes":
        facts["authorization_on_file"] = "yes"
        unknowns = ["authorization number"]
        purpose = "Ask the payer to process the line. An authorization is on file but was not on the claim."
        details = "An authorization is on file. The authorization number is [FILL IN: authorization number]."
    elif code == "CO-197" and action == "appeal" and line["service_urgent"] == "yes":
        facts.update(authorization_on_file="no", service_was_urgent="yes")
        unknowns = ["clinical reason the service was urgent"]
        purpose = ("Appeal the authorization denial. There was no authorization because the service was "
                   "urgent. Say so openly.")
        details = ("There is no authorization on file, and the service was urgent. The clinical reason the service "
                   "was urgent is [FILL IN: clinical reason the service was urgent].")
    elif code == "CO-50" and action == "appeal" and line["records_available"] == "yes":
        facts["medical_records_available"] = "yes"
        unknowns = ["clinical reason the service was necessary"]
        purpose = "Appeal the medical necessity denial. Medical records are available to support it."
        details = ("Medical records are available to support the service. The clinical reason the service was "
                   "necessary is [FILL IN: clinical reason the service was necessary].")
    elif code == "CO-16" and action == "correct_and_resubmit" and line["remark"]:
        facts["payer_remark"] = line["remark"]
        unknowns = ["corrected information"]
        purpose = "Submit a corrected claim that fixes the item named in the payer's remark."
        details = (f"Your remark was: \"{line['remark'].rstrip(' .')}.\" "
                   "The corrected information is [FILL IN: corrected information].")
    else:
        return None
    return {"purpose": purpose, "facts": facts, "required": required, "unknowns": unknowns,
            "body": f"{opening} {details} {closing}"}


def problems_in(body: str, plan: dict) -> list[str]:
    return check(body, plan["facts"], plan["required"], plan["unknowns"])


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
    """Have the model write one note. Returns the body, its problems, and the first try's problems."""
    body = llm.invoke(build_prompt(plan)).content.strip()
    problems = first = problems_in(body, plan)
    if first:  # one chance to fix it, and keep the better of the two
        again = llm.invoke(build_retry(plan, body, first)).content.strip()
        left = problems_in(again, plan)
        if len(left) < len(first):
            body, problems = again, left
    return body, problems, first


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
        found.append(problems_in(row["body"], plan))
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
    parser.add_argument("--by-model", action="store_true", help="have the model write the notes, not the templates")
    parser.add_argument("--model", default=MODEL, help="Ollama model name, for --by-model")
    parser.add_argument("--triage", help="a triage_results file from agent.py")
    parser.add_argument("--fresh", action="store_true", help="draft for the new claims in fresh_lines.csv")
    parser.add_argument("--recheck", help="score a saved drafts csv with today's checker, no model")
    args = parser.parse_args()
    if args.recheck:
        recheck(Path(args.recheck))
        return
    writer = args.model if args.by_model else "template"
    tag = writer.replace(":", "-") + ("_fresh" if args.fresh else "")
    if args.fresh and not FRESH_LINES.exists():
        raise SystemExit("No fresh_lines.csv found. Run make_fresh_lines.py first.")

    llm = None
    if args.by_model:
        from langchain_ollama import ChatOllama  # here, because the templates don't need it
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
        if llm:
            body, problems, first = draft(llm, plan)
        else:
            body = plan["body"]
            problems = first = problems_in(body, plan)
        seconds = round(time.time() - started, 1)
        firsts.append(first)
        lasts.append(problems)
        status = "needs a person" if problems else "passed"
        fixed = " after a retry" if first and not problems else ""
        print(f"[{n}/{len(pairs)}] {name}: {code} {action}: {status}{fixed} ({seconds}s)")
        for problem in problems:
            print(f"      {problem}")
        rows.append([line["file"], line["line"], code, action, status, "; ".join(problems),
                     "; ".join(first), (2 if first else 1) if llm else 0, seconds, body])
        pages.append(f"## {name}: {code} {action}\n\n**Check: {status}**"
                     + "".join(f"\n- {p}" for p in problems)
                     + f"\n\n```\n{heading(line, claims[line['file']], action)}\n\n{body}\n```\n")
        save(out, writer, rows, pages)  # after every note, so a crash loses at most one

    while not save(out, writer, rows, pages):
        input("Close it, then press Enter to try again. > ")

    passed_first, passed = sum(not p for p in firsts), sum(not p for p in lasts)
    retry = f"{passed_first} passed on the first try, {passed} after one retry." if llm else f"{passed} passed."
    print(f"\n{len(lasts)} notes written. {retry} {len(lasts) - passed} need a person.")
    print("Problems left:")
    print_kinds(lasts)
    print(f"Read them in {out.with_suffix('.md')}. Passing the check does not mean ready to send.")


if __name__ == "__main__":
    main()
