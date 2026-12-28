"""Test work_line.py on every test line with a stand-in for the model.

Usage:  python test_work_line.py
"""
from collections import Counter

from draft_notes import FRESH_LINES, LINES, all_rows, pick_lines, plan_note
from test_draft_checker import good_body
from work_line import BusinessError, sample, work


class Reply:
    def __init__(self, content: str):
        self.content = content


class StandIn:
    """Answers like a model that never makes a mistake, or always fails if broken."""

    def __init__(self, line: dict, broken: bool = False, bad_note: bool = False):
        self.line, self.broken, self.bad_note = line, broken, bad_note

    def invoke(self, prompt: str) -> Reply:
        if self.broken:
            raise ConnectionError("Ollama is not running")
        action = self.line["expected_action"]
        if "Remark:" in prompt:
            return Reply('{"field": null}' if action == "human" else '{"field": "the named field"}')
        if "triage denied" in prompt:
            return Reply(f'{{"action": "{action}", "reason": "test"}}')
        body = good_body(plan_note(self.line, action))
        return Reply(body + (" The balance due is $412.50." if self.bad_note else ""))


def run(line: dict, changes: dict | None = None, **kind) -> tuple[str, dict]:
    """Returns the status main() would give, and the result."""
    item = {**sample(f"{line['file']}|{line['line']}"), **(changes or {})}
    try:
        result = work(item, lambda size: StandIn(line, **kind))
        return result["status"], result
    except BusinessError as error:
        return "business_exception", {"error": str(error)}
    except Exception as error:
        return "system_exception", {"error": str(error)}


def main() -> None:
    lines, statuses = all_rows(LINES, FRESH_LINES), Counter()
    for line in lines:
        status, result = run(line)
        statuses[status] += 1
        if line["expected_action"] == "human":
            assert status == "business_exception", (line, result)
        else:
            assert (status, result["action"]) == ("success", line["expected_action"]), (line, result)
            drafted = line["expected_action"] in ("appeal", "correct_and_resubmit")
            assert bool(result["note_body"]) == drafted, (line, result)
            assert result["review"] == ("routine" if drafted or result["decided_by"] == "model" else "none"), result
    print(f"{len(lines)} lines: {dict(statuses)}")

    bundled = next(l for l, action in pick_lines(None) if l["reason_codes"] == "CO-97")
    line = next(l for l, action in pick_lines(None) if l["reason_codes"] == "CO-29")
    rule = next(l for l in lines if l["expected_action"] == "post")
    cases = [
        ("a bad note is a success, but flagged", run(line, bad_note=True), "success", "flagged"),
        ("Ollama down", run(line, broken=True), "system_exception", None),
        ("Ollama down, but a rule decides", run(rule, broken=True), "success", "none"),
        ("Ollama down, but code writes the note", run(bundled, broken=True), "success", "routine"),
        ("no procedure code", run(line, {"code": ""}), "business_exception", None),
        ("no claim number", run(line, {"claim_number": None}), "business_exception", None),
        ("billed amount isn't a number", run(line, {"billed": "abc"}), "business_exception", None),
        ("a modifier with no known meaning", run(bundled, {"modifier_billed": "QS", "modifier_expected": "QS"}),
         "success", "flagged"),
        ("a date that can't be read", run(line, {"reason_codes": "CO-29", "original_submit_date": "soon",
                                                 "payer_filing_limit_days": "90"}), "business_exception", None),
    ]
    for name, (status, result), wanted, review in cases:
        ok = status == wanted and (review is None or result["review"] == review)
        print(f"  {'ok  ' if ok else 'FAIL'} {name}: {status}")
        assert ok, result


if __name__ == "__main__":
    main()
