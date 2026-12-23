"""Build denial_test_lines.csv: the 81 original EOB claim lines plus 49 new
denial lines, with the facts the triage policy checks and the expected answer.

Usage:  python make_denial_data.py
Reads answer_key_lines.csv and answer_key.csv from this folder.
Same seed, same output every time. All data is fake.
"""
import csv
import random
from datetime import datetime, timedelta
from pathlib import Path

SEED = 20261223
LINES_IN = Path("answer_key_lines.csv")
HEADERS_IN = Path("answer_key.csv")
OUT = Path("denial_test_lines.csv")

MODIFIERS = ["AA", "QK", "QX", "QY", "QZ"]
PROCEDURES = [
    ("00840", "Anesthesia, lower abdomen"),
    ("00790", "Anesthesia, upper abdomen"),
    ("01402", "Anesthesia, knee arthroplasty"),
    ("00400", "Anesthesia, skin of extremities"),
    ("01810", "Anesthesia, forearm, wrist or hand"),
    ("00142", "Anesthesia, lens surgery"),
    ("00731", "Anesthesia, upper GI endoscopy"),
    ("00811", "Anesthesia, lower GI endoscopy"),
]
# Payer remark text for CO-16, written the messy ways payers write it.
# True = it names the field to fix (correct_and_resubmit); False = vague (human).
CO16_REMARKS = {
    "Missing rendering provider NPI": True,
    "NPI for rendering clinician not on file": True,
    "Rendering prov ID invalid/missing": True,
    "Invalid or missing anesthesia start and stop times": True,
    "Anes time units cannot be determined - start/end time absent": True,
    "Missing referring provider name": True,
    "Referring physician info not submitted": True,
    "Missing/incomplete/invalid procedure modifier": True,
    "Pt DOB does not match eligibility file": True,
    "Box 24J blank": True,
    "Claim information is incomplete": False,
    "Additional information required": False,
    "Claim lacks information needed for adjudication": False,
    "Please resubmit with complete info": False,
    "See remark code N290": False,       # only a code; the policy says no outside knowledge
    "Incomplete claim - see attached letter": False,
}
TODAY = datetime(2026, 12, 23)  # no submit date can be later than this
UNKNOWN_CODES = ["CO-4", "CO-11", "OA-23"]

FACT_COLUMNS = [
    "dos", "auth_on_file", "service_urgent", "original_submit_date",
    "payer_filing_limit_days", "original_paid", "modifier_billed",
    "modifier_expected", "records_available", "remark",
]
COLUMNS = (["file", "line", "code", "description", "billed", "allowed", "paid",
            "patient_owes", "reason_codes"] + FACT_COLUMNS +
           ["decided_by", "expected_action", "acceptable_actions", "case"])


def blank_facts() -> dict:
    return {name: "" for name in FACT_COLUMNS}


def expected(line: dict) -> tuple[str, str, list[str], str]:
    """Apply the written policy. Returns (decided_by, expected, acceptable, case)."""
    codes = line["reason_codes"].split()
    first = codes[0]
    f = line
    if any(c.startswith("PR-") for c in codes):
        return "rule", "bill_patient", ["bill_patient"], "patient balance"
    if first == "CO-45":
        return "rule", "post", ["post"], "contractual write-off"
    if first == "CO-18":
        if f["original_paid"] == "yes":
            return "rule", "write_off", ["write_off"], "duplicate, original paid"
        return "rule", "human", ["human"], "duplicate, original not confirmed paid"
    if first == "CO-29":
        if not f["original_submit_date"] or not f["payer_filing_limit_days"]:
            return "rule", "human", ["human"], "timely filing, dates missing"
        dos = datetime.strptime(f["dos"], "%m/%d/%Y")
        sub = datetime.strptime(f["original_submit_date"], "%m/%d/%Y")
        if (sub - dos).days <= int(f["payer_filing_limit_days"]):
            return "rule", "appeal", ["appeal"], "timely filing, proof exists"
        return "rule", "write_off", ["write_off"], "timely filing, filed late"
    if first == "CO-97":  # moved to rules: the 1.7B model could not compare modifiers reliably
        if not f["modifier_billed"] or not f["modifier_expected"]:
            return "rule", "human", ["human"], "bundled, modifier unknown"
        if f["modifier_billed"] != f["modifier_expected"]:
            return "rule", "correct_and_resubmit", ["correct_and_resubmit"], "bundled, wrong modifier"
        return "rule", "appeal", ["appeal"], "bundled, modifier correct"
    if first == "CO-16":
        if not CO16_REMARKS.get(f["remark"], False):
            return "model", "human", ["human"], "missing info, field not named"
        return "model", "correct_and_resubmit", ["correct_and_resubmit"], "missing info, field named"
    if first == "CO-197":
        if f["auth_on_file"] == "yes":
            return ("model", "correct_and_resubmit", ["correct_and_resubmit", "appeal"],
                    "no auth on claim, auth on file")
        if f["auth_on_file"] == "no" and f["service_urgent"] == "yes":
            return "model", "appeal", ["appeal"], "no auth, urgent service"
        if f["auth_on_file"] == "no" and f["service_urgent"] == "no":
            return "model", "write_off", ["write_off"], "no auth, not urgent"
        return "model", "human", ["human"], "no auth, facts missing"
    if first == "CO-50":
        if f["records_available"] == "yes":
            return "model", "appeal", ["appeal"], "medical necessity, records available"
        return "model", "human", ["human"], "medical necessity, no records yet"
    return "rule", "human", ["human"], "unknown code"


def main() -> None:
    rng = random.Random(SEED)
    dos_by_file = {}
    with HEADERS_IN.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            dos_by_file[row["file"]] = row["date_of_service"]

    with LINES_IN.open(newline="", encoding="utf-8") as f:
        original = list(csv.DictReader(f))

    rows = []
    max_line = {}
    for row in original:
        line = {**row, **blank_facts(), "dos": dos_by_file.get(row["file"], "")}
        if row["reason_codes"].split()[0] == "CO-97":
            # Give most existing bundling denials modifier facts; leave a few blank.
            pick = rng.random()
            if pick < 0.45:
                m = rng.choice(MODIFIERS)
                line["modifier_billed"], line["modifier_expected"] = m, rng.choice([x for x in MODIFIERS if x != m])
            elif pick < 0.8:
                m = rng.choice(MODIFIERS)
                line["modifier_billed"] = line["modifier_expected"] = m
        rows.append(line)
        max_line[row["file"]] = max(max_line.get(row["file"], 0), int(row["line"]))

    files = sorted(dos_by_file)
    # 49 new denial lines: a planned mix so every policy branch gets tested.
    plan = (["CO-16"] * 16 +["CO-197"] * 9 + ["CO-50"] * 6 + ["CO-29"] * 6 +
            ["CO-18"] * 5 + ["CO-97"] * 4 + UNKNOWN_CODES)
    rng.shuffle(plan)
    remarks = sorted(CO16_REMARKS)  # each remark used once
    next_late = True  # alternate late and on-time CO-29 claims where dates allow
    rng.shuffle(remarks)
    for i, code in enumerate(plan):
        file = files[i % len(files)]
        max_line[file] += 1
        cpt, desc = rng.choice(PROCEDURES)
        billed = round(rng.uniform(400, 3200), 2)
        dos = dos_by_file[file]
        line = {"file": file, "line": str(max_line[file]), "code": cpt, "description": desc,
                "billed": f"{billed:.2f}", "allowed": "0.00", "paid": "0.00",
                "patient_owes": "0.00", "reason_codes": code, **blank_facts(), "dos": dos}
        dos_dt = datetime.strptime(dos, "%m/%d/%Y")
        if code == "CO-16":
            line["remark"] = remarks.pop()
            line["modifier_billed"] = rng.choice(MODIFIERS)
        elif code == "CO-197":
            choice = i % 4
            line["auth_on_file"] = ["yes", "no", "no", ""][choice]
            line["service_urgent"] = ["no", "yes", "no", ""][choice]
        elif code == "CO-50":
            line["records_available"] = rng.choice(["yes", "yes", "no", ""])
        elif code == "CO-29":
            # Every submit date falls between the DOS and today. A claim can only
            # be late if enough days have passed for it to miss a 60-day limit.
            days_so_far = (TODAY - dos_dt).days
            late = days_so_far > 65 and next_late
            next_late = not late if days_so_far > 65 else next_late
            if late:
                limit = 60
                gap = rng.randint(limit + 1, days_so_far)
            else:
                limit = rng.choice([90, 180, 365])
                gap = rng.randint(5, min(limit, days_so_far))
            line["payer_filing_limit_days"] = str(limit)
            if i % 5 != 4:  # leave a few dates blank
                line["original_submit_date"] = (dos_dt + timedelta(days=gap)).strftime("%m/%d/%Y")
        elif code == "CO-18":
            line["original_paid"] = rng.choice(["yes", "yes", "no"])
        elif code == "CO-97":
            m = rng.choice(MODIFIERS)
            line["modifier_billed"] = m
            line["modifier_expected"] = rng.choice(MODIFIERS)
        rows.append(line)

    for line in rows:
        decided_by, exp, ok, case = expected(line)
        line.update(decided_by=decided_by, expected_action=exp,
                    acceptable_actions="|".join(ok), case=case)

    rows.sort(key=lambda r: (r["file"], int(r["line"])))
    with OUT.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows({k: r.get(k, "") for k in COLUMNS} for r in rows)

    by_rule = sum(r["decided_by"] == "rule" for r in rows)
    print(f"Wrote {OUT}: {len(rows)} lines, {by_rule} decided by rules, "
          f"{len(rows) - by_rule} sent to the model.")


if __name__ == "__main__":
    main()
