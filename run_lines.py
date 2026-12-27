"""Triage each claim line: rules first, the local model only for judgment calls.

CO-97, CO-18, CO-29, CO-45 and PR- lines are decided in code. CO-197 and CO-50
go to the model with the policy. For CO-16 the model only reads the payer's
remark and names the field to fix; code turns that into the action.

Usage (PowerShell, in your project folder with the venv active):
    python run_lines.py
    python run_lines.py --limit 20     # try the first 20 lines only
    python run_lines.py --model lfm3   # use another Ollama model
Answers go to model_answers_<model>.csv, so each model keeps its own results.
"""
import argparse
import csv
import json
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
from langchain_ollama import ChatOllama

MODEL = "mimo-v2.6"  # default; override with --model lfm3
INPUT = Path("denial_test_lines.csv")
ACTIONS = {"appeal", "correct_and_resubmit", "write_off", "human"}

POLICY = (
    "CO-197: no authorization. If auth_on_file is yes, correct_and_resubmit. If no "
    "and service_urgent is yes, appeal. If no and not urgent, write_off. If "
    "missing, human.\n"
    "CO-50: not medically necessary. If records_available is yes, appeal. "
    "Otherwise human.\n"
    "Any other code: human."
)

# CO-16 gets its own prompt: the model only pulls out the field name, and code
# decides the action. None of these example remarks are in the test data.
FIELD_PROMPT = (
    "A payer denied a claim for missing information. Their remark is below. "
    "If the remark names a specific claim field or item to fix, reply with that "
    "field in a few words. If it does not name one, reply null. A remark that is "
    "only a code (like N290) names nothing.\n\n"
    "Examples:\n"
    'Remark: "Missing rendering provider NPI" -> {"field": "rendering provider NPI"}\n'
    'Remark: "Additional information required" -> {"field": null}\n'
    'Remark: "Resubmit with corrected info" -> {"field": null}\n\n'
    'Remark: "{remark}"\nReply with only JSON: {"field": "..."} or {"field": null}'
)


def to_date(value: str):
    return datetime.strptime(value, "%m/%d/%Y") if value else None


def apply_rules(row: dict) -> dict | None:
    """Decide what code can decide. Return None to send the line to the model."""
    codes = row["reason_codes"].split()
    first = codes[0] if codes else ""
    if any(c.startswith("PR-") for c in codes):
        return {"action": "bill_patient", "reason": "Patient deductible or coinsurance"}
    if first == "CO-45":
        return {"action": "post", "reason": "Contractual adjustment"}
    if first == "CO-18":
        if row["original_paid"] == "yes":
            return {"action": "write_off", "reason": "Duplicate; original claim was paid"}
        return {"action": "human", "reason": "Duplicate; original not confirmed paid"}
    if first == "CO-29":
        dos, sent = to_date(row["dos"]), to_date(row["original_submit_date"])
        limit = row["payer_filing_limit_days"]
        if not (dos and sent and limit):
            return {"action": "human", "reason": "Timely filing; dates missing"}
        if (sent - dos).days <= int(limit):
            return {"action": "appeal", "reason": "Filed within the limit; send proof"}
        return {"action": "write_off", "reason": "Filed after the payer's limit"}
    if first == "CO-97":
        billed, expected = row["modifier_billed"], row["modifier_expected"]
        if not (billed and expected):
            return {"action": "human", "reason": "Bundled; modifier facts missing"}
        if billed != expected:
            return {"action": "correct_and_resubmit", "reason": "Wrong modifier billed"}
        return {"action": "appeal", "reason": "Modifier correct; appeal the bundling"}
    # Guardrail: a fact the policy needs is missing, so a person decides, not the model.
    required = {"CO-197": ["auth_on_file"], "CO-50": ["records_available"]}
    missing = [f for f in required.get(first, []) if not row[f]]
    if missing:
        return {"action": "human", "reason": f"Missing fact: {', '.join(missing)}"}
    if first in ("CO-16", "CO-197", "CO-50"):
        return None  # judgment call: send to the model
    return {"action": "human", "reason": f"No policy for {first}"}


def build_prompt(facts: dict) -> str:
    return (
        "You triage denied anesthesia claim lines. Apply the policy to the facts. "
        "Do not use outside knowledge. If a fact the policy needs is missing, "
        "answer human.\n\n"
        f"POLICY:\n{POLICY}\n\n"
        f"FACTS: {json.dumps(facts)}\n\n"
        "Reply with only this JSON: "
        '{"action": "appeal|correct_and_resubmit|write_off|human", "reason": "one sentence"}'
    )


def parse(text: str) -> dict:
    """Pull the JSON out of the reply; anything unusable goes to a person."""
    start, end = text.find("{"), text.rfind("}")
    try:
        answer = json.loads(text[start:end + 1])
        if answer.get("action") in ACTIONS:
            return answer
    except ValueError:
        pass
    return {"action": "human", "reason": "Model reply was not valid JSON"}


def ask_field(llm, remark: str) -> str | None:
    """Ask the model which field a CO-16 remark names. None means it names nothing."""
    reply = llm.invoke(FIELD_PROMPT.replace("{remark}", remark)).content
    try:
        field = json.loads(reply[reply.find("{"):reply.rfind("}") + 1]).get("field")
    except (ValueError, AttributeError):
        return None
    return field.strip() if isinstance(field, str) and field.strip() else None


def facts_for(row: dict) -> dict:
    """Only the facts the policy uses. Blank ones are left out so the model sees 'missing'."""
    keys = ["auth_on_file", "service_urgent", "records_available"]
    facts = {"reason_code": row["reason_codes"].split()[0],
             "procedure": f"{row['code']} {row['description']}"}
    facts.update({k: row[k] for k in keys if row.get(k)})
    return facts


def decide(row: dict, llm) -> tuple[dict, str]:
    """Choose the action for one line. Returns the answer and who decided, rule or model."""
    answer = apply_rules(row)
    if answer:
        return answer, "rule"
    if row["reason_codes"].split()[0] == "CO-16":
        field = ask_field(llm, row["remark"]) if row["remark"] else None
        if field:
            return {"action": "correct_and_resubmit", "reason": f"Fix: {field}"}, "model"
        return {"action": "human", "reason": "Remark does not name a field"}, "model"
    return parse(llm.invoke(build_prompt(facts_for(row))).content), "model"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="only run the first N lines")
    parser.add_argument("--model", default=MODEL, help="Ollama model name")
    args = parser.parse_args()
    output = Path(f"model_answers_{args.model.replace(':', '-')}.csv")

    llm = ChatOllama(model=args.model, temperature=0, reasoning=False, num_predict=120)
    df = pd.read_csv(INPUT, dtype=str).fillna("")
    if args.limit:
        df = df.head(args.limit)

    with output.open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["file", "line", "reason_code", "action", "reason",
                         "decided_by", "seconds"])
        for row in df.to_dict("records"):
            code = row["reason_codes"].split()[0] if row["reason_codes"] else ""
            started = time.time()
            answer, decided_by = decide(row, llm)
            seconds = round(time.time() - started, 1)
            writer.writerow([row["file"], row["line"], code, answer["action"],
                             answer.get("reason", ""), decided_by, seconds])
            out.flush()  # results are saved as you go, so a crash loses nothing
            print(f"{row['file']} line {row['line']}: {code} -> "
                  f"{answer['action']} [{decided_by}] ({seconds}s)")

    print(f"Done. Answers saved to {output}")


if __name__ == "__main__":
    main()
