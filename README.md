# EOB Denial Triage Agent

Triages denied claim lines from Explanation of Benefits (EOB) files: rules decide what code can decide, a local LLM handles the judgment calls, and anything uncertain goes to a person.

It runs fully offline with [Ollama](https://ollama.com), so no claim data leaves the machine. All data in this repo is fake.

The EOB extraction that feeds this project is in [uipath-eob-document-understanding](https://github.com/Pityocamptes/uipath-eob-document-understanding).

## How it works

Each claim line goes through three layers, in order:

1. **Rules (code).** Patient balances (PR-), contractual adjustments (CO-45), duplicates (CO-18), timely filing (CO-29) and bundling (CO-97) are decided in Python. Unknown codes go to a person.
2. **Guardrail (code).** If a fact the policy needs is missing, such as whether an authorization is on file (CO-197) or whether medical records are available (CO-50), the line goes to a person before the model sees it.
3. **Model (local LLM).** Two kinds of work stay with the model:
   - **CO-197 and CO-50:** apply the written policy to the facts.
   - **CO-16 (missing information):** read the payer's free-text remark and name the field to fix. The model only extracts the field; code turns it into the action. A remark that names nothing goes to a person.

Possible actions: `post`, `bill_patient`, `appeal`, `correct_and_resubmit`, `write_off`, `human`.

## Results

130 claim lines: 81 from the sample EOBs plus 49 generated denials covering every policy branch. 104 lines are decided by rules and 26 by the model.

| Run | Model lines | CO-16 | Wrong actions | Overall |
|---|---|---|---|---|
| lfm3 (1.7B) | 26 | 10/16 (62%) | 1 | 124/130 (95%) |
| mimo-v2.6 (9B), no guardrail | 31 | 15/16 (94%) | 1 | 128/130 (98%) |
| **mimo-v2.6 (9B) + guardrail** | 26 | 15/16 (94%) | **0** | **129/130 (99%)** |

Misses are scored two ways:

- **Safe miss:** the agent sent a line to a person when it could have acted. That costs review time.
- **Wrong action:** the agent took the wrong action. That costs money or an appeal window, so this is the number that has to be zero.

## What the measurements changed

- **CO-97 moved to code.** With modifier codes in the prompt, lfm3 gave different answers to identical facts at temperature 0. Comparing two strings is a job for code.
- **CO-16 became extraction.** Asking the model to pick an action led it to match words ("Please resubmit with complete info" became a resubmit). Asking only "which field does this name?" is easier for the model, and the reviewer gets the field to fix.
- **A bigger model for reading text.** lfm3 missed most reworded remarks ("NPI for rendering clinician not on file"). mimo-v2.6 raised CO-16 from 62% to 94%.
- **A guardrail for missing facts.** The bigger model was more accurate but guessed "appeal" on a CO-50 line with no records fact. Checking for missing facts in code brought wrong actions to zero.

## Human review (agent.py)

`agent.py` runs the same triage as a LangGraph graph, then pauses. A person reviews every model decision and every line sent to `human`, seeing the claim line, the payer remark, the facts and the agent's choice. They approve, override with a note, or skip. Nothing is final until it is reviewed.

The reviewer judges against the same written policy, not their own knowledge, so each override marks a real agent error:

- **Approve** when the agent applied the policy to the facts correctly.
- **Override** with the right action and a note when it didn't, or when a `human` line has enough facts to decide.
- **Leave `human`** when deciding needs something not on the line (records, the original claim, an authorization).
- **Skip** when unsure. A skip counts as `human`, not as approval.

First run, mimo-v2.6 on 20 lines: 9 reviewed, 8 approved, 1 overridden (11% override rate). Results go to `triage_results_<model>.csv`, and each override is added to `overrides.csv` with a timestamp and the reviewer's note.

## Running it

Requirements: Python 3.10+, Ollama, and about 7 GB of free RAM for the 9B model.

```powershell
ollama pull mimo-v2.6
ollama pull lfm3                         # optional, for comparison

python -m venv .venv
.venv\Scripts\Activate.ps1
pip install langchain-ollama pandas langgraph

python make_denial_data.py               # builds denial_test_lines.csv (same seed, same output)
python run_lines.py                      # mimo-v2.6 by default
python run_lines.py --model lfm3         # any model from `ollama list`
python run_lines.py --limit 20           # first 20 lines only
python score.py                          # scores the newest run
python score.py model_answers_lfm3.csv   # scores a specific run
python agent.py --limit 20               # triage, then review each model decision and human line
```

Each run saves to `model_answers_<model>.csv`, so runs of different models don't overwrite each other.

## Files

| File | What it does |
|---|---|
| `answer_key.csv`, `answer_key_lines.csv` | Claim headers and service lines from the sample EOBs |
| `make_denial_data.py` | Adds denial lines and facts, and writes the expected answer for each line |
| `denial_test_lines.csv` | The 130-line test set with expected and acceptable actions |
| `run_lines.py` | Rules, guardrail and model calls; writes one answer per line |
| `score.py` | Accuracy by reason code, with safe misses and wrong actions counted separately |
| `agent.py` | LangGraph version with a human review pause; writes `triage_results_<model>.csv` and `overrides.csv` |

## Limits

- The test set is generated from the same policy the rules use, so 100% on rule lines shows the code matches the policy, not that the policy is right for a real payer.
- 16 CO-16 remarks is a small sample. Real payer text varies far more.
- The policy is simplified for testing and is not billing advice.
- On a laptop CPU, mimo-v2.6 takes several seconds per model line. Rules take no time, which is why they handle most lines.

## Next

- Draft appeal and correction notes for approved lines, with unknowns marked [FILL IN].
- A policy rule for CO-4 (procedure code inconsistent with modifier).
- More varied CO-16 remarks, and remarks taken from the actual EOB text.
