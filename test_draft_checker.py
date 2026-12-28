"""Test the checker by planting errors in good notes. No model needed.

Usage:  python test_draft_checker.py
Builds one correct note for every appeal and correction in both test sets. The
checker must pass each one, then catch every error planted in it. It must also
pass every note that code writes from a template.
"""
from collections import defaultdict

from draft_checker import check
from draft_notes import FRESH_LINES, MODIFIER_MEANINGS, pick_lines, plan_note


def good_body(plan: dict) -> str:
    """A plain, correct note, so any alarm on it is a false alarm."""
    facts = plan["facts"]
    text = f"We are writing about procedure {facts['procedure']}, denied with code {facts['denial_code']}."
    if "modifier_correct" in facts:
        text += f" We changed the modifier from {facts['modifier_billed']} to {facts['modifier_correct']}."
    elif "modifier_billed" in facts:
        text += (f" Modifier {facts['modifier_billed']} was billed correctly. It means "
                 f"{facts['modifier_billed_meaning']}. The line should be paid because the modifier is correct.")
    if "filing_limit_days" in facts:
        text += (f" The service was on {facts['date_of_service']} and the claim was submitted on "
                 f"{facts['claim_submitted']}, {facts['days_from_service_to_submission']} days later and "
                 f"within the {facts['filing_limit_days']}-day limit.")
    if "payer_remark" in facts:
        text += f" Your remark was: {facts['payer_remark']}."
    return text + "".join(f" See [FILL IN: {u}]." for u in plan["unknowns"])


def plants(body: str, plan: dict):
    """Yield (kind of error, note with that error in it)."""
    facts = plan["facts"]
    yield "dollar amount", body + " The balance due is $412.50."
    yield "date", body + " We called on October 3, 2026."
    yield "claim number", body + " See claim 77120394410."
    yield "number in words", body + " This was sent thirty days ago."
    yield "clinical claim", body + " The patient had a history of heart disease."
    yield "legal claim", body + " This denial violates your contract."
    yield "attachment", body + " Please see the enclosed records."
    yield "wrong kind of note", body + (" We are sending a corrected claim." if facts["note_type"] == "appeal"
                                        else " We are appealing this denial.")
    yield "odd placeholder", body + " Sincerely, [Your Name]"
    yield "required fact left out", body.replace(facts["denial_code"], "the code")
    wrong = next(m for m in ("QS", "AD") if m not in body)
    yield "modifier", body + f" Modifier {wrong} applies."
    for u in plan["unknowns"]:
        yield "guess instead of FILL IN", body.replace(f"[FILL IN: {u}]", "the details we have")
        yield "made-up value for FILL IN", body.replace(f"[FILL IN: {u}]", "A4471902")
    if "modifier_billed" in facts:
        m = facts["modifier_billed"]
        other = next(v for k, v in MODIFIER_MEANINGS.items() if k not in (m, facts.get("modifier_correct")))
        yield "invented reason", body + f" Modifier {m} was billed because the patient is elderly."
        yield "invented meaning", body + f" Modifier {m} indicates a separate procedure on the same date."
        yield "another modifier's meaning", body + f" Modifier {m} means {other}."
        yield "denial blamed on modifier", body + f" The line was denied because modifier {m} was billed."
    if "modifier_correct" in facts:
        a, b = facts["modifier_billed"], facts["modifier_correct"]
        yield "modifiers swapped", body.replace(f"from {a} to {b}", f"from {b} to {a}")
    if "filing_limit_days" in facts:
        days = facts["days_from_service_to_submission"]
        yield "wrong day count", body.replace(f"{days} days", f"{days + 1} days")


def main() -> None:
    notes = templates = false_alarms = 0
    caught, planted = defaultdict(int), defaultdict(int)
    pairs = pick_lines(None) + (pick_lines(None, FRESH_LINES) if FRESH_LINES.exists() else [])
    for line, action in pairs:
        plan = plan_note(line, action)
        assert plan, f"no template for {line['file']} line {line['line']}"
        args = plan["facts"], plan["required"], plan["unknowns"]
        if plan["body"]:
            templates += 1
            assert not check(plan["body"], *args), (plan["body"], check(plan["body"], *args))
        body = good_body(plan)
        notes += 1
        problems = check(body, *args)
        if problems:
            false_alarms += 1
            print(f"FALSE ALARM {line['file']} line {line['line']}: {problems}")
        for kind, bad in plants(body, plan):
            assert bad != body, kind
            planted[kind] += 1
            # Count only alarms the good note didn't already set off.
            caught[kind] += bool(set(check(bad, *args)) - set(problems))

    print(f"{templates} notes written by code, all pass")
    print(f"{notes} good notes, {false_alarms} false alarms\n")
    for kind in planted:
        print(f"  {kind:28}{caught[kind]:>4} of {planted[kind]} caught")
    total, hit = sum(planted.values()), sum(caught.values())
    print(f"  {'ALL':28}{hit:>4} of {total} caught")

    blind = body + " Your representative confirmed this by phone."
    print(f"\nKnown blind spot, a false claim in ordinary words: "
          f"{'caught' if set(check(blind, *args)) - set(problems) else 'not caught'}")
    if false_alarms or hit < total:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
