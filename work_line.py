"""Work one denied claim line: decide the action, draft the note, check it.

This is the part a robot calls. UiPath or Power Automate writes one line to a
JSON file, runs this, and reads the result file.

Usage:
    python work_line.py --check                          # is the model ready? run once, in Init
    python work_line.py --in line.json --out result.json # work one line
    python work_line.py --sample "EOB_01_Acme.pdf|1"     # try a line from the test set
    python work_line.py --sample "EOB_01_Acme.pdf|1" --save-input line.json
                                                         # write that line as an example input
The result always has "status":
    success             The line was worked. If "review" is "flagged", a person has to
                        fix the note. If it is "routine", a person still reads it.
    business_exception  The line itself can't be worked, such as a missing fact.
                        Send it to a person. Trying again won't help.
    system_exception    Something broke, such as Ollama not running. Try again.
    ready               Only from --check.
The exit code is 1 for a system_exception and 0 for everything else.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

MODEL = "mimo-v2.6"
TIMEOUT = 300  # seconds to wait for the model before calling it a system exception

# Facts can be blank. These can't, because every line has them.
REQUIRED = ["file", "line", "code", "description", "billed", "reason_codes", "dos"]
FACTS = ["auth_on_file", "service_urgent", "original_submit_date", "payer_filing_limit_days", "original_paid",
         "modifier_billed", "modifier_expected", "records_available", "remark"]
CLAIM = ["claim_number", "patient_name", "member_id", "provider"]


class BusinessError(Exception):
    """The line can't be worked as it is. Retrying won't help."""


def clean(item: dict) -> dict:
    """Turn whatever the robot sent into plain text fields, and refuse what can't be worked."""
    if not isinstance(item, dict):
        raise BusinessError("The input is not one claim line")
    line = {k: "" if v is None else str(v).strip() for k, v in item.items()}
    missing = [k for k in REQUIRED if not line.get(k)]
    if missing:
        raise BusinessError(f"Missing from the claim line: {', '.join(missing)}")
    for key in FACTS + CLAIM:
        line.setdefault(key, "")
    return line


def work(item: dict, get_llm) -> dict:
    """Work one line. get_llm is only called if the model is needed."""
    from draft_notes import DRAFTED, draft, heading, model_tries, plan_note
    from run_lines import decide

    line = clean(item)
    try:
        float(line["billed"])
        answer, decided_by = decide(line, get_llm(120))
    except ValueError as error:  # a date or number that can't be read
        raise BusinessError(f"Can't read a value on the claim line: {error}") from error
    result = {"status": "success", "action": answer["action"], "decided_by": decided_by,
              "reason": answer.get("reason", ""), "review": "none", "review_reasons": [],
              "note_heading": "", "note_body": "", "tries": 0}
    if answer["action"] == "human":
        raise BusinessError(result["reason"] or "Needs a person to decide")
    if decided_by == "model":
        result["review"] = "routine"
        result["review_reasons"].append("The model chose the action")

    if answer["action"] in DRAFTED:
        absent = [k for k in CLAIM if not line[k]]
        if absent:
            raise BusinessError(f"Can't address the note without: {', '.join(absent)}")
        plan = plan_note(line, answer["action"])
        if plan is None:
            result["review"] = "flagged"
            result["review_reasons"].append("No template for this note, so a person has to write it")
            return result
        body, problems, first = draft(get_llm(300), plan)
        result.update(note_heading=heading(line, line, answer["action"]), note_body=body, tries=model_tries(plan, first),
                      review="flagged" if problems else "routine")
        result["review_reasons"] += problems or ["A person reads every note before it goes out"]
    return result


class LazyModel:
    """Loads the model library on first use, so lines decided by rules stay fast."""

    def __init__(self, model: str, num_predict: int):
        self.model, self.num_predict, self.llm = model, num_predict, None

    def invoke(self, prompt: str):
        if self.llm is None:
            from langchain_ollama import ChatOllama
            self.llm = ChatOllama(model=self.model, temperature=0, reasoning=False, num_predict=self.num_predict,
                                  client_kwargs={"timeout": TIMEOUT})
        return self.llm.invoke(prompt)


def ollama(path: str, data: dict | None = None) -> dict:
    host = os.environ.get("OLLAMA_HOST", "").strip().replace("0.0.0.0", "127.0.0.1") or "127.0.0.1:11434"
    if "://" not in host:
        host = "http://" + host
    body = json.dumps(data).encode() if data else None
    request = urllib.request.Request(host.rstrip("/") + path, body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as reply:
        return json.load(reply)


def check_ready(model: str) -> dict:
    """Is Ollama up, and does the model load? Loading it here means the first line isn't slow."""
    names = [m["name"] for m in ollama("/api/tags")["models"]]
    if model not in names and f"{model}:latest" not in names:
        raise RuntimeError(f"Ollama is running, but {model} isn't installed. Run: ollama pull {model}")
    ollama("/api/generate", {"model": model, "stream": False, "keep_alive": "30m"})
    return {"status": "ready", "model": model}


def sample(reference: str) -> dict:
    """Build an input from the test set, the way a dispatcher would."""
    from draft_notes import CLAIMS, FRESH_CLAIMS, FRESH_LINES, LINES, all_rows
    file, _, number = reference.partition("|")
    claims = {c["file"]: c for c in all_rows(CLAIMS, FRESH_CLAIMS)}
    for line in all_rows(LINES, FRESH_LINES):
        if (line["file"], line["line"]) == (file, number):
            return {k: line[k] for k in REQUIRED + FACTS} | {k: claims[file][k] for k in CLAIM}
    raise BusinessError(f"No line {reference} in the test set")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="make sure the model is ready")
    parser.add_argument("--in", dest="source", help="JSON file with one claim line")
    parser.add_argument("--sample", help='a test line, such as "EOB_01_Acme.pdf|1"')
    parser.add_argument("--save-input", help="with --sample: write the line to this file and stop")
    parser.add_argument("--out", help="write the result here as well as to the screen")
    parser.add_argument("--model", default=MODEL, help="Ollama model name")
    args = parser.parse_args()
    if not (args.check or args.source or args.sample):
        parser.error("use --check, --in or --sample")
    if args.out:  # so a robot can never read the last line's result by mistake
        Path(args.out).unlink(missing_ok=True)

    started, reference = time.time(), ""
    try:
        if args.check:
            result = check_ready(args.model)
        else:
            if args.sample:
                item = sample(args.sample)
            else:
                try:  # utf-8-sig copes with the invisible mark some Windows tools add
                    item = json.loads(Path(args.source).read_text(encoding="utf-8-sig"))
                except ValueError as error:
                    raise BusinessError(f"The input is not valid JSON: {error}") from error
            if isinstance(item, dict):
                reference = f"{item.get('file', '')}|{item.get('line', '')}"
            if args.save_input:
                Path(args.save_input).write_text(json.dumps(item, indent=2), encoding="utf-8")
                print(f"Wrote {args.save_input}")
                return 0
            result = work(item, lambda size: LazyModel(args.model, size))
    except BusinessError as error:
        result = {"status": "business_exception", "error": str(error)}
    except Exception as error:  # anything else is worth a retry
        result = {"status": "system_exception", "error": f"{type(error).__name__}: {error}"}

    result = {"reference": reference, **result, "seconds": round(time.time() - started, 1)}
    text = json.dumps(result, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 1 if result["status"] == "system_exception" else 0


if __name__ == "__main__":
    sys.exit(main())
