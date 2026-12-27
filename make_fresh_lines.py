"""Build 40 new claim lines for testing the drafts on claims the prompt never saw.

Usage:  python make_fresh_lines.py
Writes fresh_lines.csv and fresh_claims.csv. Same seed, same output. All data is fake.

The first test set was used to improve the drafting prompt, so its score is
flattering. Everything here is new: patients, providers, procedures, dates and
payer remarks. Don't change the prompt after reading these results, or this set
stops being a fair test. Make a new one with a different SEED instead.
"""
import csv
import random
from datetime import datetime, timedelta
from pathlib import Path

from make_denial_data import COLUMNS, MODIFIERS, blank_facts, expected

SEED = 20261226
LINES_OUT = Path("fresh_lines.csv")
CLAIMS_OUT = Path("fresh_claims.csv")

PROCEDURES = [
    ("00670", "Anesthesia, extensive spine surgery"),
    ("01214", "Anesthesia, total hip arthroplasty"),
    ("01630", "Anesthesia, shoulder joint surgery"),
    ("00914", "Anesthesia, transurethral resection of prostate"),
    ("00320", "Anesthesia, neck procedures"),
    ("01480", "Anesthesia, lower leg, ankle or foot"),
]
PATIENTS = ["Marcus Oyelaran", "Tessa Valdane", "Ingrid Solheim", "Dov Karlinsky", "Priya Ramanathan",
            "Colm Fitzhugh", "Yesenia Brandt", "Otis Lindgren", "Naoko Whitfield", "Abel Szymanski"]
PROVIDERS = ["Prairie Bend Anesthesia", "Harborview Anesthesia Partners", "Elm Ridge Surgical Anesthesia"]
# All name the field to fix, in wording the first set doesn't use.
REMARKS = ["Billing provider taxonomy code missing", "Subscriber ID not recognized",
           "Place of service code invalid", "Second diagnosis pointer omitted"]


def main() -> None:
    rng = random.Random(SEED)
    claims = []
    for i, patient in enumerate(PATIENTS, 1):
        dos = datetime(2026, 7, 1) + timedelta(days=rng.randint(0, 90))
        claims.append({"file": f"NEW_{i:02}.pdf", "claim_number": str(rng.randint(10**10, 10**11 - 1)),
                       "patient_name": patient, "member_id": f"QT{rng.randint(10**7, 10**8 - 1)}",
                       "date_of_service": dos.strftime("%m/%d/%Y"), "provider": rng.choice(PROVIDERS)})

    # 24 modifier lines, because modifiers are what went wrong: each modifier
    # twice as billed correctly, then 14 different wrong-to-right pairs.
    pairs = [(m, m) for m in MODIFIERS] * 2
    pairs += rng.sample([(a, b) for a in MODIFIERS for b in MODIFIERS if a != b], 14)
    plan = [("CO-97", pair) for pair in pairs]
    plan += [("CO-29", None)] * 4 + [("CO-50", None)] * 4 + [("CO-16", r) for r in REMARKS]
    # Two urgent services with no authorization, a branch the first set never covers.
    plan += [("CO-197", "yes")] * 2 + [("CO-197", "no")] * 2
    rng.shuffle(plan)

    rows = []
    for i, (code, detail) in enumerate(plan):
        claim = claims[i % len(claims)]
        cpt, description = rng.choice(PROCEDURES)
        line = {"file": claim["file"], "line": str(i // len(claims) + 1), "code": cpt, "description": description,
                "billed": f"{rng.uniform(400, 3200):.2f}", "allowed": "0.00", "paid": "0.00",
                "patient_owes": "0.00", "reason_codes": code, **blank_facts(), "dos": claim["date_of_service"]}
        if code == "CO-97":
            line["modifier_billed"], line["modifier_expected"] = detail
        elif code == "CO-29":
            limit = rng.choice([90, 120, 180])
            sent = datetime.strptime(line["dos"], "%m/%d/%Y") + timedelta(days=rng.randint(8, 80))
            line.update(payer_filing_limit_days=str(limit), original_submit_date=sent.strftime("%m/%d/%Y"))
        elif code == "CO-50":
            line["records_available"] = "yes"
        elif code == "CO-16":
            line["remark"] = detail
        elif code == "CO-197":
            line.update(auth_on_file=detail, service_urgent="no" if detail == "yes" else "yes")
        decided_by, action, ok, case = expected(line)
        if code == "CO-16":  # these remarks aren't in the first set's list, but each names a field
            action, ok, case = "correct_and_resubmit", ["correct_and_resubmit"], "missing info, field named"
        line.update(decided_by=decided_by, expected_action=action, acceptable_actions="|".join(ok), case=case)
        rows.append(line)

    rows.sort(key=lambda r: (r["file"], int(r["line"])))
    for path, columns, data in ((LINES_OUT, COLUMNS, rows), (CLAIMS_OUT, list(claims[0]), claims)):
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=columns)
            writer.writeheader()
            writer.writerows({k: r.get(k, "") for k in columns} for r in data)
    print(f"Wrote {LINES_OUT}: {len(rows)} lines, and {CLAIMS_OUT}: {len(claims)} claims.")


if __name__ == "__main__":
    main()
