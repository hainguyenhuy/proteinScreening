> Historical standalone workflow. See [README.md](README.md) for the active Constructor RSI pipeline.

# Protein screening

The six [system prompts](screening/agent_prompts/) contain the text blocks from
`prompt_sample.md` in order. [prompts.py](screening/prompts.py) loads them without
appending text. [pipeline.py](screening/pipeline.py) supplies the data for each call.
The [Explorer harness](harness/explorer/) is a separate, editable input.
The earlier [run guide](RUNNING_LEGACY.md) and `legacy_*.py` describe the archived
`experience-1` protocol. The CLI uses the standalone prompts.

## Tools the Explorer can use

The Explorer is offered 32 of the 45 catalog tools. [`EXCLUDED`](screening/harness/toolbox.py)
lists the thirteen it never sees and cannot call, including from a learned script. They remain
in the catalog because other tools, the setup scripts and the standalone tests use them.
[`tools/tool_document.md`](tools/tool_document.md) describes the 32 that remain.

| Dropped tool | Reason |
| --- | --- |
| `swissprot_get`, `uniprot_get` | Return the UniProt FUNCTION text, which restates the answer. |
| `reactome_events`, `reactome_participants` | Pathway and reaction names state what the protein does. Participants need an event ID that only `reactome_events` supplies. |
| `pdb_entry` | The structure title names the protein or enzyme. `pdb_structures` and `structure_summary` give the method, resolution and ligands without it. |
| `uniprot_search` | The application resolves the protein before the Explorer starts. |
| `aaindex_search`, `aaindex_get` | Scale definitions are reference data, not evidence about the target. |
| `faiss_create`, `faiss_search` | Nothing in the catalog produces the embeddings they need. |
| `string_resolve` | `string_partners` resolves accessions and symbols itself. |
| `atlas_studies`, `atlas_design` | Study catalog and design are navigation, not evidence. |

`aaindex_profile`, `atlas_baseline` and `atlas_differential` stay offered. Each needs an ID
that one of the dropped tools would have found, so the Explorer can only use them if it
already has that ID.

### Check a tool for leakage

```bash
python -m tools.leakage_audit --targets 150 --cache runs/leakage_audit.json
```

The audit runs each offered tool on the benchmark proteins, through the Explorer's own argument
path. It counts how often the output shares a word with the protein's reference function,
beyond how often it shares one with another protein's reference. A tool that states a function
shows a large excess. A measurement or a computed value shows none. Read the matching fields
before acting, because a compartment name can contain a function word. Run it again after adding
or changing a tool.

### Install the data for the newer tools

```bash
python -m tools.molecular_tools.setup_pockets                # P2Rank and its Java runtime
python -m tools.interactional_tools.setup_data --only bioplex # BioPlex 3.0 network tables
python -m tools.conditional_tools.setup_data --only hpa       # Human Protein Atlas table
```

`partner_modules`, `interpro_domains`, `disorder_regions` and `pdb_structures` call public APIs
and need no setup. `hts_interactions` and `hpa_localization` cover human proteins only, and
`pocket_prediction` reads a structure file that `alphafold_download` or `pdb_download` saved.

## Reproduce the evaluation

Use the project root, Python 3.10 or newer and the [local datasets](data/README.md).
The current experiment uses a local OpenAI-compatible Granite 4.2 8B endpoint with JSON
schema support, one slot and 131072 context tokens. Set the variables for the actual
server. The short-context default server is too small for the complete traces.

```bash
source .venv/bin/activate
python -m pip install -r requirements-eval.txt
export GRANITE_URL=http://127.0.0.1:18202/v1
export GRANITE_MODEL=granite4.2-8b
export GRANITE_CONTEXT=131072
python -m screening.cohort data/example --limit 150
python -m screening.experiment data/example --out runs/example --rounds 2
python -m screening.score runs/example
python -m screening audit runs/example
```

The cohort command uses the existing MoonProt studies index. Build it once with
`python -m screening studies` if needed. Both commands use the read-only database
URI from `MONGODB_URI` or a hidden prompt. Keep credentials out of the repository.
The cohort contains the first eligible records by MoonProt ID with unique accessions
and sequences, resolved species-matched mappings, function descriptions and indexed
study material. Targets and feedback are separate files. The experiment reads a
protein's feedback only after freezing its final prediction.

Rerun the same experiment command to resume a stopped run. It checks the manifest,
prompts, starting harness and completed tasks, restores the last completed Experience
and archives any unfinished task before restarting it. Matching model and tool responses
are revalidated and replayed up to the first mismatched request. The new trace links
replayed responses to the archived attempt. Use separate directories for
independent experiments. Keep data and runs private. Some tools access public online
resources. Their availability and returned records can change.

For live scores, run `python -m screening.score runs/example --watch` in a second
terminal after the manifest appears. The watcher stops when all rows are scored.
The scorer uses a local copy of
[BioBERT-large-cased v1.1](https://huggingface.co/dmis-lab/biobert-large-cased-v1.1/tree/c6775648fdc33f369c4342679bcf0f2691e08b3c)
in `data/models/biobert-large-cased-v1.1/`. It needs `config.json`, `vocab.txt` and
`pytorch_model.bin`. Use `--model PATH` for another directory containing those files.

## Follow a protein

The manifest maps Task 1 through Task 150 to MoonProt IDs. Within each task, the
application records every model request, reply, tool result and observable action
in `events.jsonl`. The files below summarize the same records.

| File | Purpose |
| --- | --- |
| `target.json` | Supplied sequence and mapped metadata |
| `experience.json` | Prior lessons available to the three reviewers |
| `H1/`, `H2/`, `H3/` | Complete Explorer files for each pass, including unchanged files |
| `H1.json`, `H2.json`, `H3.json` | Compiled snapshots for inspection |
| `round-N/harness.json` | Exact instruction keys and logical version used on pass N |
| `round-N/graph.json` | Complete Explorer output with stable IDs, sources, contexts and limitations |
| `round-N/prediction.json` | Ranked activities, evidence, pair assessments and conclusion |
| `round-N/trajectories.json` | Explorer and Executor events that correspond to that graph and prediction |
| `round-N/{agent,bio,chair}.json` | Independent proposals and Chair decision for a revision |
| `round-N/context/pool/`, `round-N/adopted.diff` | Private candidate harnesses, candidate diffs and adopted changes |
| `investigation.json` | Complete history of all passes and revisions |
| `report.json` | Unchanged final Executor output forwarded by the Chair |
| `feedback.json` | Held-out MoonProt functions and indexed study records |
| `experience_after.json` | One Reflector's updated file for subsequent tasks |
| `complete.json` | Successful end of this task |

For two revisions, rounds 1 and 2 have reviews. Round 3 uses the last adopted
instructions. The directory number always advances. The logical version advances
only when the Chair actually changes the harness. A new protein starts with a fresh
copy of the template. Earlier experience reaches the Explorer only through changes
approved by the Chair. The Executor receives just the graph.

The model server uses [JSON contracts](screening/contracts.py). Tool calls bind the
target automatically. The Explorer references observed records by ID and assigns
relations. The application expands the bindings into graph fields using the original
observations, including the exact sequence. Repeated large objects in multi-pass
inputs use JSON pointers. The two reviewers have independent calls with the same
inputs. Each can submit one proposed edit per revision. The Chair can adopt up to
two edits together. The file adapter checks the version, exact prior values, unique
keys and supported script and plugin formats before publishing a new checkpoint.
The Reflector sends up to two changed entries. The application preserves untouched
lessons and prior references, then writes the complete versioned Experience file.
Proposed lessons with case identifiers or copied study text stay in the private trace.
When all entries are withheld, the previous version is retained.
These transport bounds and finite text fields can limit a model's answer.

## Read the scores

The [scorer](screening/score.py) follows the
[Prot2Text evaluation code](https://github.com/hadi-abdine/Prot2Text/blob/1bc9fcf7236cd7297974ed8d201545fa0491c93c/evaluate_prot2text.py#L105-L111)
using BioBERT-large-cased v1.1 layer 24, unscaled BERTScore and no IDF weighting.

* `all_pairs.csv` lists every predicted activity against every MoonProt reference description for the initial and final passes.
* `per_function.csv` shows the best match by F1, the matched prediction ID and text, and the precision, recall and F1 of that pair for each reference. A missing prediction scores zero. Every source function is kept.
* `per_protein.csv` gives equal weight to every reference function in the protein. A predicted activity can match multiple references. The separate one-to-one score maximizes total F1 while allowing each predicted activity at most once. Each unmatched reference scores zero. The joined score compares the two full lists as text.
* `metrics.json` and `REPORT.md` average the per-protein scores with equal protein weights. The report is marked partial until all rows are available.

These matching rules adapt the paper's text metric for the multi-function MoonProt task.
The tools may retrieve known annotations containing the same information as the
references. Treat this as a retrieval-assisted text evaluation. Correctness of
conditions and independent function discovery require separate scientific checks.

## Other commands

```bash
python -m screening backtest --ids 5 11 --model granite --rounds 2 \
    --out runs/small --library runs/small/experience.json
python -m screening predict example.fasta --model granite --rounds 2 \
    --out runs/one --library runs/small/experience.json
python -m pytest tests -q
```

The unlabeled prediction ends with the frozen report. Use `--harness PATH` to
start from a particular Explorer file tree, and `--steps` for extra batches of tool
calls. Keep historical JSONL experience files separate from this versioned JSON format.
