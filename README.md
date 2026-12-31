# EOB Denial Triage Agent

[![Gate](https://github.com/Pityocamptes/eob-denial-agent/actions/workflows/gate.yml/badge.svg)](https://github.com/Pityocamptes/eob-denial-agent/actions/workflows/gate.yml)

Triages denied claim lines from Explanation of Benefits (EOB) files: rules decide what code can decide, a local LLM handles the judgment calls, and anything uncertain goes to a person. For lines worth pursuing, code writes the appeal or correction note from templates, and a person reads it before it goes out.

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

130 claim lines: 81 from the sample EOBs plus 49 generated denials covering all but one of the policy branches (see Limits). 104 lines are decided by rules and 26 by the model.

| Run | Model lines | CO-16 | Wrong actions | Overall |
|---|---|---|---|---|
| lfm3 (1.7B) | 26 | 10/16 (62%) | 1 | 124/130 (95%) |
| mimo-v2.6 (9B), no guardrail | 31 | 15/16 (94%) | 1 | 128/130 (98%) |
| **mimo-v2.6 (9B) + guardrail** | 26 | 15/16 (94%) | **0** | **129/130 (99%)** |

Misses are scored two ways:

- **Safe miss:** the agent sent a line to a person when it could have acted. That costs review time.
- **Wrong action:** the agent took the wrong action. That costs money or an appeal window, so this is the number that has to be zero.

## The gate

`score.py` exits 1 if any of these is true, and GitHub Actions runs it on every push:

- Any action is wrong, however good the accuracy is.
- Accuracy is below the baseline, 129 of 130. Sending every line to a person has no wrong actions, but it fails here.
- The answers don't cover all 130 test lines exactly once, so a short run can't pass.
- A past override is missed again after it was fixed, or its claim line was changed in or dropped from the test set.

`test_score.py` proves it by planting each failure. The push also runs `test_draft_checker.py`, `test_work_line.py` and `test_record_review.py`.

GitHub can't run the local model, so it scores the saved answers in `model_answers_mimo-v2.6.csv`. After changing a prompt, a rule or the model, run `run_lines.py` again and push the new answers. Until then the gate is scoring the old ones.

### Overrides become permanent test cases

When a reviewer overrides the agent, `python add_cases.py` saves that line to `override_cases.csv` with the right action, the reviewer's note and its own copy of the facts.

- A new case is a `known_miss`. Sending it to a person is allowed, but a wrong action fails the gate.
- When a run gets it right, `python add_cases.py --fixed "file|line"` locks it. After that, even sending it to a person fails.

The first case is `EOB_01_Acme.pdf|5`. The payer's remark names the start and end time, but the model says it names nothing. It is still a known miss.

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

First run, mimo-v2.6 on 20 lines: 9 reviewed, 8 approved, 1 overridden (11% override rate). Results go to `triage_results_<model>.csv`, and each override is added to `overrides.csv` with a timestamp and the reviewer's note. From there it becomes a [permanent test case](#overrides-become-permanent-test-cases).

## Writing the notes (draft_notes.py)

For each line marked `appeal` or `correct_and_resubmit`:

1. **Code writes the note** from a template for that denial code. It says only what the facts say, and code does any date math.
2. **Anything only a person would know is a blank,** such as `[FILL IN: authorization number]`.
3. **Code checks the note.** Every number, date, code and modifier has to match a fact, and every blank has to be marked. If the check finds a problem, the note is flagged.
4. **A person reads every note** with `review_drafts.py` and fills in the blanks.

### Why the model doesn't write the notes anymore

It used to, and it was measured. The model is good at reading a payer's remark and choosing an action, so it still does that. Letting it write the note added errors but no information, because code already had every fact. The model column is the last saved run on each set.

| Notes, both test sets | Model | Templates |
|---|---|---|
| Notes | 81 | 81 |
| Passed the checker | 74 | 81 |
| Average time to write | 26 seconds | no model call |

Passing the checker wasn't enough. In the last real run, a robot worked 49 generated denials with the model still writing every note except the CO-97 ones. All 20 of its notes passed, and 6 of them read badly: 3 used the denial code as the line's name, 2 said the code was denied, and 1 said the corrected claim includes a name nobody had filled in.

The templates also fixed two claims that came from the prompt, not the model. It said there was no authorization *because* the service was urgent, and that an authorization on file was not on the claim. The facts don't say either, so the templates don't.

`--by-model` still has the model write the notes, so the results below can be reproduced.

### Results when the model wrote them

mimo-v2.6, with the facts in the prompt, one retry when the check failed, and scored with the current checker:

| Run | Notes | Passed first try | Passed after one retry |
|---|---|---|---|
| First prompt | 41 | 18/41 (44%) | no retry yet |
| Revised prompt + retry | 41 | 34/41 (83%) | 37/41 (90%) |
| **Official modifier meanings, new claims** | 40 | 32/40 (80%) | **37/40 (93%)** |

The third run is the fair one. The prompt was never tuned on its 40 claims, which have new patients, providers, procedures, dates and payer remarks, and it was not changed after reading the results. The first two runs share the 41 lines the prompt was tuned on.

The second run used to be listed here as 40/41. The checker has since learned to catch false reasons for a modifier, and four of those notes have one. Only final drafts are saved, so its first-try score assumes the three notes that needed a retry would still fail today.

The checker found no invented numbers, dates, codes or modifiers in any run.

**Passing the check is not the same as being right.** Every note in the fresh run was read against its facts:

| What reading found | Notes |
|---|---|
| Flagged for a sentence that is true (false alarm) | 3 of the 3 flagged |
| Passed, but says the code was denied ("CO-16 was denied for line 01630") | 3 of 37 |
| Passed, but uses the code as the line's name ("line CO-97"), which the prompt forbids | 6 of 37 |
| Passed, but starts with a stray list of codes ("CO-97, 01214, QK, AA") | 1 of 37 |
| Wrong modifier meaning, made-up reason, or denial blamed on the modifier | 0 of 40 |

- **Giving the model the real definitions worked.** The earlier runs made up reasons for modifiers. This one didn't.
- **The new blind spot is the denial code.** A payer would probably still understand those 9 notes, but they are wrong, and the checker only confirms that the code appears somewhere. One of the three flagged notes makes the same mistake, which isn't what it was flagged for.
- **The false alarms come from sentence shape.** All three give the correct meaning, but in a sentence that also mentions the denial or the replacement modifier.
- **CO-97 caused all 3 flags and all 8 retries.** The other 16 notes all passed on the first try.

What the earlier runs taught the checker:

- **First run:** 8 of the 26 notes that passed the original checker called a corrected claim an appeal.
- **Second run:** four notes gave a false or unsupported reason for a modifier. One said QZ was billed because the patient was of extreme age.

`test_draft_checker.py` plants 1,172 errors in 81 correct notes. The checker catches all of them with no false alarms, but those are the kinds of error it was built for.

## Running it as a robot (UiPath or Power Automate)

`work_line.py` works one claim line from a JSON file and writes a JSON result, so any robot can call it. The UiPath side is in [uipath-eob-denial-automation](https://github.com/Pityocamptes/uipath-eob-denial-automation), with a dispatcher, a performer, a reviewer and a reporter. The Power Automate Desktop version is in [powerautomate-eob-denials](https://github.com/Pityocamptes/powerautomate-eob-denials).

`record_review.py` checks what people decided afterward. An answer is saved as an override only if the model chose the action, the person picked a different one, and they said the agent could have known. Lines that rules decided, or that were missing a fact, are not the model's mistakes.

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
python score.py model_answers_lfm3.csv   # scores a specific run (this one fails the gate)
python test_score.py                     # plants failures to test the gate, no model needed
python agent.py --limit 20               # triage, then review each model decision and human line
python add_cases.py                      # turn new overrides into permanent test cases

python test_draft_checker.py             # tests the checker, no model needed
python draft_notes.py                    # writes all 41 notes from the templates
python make_fresh_lines.py               # builds the 40 new claims (same seed, same output)
python draft_notes.py --fresh            # notes for the new claims
python draft_notes.py --by-model --limit 5   # have the model write 5 notes instead
python draft_notes.py --recheck drafts_first_run.csv   # score saved drafts, no model needed
python review_drafts.py --practice       # try the review step on 6 practice notes
python review_drafts.py                  # review the newest drafts

python test_work_line.py                 # tests the robot command with a stand-in model
python test_record_review.py             # tests the override check, no model needed
python work_line.py --check              # is Ollama up and the model ready?
python work_line.py --sample "EOB_01_Acme.pdf|1"   # work one test line
```

Each run saves to `model_answers_<model>.csv`, so runs of different models don't overwrite each other.

## Files

| File | What it does |
|---|---|
| `answer_key.csv`, `answer_key_lines.csv` | Claim headers and service lines from the sample EOBs |
| `make_denial_data.py` | Adds denial lines and facts, and writes the expected answer for each line |
| `denial_test_lines.csv` | The 130-line test set with expected and acceptable actions |
| `run_lines.py` | Rules, guardrail and model calls; writes one answer per line |
| `score.py` | Accuracy by reason code, with safe misses and wrong actions counted separately. Exits 1 if the run fails the gate |
| `add_cases.py`, `override_cases.csv` | Turns reviewed overrides into permanent test cases, and the cases so far |
| `test_score.py` | Plants failures in a good run to test the gate |
| `.github/workflows/gate.yml` | Runs the gate and the tests on every push |
| `agent.py` | LangGraph version with a human review pause; writes `triage_results_<model>.csv` and `overrides.csv` |
| `draft_notes.py` | Writes the notes from templates and checks them, or has the model write them with `--by-model`; writes `drafts_<writer>.csv` and `.md` |
| `draft_checker.py` | Compares a draft with its facts. Plain code, no model |
| `test_draft_checker.py` | Plants errors in correct notes to test the checker |
| `review_drafts.py` | Approve, edit, fill in or reject each note |
| `drafts_first_run.csv`, `drafts_mimo-v2.6.csv` | Drafts from the first and second runs |
| `make_fresh_lines.py`, `fresh_lines.csv`, `fresh_claims.csv` | 40 new claims the prompt was never tuned on |
| `drafts_mimo-v2.6_fresh.csv` | Drafts for those claims, the third run |
| `work_line.py`, `test_work_line.py` | Works one line for a robot, and its tests |
| `record_review.py`, `test_record_review.py` | Finds overrides in the answers a robot collected, and its tests |

## Limits

- The test set is generated from the same policy the rules use, so 100% on rule lines shows the code matches the policy, not that the policy is right for a real payer.
- One policy branch has no triage test line: CO-197 with no authorization on an urgent service. The fresh set covers it for drafting only.
- The fresh set has been read, so it can't be a fair test again. A change to a prompt needs new claims from a different seed.
- The templates cover five denial codes. Any other note goes to a person to write.
- If a payer's remark mentions an attachment or an appeal, the checker flags the note, even though the words are the payer's.
- **The sample EOBs only contain CO-97 denials,** so working them never calls the model. The 49 generated denials cover the codes that do.
- 24 of the 40 fresh notes are CO-97. The other four codes have 4 notes each, too few to score separately.
- 16 CO-16 remarks is a small sample. Real payer text varies far more.
- The policy is simplified for testing and is not billing advice.
- On a laptop CPU, mimo-v2.6 takes several seconds per model line. Rules take no time, which is why they handle most lines.

## Next

- A triage test line for CO-197 with an urgent service.
- A policy rule for CO-4 (procedure code inconsistent with modifier).
- More varied CO-16 remarks, and remarks taken from the actual EOB text.
