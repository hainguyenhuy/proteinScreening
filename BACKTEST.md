# MoonProt backtests

The [experience-1 summary](runs/experience-1/README.md) links to the five current
protein investigations, the audit and the new improvement library.

## Historical workflow verification

These runs predate the change to a single Reflector after the final Chair report.
See [the run guide](RUNNING.md) for the current workflow.

The live smoke tests used previously saved target and feedback files from the
read-only MoonProt backtests. Inference and tool calls ran again. Each task
opened its feedback file only after writing the Chair's report. The
[run guide](RUNNING.md) describes how to run a fresh backtest from MongoDB.
The older sample folders below were removed during the cleanup for `experience-1`.
Their paths are historical references. Run data is ignored by Git.

## File-based Explorer harness

These runs used the saved RPS3 input and one earlier PRDX6 library entry.
The [harness guide](harness/README.md) explains the paths.

- In the [Granite run](runs/harness-files-checked/moonprot-11/review.md), all three
  reviewers received [the same experience](runs/harness-files-checked/moonprot-11/round-1/context/library/experience.json).
  Across two rounds they returned 93 verdicts for 31 actions. The Chair retained the
  first checkpoint and [changed the context skill](runs/harness-files-checked/moonprot-11/round-2/adopted.diff)
  at the end of round two. That run ended before the revised skill could be tried.
- In the [Granite and Qwen run](runs/harness-review/moonprot-11/review.md), all three
  reviewers received the [experience file](runs/harness-review/moonprot-11/round-1/context/library/experience.json)
  and supplied 99 verdicts for 33 actions across two rounds. In round one the Chair selected the
  [Agent reviewer's skill edit](runs/harness-review/moonprot-11/round-1/context/pool/agent1/changes.diff)
  and the [Bio reviewer's guidance edit](runs/harness-review/moonprot-11/round-1/context/pool/bio1/changes.diff).
  The validator rejected a malformed script proposal. Compare the
  [adopted diff](runs/harness-review/moonprot-11/round-1/adopted.diff) with the
  [round two files](runs/harness-review/moonprot-11/H2/). In round two the Explorer
  used the new guidance and loaded the revised skill. The
  replacement discarded earlier search instructions and narrowed the evidence
  criteria. This demonstrates that the edit took effect. Its scientific value
  remains unverified.

The earlier runs below used JSON checkpoints. Their audits remain readable.

## Two rounds and transfer between targets

Granite 4.2 8B ran the Explorer, Agent Domain Reviewer and graph updates.
Qwen3 32B ran the Executor, Bio Domain Reviewer, Chair and post-task Reflector.
The [mixed run](runs/graph-trial/audit.json) provides a trace of failures, review
and recovery before the additional argument constraints described below.

| Protein | Observable actions | Reviewer verdicts | Observations after round 2, molecular / relational / conditional |
| --- | --- | --- | --- |
| [PRDX6, ID 5](runs/graph-trial/moonprot-5/review.md) | 26 | 78 | 2 / 2 / 4 |
| [RPS3, ID 11](runs/graph-trial/moonprot-11/review.md) | 25 | 75 | 2 / 4 / 4 |

Follow a specific correction in the [RPS3 round 1 record](runs/graph-trial/moonprot-11/round-1.json).
The Explorer supplied `kind=pathway` to Reactome at `R1A3`. Both reviewers
identified the invalid argument and the Chair rejected the action. The
[adopted harness](runs/graph-trial/moonprot-11/H2.json) describes the two
allowed choices. In round 2, `R2A3` returned E7 through E10. Compare the
[Explorer graph](runs/graph-trial/moonprot-11/explorer-graph-2.json) with the
[reviewed graph](runs/graph-trial/moonprot-11/graph-2.json). The five proposed
cross-layer comparisons are model interpretations. They can be scientifically wrong.

The [library](runs/graph-trial/library.jsonl) received one entry after each
task. The [second task's experience](runs/graph-trial/moonprot-11/experience.json)
includes the first task's transferable fields. The audit checks the actual inputs
to the Explorer and all three reviewers. No raw MoonProt label file is passed
to those roles.

## Changes prompted by the tests

- Invalid argument names and enum values appeared in the two-round run. The
  generation schema now binds each catalog tool to its own argument fields.
  The provider validates the result again. The [one-round mixed-model repeat for RPS3](runs/graph-mixed-checked/moonprot-11/review.md)
  used the same prior PRDX6 entry. It returned one molecular, eight relational and
  four conditional observations with zero tool errors. It used 12 observable
  actions. The Chair retained the checkpoint.
- The model supplied an unsupported partner for a compartment query. A related
  query now requires an observed partner ID. A [Granite run before this check](runs/graph-final/moonprot-5/review.md)
  illustrates how a failed partner lookup can leave the conditional layer empty.
  The review pages still covered all 29 actions. The [Granite repeat for LTA4H](runs/graph-checked/moonprot-128/review.md)
  made four successful tool calls and collected two molecular, four relational
  and four conditional observations in one round. The frozen report made no
  specific localization claim.
- The Chair sometimes selected prose as a script. The runtime rejected those
  edits. The Chair now sees a validation error before selection and can supply
  a corrected revision.
- A Reflector credited context when no condition was present in the frozen report.
  The scoring check now marks a supplied localization missed in this case. The
  trace preserves the model response. The audit applies the same check when
  reading runs made before this correction.
- The final RPS3 repeat proposed an edit containing a named transcription factor
  from the answer. The transfer filter was then checked against that saved proposal.
  It drops the edit on both library write and subsequent read and preserves the
  general insight. The original trace and library file preserve what the model
  proposed for inspection.

## What the tests establish

The deterministic [test suite](tests/test_screening.py) exercises an edit to
every Explorer component in one round, then runs the resulting script and
plugin in the next. It also checks missing verdicts, cross-cell conflicts,
graph updates, paged reviews and transfer beyond four tasks. Live reviewers
chose which changes to make. No live run demonstrated improvement from changing
every component together.

The model may read function annotations through Swiss-Prot and UniProt during
the search. This exercise checks the workflow and retrieval of known evidence.
It cannot demonstrate discovery of an unknown function. Some model text ends at
schema field limits, and biological judgments still require independent review.

## Archive of the earlier implementation

The following results predate per-action review and the within-round Reflector.

Three distinct proteins ran through two review rounds each on cluster48. The
[run guide](RUNNING.md) explains how to reproduce the test. Publications were indexed
separately for all 702 MoonProt records. The backtest used three of the 255 records
with resolved, taxon-matched sequences.

| MoonProt ID | Protein | Models | Review of the frozen report |
| --- | --- | --- | --- |
| 5 | PRDX6, P30041 | Granite 4.2 8B and Qwen3 32B | Recovered broad peroxidase and phospholipase activities. The report did not establish the specific lysosomal contexts. The proposed microRNA regulation needs independent evidence. |
| 11 | RPS3, P23396 | Granite 4.2 8B and Qwen3 32B | The Chair flagged an observation it also cited. The runtime removed claims depending on that observation. The retained process hypothesis missed both the 40S role and NF-κB complex role. |
| 128 | LTA4H, P09960 | Granite 4.2 8B | Recovered the hydrolase and aminopeptidase activities broadly. Localization and an additional regulatory claim remain uncertain. Two invalid parameter sets were logged and the fallback obtained conditional evidence. |

The mixed run used Granite for the Explorer, Agent Domain Reviewer and Chair.
Qwen performed execution, biology review and reflection. Both models contributed
in both rounds. The audit verified the order of the stages and the records
supporting citations. PRDX6 yielded a reusable check that reached the RPS3 Explorer
and reviewers. The read-only database supplied the MoonProt labels after the report
was saved. The Reflector cited the indexed studies for each protein.

The audit checks software behavior. An LLM can overestimate a match by crediting
evidence absent from the frozen report, as it did for RPS3. Some model-generated
explanations ended at their field-length limits. Swiss-Prot annotations were
available during investigation, so this test measures retrieval and synthesis.
It cannot establish novel function discovery or an accuracy estimate.

The first mixed run exposed an erroneous instruction to replace a required
Reactome argument. The revised validator rejected that exact proposal when replayed.
It also exposed a round consisting entirely of cached results. The revised
coverage logic tries an unused source for a layer without new observations.

### Local artifacts

- [Mixed audit](runs/verified/audit.json) and [experience library](runs/verified/library.jsonl)
- [PRDX6 report](runs/verified/moonprot-5/report.json) and [reflection](runs/verified/moonprot-5/reflection.json)
- [RPS3 report](runs/verified/moonprot-11/report.json) and [reflection](runs/verified/moonprot-11/reflection.json)
- [LTA4H report](runs/verified-granite/moonprot-128/report.json) and [reflection](runs/verified-granite/moonprot-128/reflection.json)
- [Publication coverage](data/moonprot_studies/summary.json)

Generated data and traces are intentionally ignored by Git. They remain in this workspace.

### RPS3 follow-up

A [Granite-only repeat](runs/verified-granite/moonprot-11/report.json) used the
revised coverage logic and the LTA4H lesson. Round two added eight observations,
including seven conditional observations. The report recovered the ribosomal
association but missed the MoonProt transcriptional role and added unsupported
specifics. The model and prior lesson also changed, so the biological difference
cannot be attributed to the code change. See the [audit](runs/verified-granite/audit.json).
