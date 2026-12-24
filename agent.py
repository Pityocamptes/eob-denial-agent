"""Denial triage agent with a human review step (LangGraph).

Same decisions as run_lines.py (rules, guardrail, model), then the graph pauses
and a person approves or overrides every model decision and every line sent to
a person. Nothing is final until it is reviewed.

Usage (PowerShell, in your project folder with the venv active):
    pip install langgraph
    python agent.py --limit 20             # about 8 lines to review
    python agent.py --model lfm3           # any model from `ollama list`

Writes triage_results_<model>.csv (every line, the agent's action and yours)
and appends each change you make to overrides.csv.
"""
import argparse
import csv
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import TypedDict

import pandas as pd
from langchain_ollama import ChatOllama
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from run_lines import INPUT, MODEL, apply_rules, ask_field, build_prompt, facts_for, parse

OVERRIDES = Path("overrides.csv")
# Facts shown to the reviewer, so they check the data itself, not the model's summary of it.
FACT_KEYS = ["dos", "auth_on_file", "service_urgent", "records_available", "original_paid",
             "original_submit_date", "payer_filing_limit_days", "modifier_billed",
             "modifier_expected"]
KEYS = {"a": "appeal", "r": "correct_and_resubmit", "w": "write_off",
        "h": "human", "p": "post", "b": "bill_patient"}


class State(TypedDict):
    lines: list[dict]
    decisions: list[dict]


def build_graph(llm, limit: int | None):
    def load(state: State):
        df = pd.read_csv(INPUT, dtype=str).fillna("")
        if limit:
            df = df.head(limit)
        return {"lines": df.to_dict("records")}

    def triage(state: State):
        lines = []
        for row in state["lines"]:
            code = row["reason_codes"].split()[0] if row["reason_codes"] else ""
            answer = apply_rules(row)
            if answer:
                decided_by, seconds = "rule", 0.0
            else:
                started = time.time()
                if code == "CO-16":
                    field = ask_field(llm, row["remark"]) if row["remark"] else None
                    answer = ({"action": "correct_and_resubmit", "reason": f"Fix: {field}"}
                              if field else
                              {"action": "human", "reason": "Remark does not name a field"})
                else:
                    answer = parse(llm.invoke(build_prompt(facts_for(row))).content)
                decided_by, seconds = "model", round(time.time() - started, 1)
            print(f"  {row['file']} line {row['line']}: {code} -> {answer['action']} "
                  f"[{decided_by}] ({seconds}s)")
            lines.append({**row, "reason_code": code, "agent_action": answer["action"],
                          "agent_reason": answer.get("reason", ""), "decided_by": decided_by})
        return {"lines": lines}

    def review(state: State):
        # Pauses here. On resume this node runs again from the top, so it has no side effects.
        pending = [{"file": l["file"], "line": l["line"], "reason_code": l["reason_code"],
                    "procedure": f"{l['code']} {l['description']}", "billed": l["billed"],
                    "remark": l.get("remark", ""),
                    "facts": {k: l[k] for k in FACT_KEYS if l.get(k)},
                    "action": l["agent_action"],
                    "reason": l["agent_reason"], "decided_by": l["decided_by"]}
                   for l in state["lines"]
                   if l["decided_by"] == "model" or l["agent_action"] == "human"]
        decisions = interrupt(pending) if pending else []
        return {"decisions": decisions}

    def finalize(state: State):
        """Combine the agent's action with the person's decision for every line."""
        by_line = {(d["file"], d["line"]): d for d in state["decisions"]}
        rows = []
        for l in state["lines"]:
            d = by_line.get((l["file"], l["line"]))
            if d is None:
                review_result, final, note = "not reviewed (rule)", l["agent_action"], ""
            elif d["choice"] == "approve":
                review_result, final, note = "approved", l["agent_action"], ""
            elif d["choice"] == "skip":
                review_result, final, note = "skipped", "human", ""
            else:
                review_result, final, note = "overridden", d["choice"], d.get("note", "")
            rows.append({"file": l["file"], "line": l["line"], "reason_code": l["reason_code"],
                         "agent_action": l["agent_action"], "agent_reason": l["agent_reason"],
                         "decided_by": l["decided_by"], "review": review_result,
                         "final_action": final, "note": note})
        return {"lines": rows}

    g = StateGraph(State)
    g.add_node("load", load)
    g.add_node("triage", triage)
    g.add_node("review", review)
    g.add_node("finalize", finalize)
    g.add_edge(START, "load")
    g.add_edge("load", "triage")
    g.add_edge("triage", "review")
    g.add_edge("review", "finalize")
    g.add_edge("finalize", END)
    return g.compile(checkpointer=InMemorySaver())


def ask_person(item: dict, n: int, total: int) -> dict:
    print(f"\n[{n}/{total}] {item['file']} line {item['line']}  {item['reason_code']}  "
          f"{item['procedure']}  billed ${item['billed']}")
    if item["remark"]:
        print(f"  Payer remark: {item['remark']}")
    facts = {k: v for k, v in item["facts"].items() if k != "dos"}
    if facts:
        print("  Facts: " + ", ".join(f"{k}={v}" for k, v in facts.items()))
    print(f"  Agent ({item['decided_by']}): {item['action']}  {item['reason']}")
    options = "  ".join(f"{k}={v}" for k, v in KEYS.items())
    while True:
        raw = input(f"  Enter=approve  {options}  s=skip > ").strip().lower()
        if raw == "":
            return {"file": item["file"], "line": item["line"], "choice": "approve"}
        if raw == "s":
            return {"file": item["file"], "line": item["line"], "choice": "skip"}
        if raw in KEYS:
            if KEYS[raw] == item["action"]:
                return {"file": item["file"], "line": item["line"], "choice": "approve"}
            note = input("  Why? (optional) > ").strip()
            return {"file": item["file"], "line": item["line"], "choice": KEYS[raw], "note": note}
        print("  Not an option, try again.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="only run the first N lines")
    parser.add_argument("--model", default=MODEL, help="Ollama model name")
    args = parser.parse_args()
    tag = args.model.replace(":", "-")

    llm = ChatOllama(model=args.model, temperature=0, reasoning=False, num_predict=120)
    graph = build_graph(llm, args.limit)
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}

    print(f"Triage with {args.model}:")
    result = graph.invoke({"lines": [], "decisions": []}, config)

    if "__interrupt__" in result:
        items = result["__interrupt__"][0].value
        print(f"\n{len(items)} lines need your review.")
        decisions = [ask_person(item, i, len(items)) for i, item in enumerate(items, 1)]
        result = graph.invoke(Command(resume=decisions), config)

    rows = result["lines"]
    out = Path(f"triage_results_{tag}.csv")
    pd.DataFrame(rows).to_csv(out, index=False)

    changed = [r for r in rows if r["review"] == "overridden"]
    if changed:
        new_file = not OVERRIDES.exists()
        with OVERRIDES.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new_file:
                w.writerow(["when", "file", "line", "reason_code", "agent_action",
                            "your_action", "decided_by", "note"])
            stamp = datetime.now().isoformat(timespec="seconds")
            for r in changed:
                w.writerow([stamp, r["file"], r["line"], r["reason_code"], r["agent_action"],
                            r["final_action"], r["decided_by"], r["note"]])

    reviewed = [r for r in rows if r["review"] != "not reviewed (rule)"]
    counts = {k: sum(r["review"] == k for r in reviewed) for k in ("approved", "overridden", "skipped")}
    print(f"\nWrote {out}: {len(rows)} lines, {len(reviewed)} reviewed "
          f"({counts['approved']} approved, {counts['overridden']} overridden, "
          f"{counts['skipped']} skipped).")
    if reviewed:
        print(f"Override rate: {counts['overridden'] / len(reviewed):.0%}")
    if changed:
        print(f"Logged {len(changed)} override(s) to {OVERRIDES}")


if __name__ == "__main__":
    main()
