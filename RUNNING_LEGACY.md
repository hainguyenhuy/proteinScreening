# Running proteinScreening

Start in the project root. The implementation follows [README_PROCESS.md](README_PROCESS.md)
and the [architecture diagram](rsi-protein-original.svg). The project uses the installed
[tool catalog](tools/tool_document.md) and the local model servers on cluster48.

## Quick start

The existing environment is ready. For a fresh checkout use Python 3.10 or later,
install `requirements.txt`, and prepare the [local datasets](data/README.md).

```bash
source .venv/bin/activate
python -m screening --help
python -m screening studies
python -m screening backtest --ids 5 11 -k 2 --model mixed \
    --out runs/example --library runs/example/library.jsonl
python -m screening audit runs/example
```

Both database commands read `MONGODB_URI` or prompt for it with hidden input.
Use the read-only URI for cluster41. Keep it out of source files and shell history.
A new output directory preserves earlier traces. To continue learning across batches,
reuse the library path with a new output directory. Use a fresh library for an independent run.
The default library is `runs/library.jsonl`. Keep a library to one writer at a time.
Both `predict` and `backtest` accept `--harness PATH` to start from another Explorer
directory. The default is [harness/explorer/](harness/explorer/).

## Predict from a sequence

```bash
python -m screening predict one-protein.fasta --rounds 2 --steps 2 \
    --library runs/example/library.jsonl --out runs/prediction
```

Supply a single FASTA sequence or a JSON object with a required uppercase `sequence`
and optional `accession`, `gene`, `species` and integer `taxon`. FASTA headers are discarded.
The first sequence-only lookup builds a local digest index from Swiss-Prot. A unique
full sequence match can provide identifiers. Ambiguous matches remain unresolved.
Without identifiers some tools have insufficient input. Check the action log for gaps.
During an unlabeled prediction the reviewers can still read prior lessons. The task ends
with the Chair report.

## Models

Each endpoint accepts OpenAI-compatible chat completions with JSON schemas. In mixed
mode the two reviewers work independently. Qwen runs the Chair because the combined
record of both reviews benefits from its larger context. To use one model for every
role specify `--model granite` or `--model qwen`.

| Model and mixed-mode roles | URL variable and default | Alias variable and default | Context |
| --- | --- | --- | --- |
| Granite 4.2 8B, Explorer, Agent Domain Reviewer | `GRANITE_URL=http://127.0.0.1:18080/v1` | `GRANITE_MODEL=local-llm` | `GRANITE_CONTEXT=4096` |
| Qwen3 32B, Executor, Bio Domain Reviewer, Chair, Reflector | `QWEN_URL=http://127.0.0.1:18081/v1` | `QWEN_MODEL=qwen3-32b` | `QWEN_CONTEXT=8192` |

The adapter checks the model context with the local tokenizer. When a review is too
large, the reviewer reads successive pages of actions and returns one verdict per ID.
The same reviewer uses those verdicts for its final proposal. Large evidence, history,
literature or experience inputs may be read in pages and represented by notes in a
later call. The trace includes page inputs and outputs. A request that still exceeds
the context budget stops the investigation. Keep run directories private because they
contain sequences, tool results, model messages and held-out feedback. Some catalog
tools query live databases. Configure only trusted model endpoints.

## Trace one investigation

The entry point is [investigate](screening/pipeline.py). The repository's process
document is [README_PROCESS.md](README_PROCESS.md). Each task gets its own directory.
For round `t`, read the following files in order.

1. **Start with `input.json`, `experience.json` and `H1/`.** The input holds
   the sequence and available identifiers. The runtime binds the actual sequence
   to sequence-based tools. The experience file contains transferable fields from
   all earlier entries in the specified library except the same sequence or accession.
   Only the three reviewers receive experience. `H1/` is a copy of the selected
   template. A prior lesson can first affect the Explorer through a change the Chair
   adopts for `H2/`. On library write the runtime filters
   task identifiers and four-word overlaps with the reference descriptions.
   It also screens identifiers when reading prior files. These heuristics can
   miss paraphrases or suppress a useful rule. Inspect the transferred fields
   before treating a result as evidence of cross-task learning.
2. **Read `explorer-graph-t.json`.** In each round the Explorer first selects
   one catalog tool per layer and can add more calls. It sees the skill index and
   can load instructions by name for later steps and graph construction.
   `--steps` is the maximum number
   of planning batches in that round. Each further batch sees the results so far.
   A failed or empty query leaves a visible gap. The runtime never chooses replacement
   tools. The Explorer then selects observations in each populated layer, proposes
   relationships between layers and names gaps. The saved graph includes earlier
   observations, new observations, typed entities, provenance and the
   Explorer's connections. The runtime rejects invalid joins and retains their record.
3. **Inspect the Executor's inputs in `round-t.json` under `actions`.**
   [Three description tools](screening/graph.py) render the Explorer's selected
   molecular, interactional and conditional subgraphs as text. They show up to three
   focal observations per layer with IDs and relationships. The full graph stays
   on disk. The Executor receives these descriptions, identity, direct condition IDs
   and gaps. Unsupported claims and incompatible candidate contexts are filtered
   with a recorded reason. An observation can still be weak evidence.
4. **Match action IDs to `reviews.agent.checks`, `reviews.bio.checks` and
   `chair.checks`.** Every observable Explorer and Executor action has an ID.
   The record includes proposed calls, script invocations, argument changes,
   executed arguments, errors, cache hits, observed IDs, graph construction, description
   calls, invalid replies, predictions, validation changes and delivery. The trace
   retains raw provider results and model requests and replies. The review record
   uses evidence IDs and compact biological descriptions. Private model reasoning
   is unavailable. Both editors see the same trajectory independently. The Chair
   sees both verdicts for every action and both findings. Incomplete coverage stops
   adoption. All three reviewers receive the files in `round-t/context/harness/`
   and the contents of `round-t/context/library/experience.json`. Each valid
   proposal has its own harness copy and diff under `round-t/context/pool/`.
   The Chair selects proposals separately for all seven components and can supply
   revisions. Compare `round-t/adopted.diff` with the next checkpoint `H{t+1}/`.
5. **Compare `graph-t.json` with `explorer-graph-t.json`.** Both contain the same
   cumulative graph. Only the Explorer adds evidence or links. The next round
   starts with that graph and the Harness adopted by the Chair. The Chair issues
   its report only at round `k`. The runtime filters unsupported claims and freezes
   the result in `report.json`. An unlabeled prediction ends here.
6. **Inspect `feedback.json`, `reflection.json` and the library.** After the report
   is frozen, a backtest loads the MoonProt functions and scientific publications.
   The single Reflector reads the graph with every round's build, the complete
   Explorer and Executor action log, the Executor outputs, both reviewers' checks,
   the Chair decisions, proposals, adopted changes and final Harness. Large inputs
   can span multiple requests to the same Reflector. It produces one assessment
   and writes one library entry for future proteins.

## Where the agents and harness live

[The prompt module](screening/prompts.py) follows the division of work in
[Harness² Appendix H](https://arxiv.org/pdf/2610.14224v1#page=30). The project
uses the sequential rounds in the process document. The two editors inspect
the same run. Effects of proposals can only be observed in subsequent rounds.

| Role | Prompt | Decision |
| --- | --- | --- |
| Explorer | [systemprompt.md](harness/explorer/systemprompt.md), `PLAN`, `FIRST`, `NEXT`, `BUILD` | Which calls to make, which observations and links to emphasize |
| Executor | `EXECUTOR`, `PREDICTION` | Which activities and contexts the graph supports |
| Agent Domain Reviewer | `AGENT`, `EDITOR` | How the procedure and tool use could improve |
| Bio Domain Reviewer | `BIO`, `EDITOR` | Which biological inferences and context joins are justified |
| Chair Reviewer | `CHAIR`, `chair()` | How to compose the next checkpoint and what to report |
| Reflector | `REFLECTOR` | What the final report and complete investigation teach about future tasks |

The [Explorer harness guide](harness/README.md) maps the seven editable components
to files and shows the review workspace. Each round [reads the files](screening/harness/tree.py)
from its checkpoint directory. The other agents have fixed missions. The Chair
can add, replace or remove entries. Invalid proposals and edits are logged.
A new checkpoint does not guarantee that an edit helped.

For a target query the Explorer omits `related`. If a positive IntAct record
establishes a distinct UniProt partner, an Explorer call can supply the observation
ID for `related`. The runtime binds that ID to the partner and its source. A related
observation cannot count as a directly observed target condition.

An example learned tool is `follow=reactome_events+reactome_participants(event_id="$prev.stable_id")`.
It obtains the first returned observation's event ID for the next step. A missing
field stops the script and records the failure. A plugin such as
`goa_components:limit=2` changes the page size for that tool automatically.
Scripts run in a bounded interpreter. They cannot execute shell commands or install
packages. For a Python provider see [custom tools](tools/custom_tools/README.md).

## Data and interpretation

The publication command reads all MoonProt citations and enriches PubMed IDs with
[Europe PMC](https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=EXT_ID:10893423%20AND%20SRC:MED&format=json).
It retains original citations, [title and DOI matches](screening/citations.json),
and separately labeled supplementary leads for incomplete references. When available,
Swiss-Prot supplies fallback citations. The index is under `data/moonprot_studies/`.
Rerunning the command retries uncached PMIDs. `studies --offline` still reads MongoDB
but skips Europe PMC. The Reflector reads the indexed study titles
and available abstracts, using pages for long inputs. Check full papers before treating a match as verified.

The backtest requires a resolved MoonProt link, matching taxon and sequence length in
`proteins`. It tests recovery of annotated functions. Swiss-Prot and UniProt may already
describe the answers or cite the same papers as MoonProt. The Reflector is an automated
reviewer. Its judgments do not measure discovery of previously unknown functions.

| File | What to inspect |
| --- | --- |
| `report.json` | Frozen hypotheses, evidence IDs, possible conditions and limitations |
| `explorer-graph-N.json` | Explorer output before the Executor sees it |
| `graph-N.json`, `round-N.json` | Observations, links, actions, independent reviews, Chair decision and accepted claims |
| `H1/` through `H{k+1}/` | Starting harness and each adopted checkpoint. The adjacent JSON files are compiled summaries for inspection. |
| `round-t/context/` | Harness, experience file, task, actions, Executor output and valid proposals |
| `round-t/adopted.diff` | Exact file changes accepted by the Chair |
| `events.jsonl` | Full observable trajectory and feedback timing |
| `experience.json`, `library.jsonl` | Prior transferable lessons and the persistent library |
| `feedback.json`, `reflection.json` | Ground truth, publications and post-task assessment |
| `review.md` | Actions aligned with three reviewer verdicts, checkpoint changes and graph connections |
| `audit.json` | Agent order, evidence provenance, checkpoint use, coverage and feedback timing |

Run `python -m screening audit PATH` with a completed task or batch directory.
The offline audit writes `audit.json` in the specified directory and a readable
`review.md` in each task directory. Follow the proposal links to compare individual
file changes with the final adopted diff.
It checks process consistency. It can catch a localization score that credits an absent
prediction. Scientific interpretation still requires independent review.
Run `python -m pytest -q` for the local suite. The separate live-service integration
test requires `MOLECULAR_LIVE=1` and DSSP.
