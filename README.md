# Protein screening with Constructor RSI

The active pipeline follows the **new structure** page of [the design](rsi-protein-new-structure.svg). It uses one global graph for each query and a separate, inspectable local graph for each Constructor trial. Older multi-evidence runs remain readable through the archived standalone modules.

## Prepare the data

Use Python 3.10 or newer and install `requirements.txt`. Set `MONGODB_URI` in the project `.env` or the shell. For a URI with a username and no password, put the raw password in `MONGODB_PASSWORD` or leave it blank for a hidden prompt. A full URI with an embedded password also works. A shell-supplied URI uses only shell credentials. Keep `.env` private and use `.env.example` as the template. Reads come from `protein_function_discovery.moonprot` and `proteins`. Writes are limited to `knowledge_graph` and `protein_documents`. The following commands do not contact an LLM.

```bash
python -m screening.proteinkg
python -m screening.source_data
python -m screening.moon_sequences
python -m screening.match_sequences
python -m screening.prepare --download
python -m screening.context_data
python -m screening.verify_dataset --sources
```

The verified ProteinKG25 ZIP and SQLite index are cached under `data/kg25`. The [project download](https://zjunlp.github.io/project/ProteinKG25/) can also be placed at `data/kg25/ProteinKG25.zip` before indexing. STRING, UniProt and sequence-only extracts from public MoonProt pages are cached under `data/string`. The accession and evidence links in [reference_ids.json](screening/reference_ids.json) provide explicitly marked substitutes for a subset of records without usable sequences. See [dataset coverage](DATASET.md) before selecting targets. Original MoonProt pages are served over HTTP. The parser checks the record ID and discards the HTML, FASTA header and annotations. Local resolved sequences take precedence. Source and accession matches can differ from STRING representative sequences. Use `match`, `sequence_source`, `source_mapping` and `string_sequence_exact` to stratify coverage.

Completed downloads and published taxon groups are reusable. Retry missing files with `python -m screening.prepare --download`. Use `--refresh` after replacing existing inputs. Run context enrichment after graph preparation. `data/coverage.json` reports pending, unresolved, isolated and mapped records. Unresolved records lack a usable query sequence. Isolated graphs have the query document and available non-MF annotations but no unambiguous STRING protein. These statuses are coverage limitations, never negative biological findings.

## Storage and leakage checks

Read a graph through `screening.knowledge.lookup(db, mid=...)`. Each `kind=graph` record has a unique MoonProt ID. A mapped graph contains the complete induced neighborhood through two STRING hops, with no additional confidence cutoff. Membership lists and shared adjacency records avoid duplicating millions of edges and exceeding BSON size limits. STRING neighbors are packed as repeated little-endian uint32 catalog index and uint16 combined score. The catalog is keyed by network ID. STRING associations are symmetric. Their scores use the [0–1000 download scale](https://string-db.org/cgi/download).

ProteinKG25 supplies positive protein–GO associations deduplicated across relation variants. Only the focal protein's molecular-function edges are removed. A shared term can still have neighbor edges. The reader filters reverse traversal too. Global GO labels live in the graph. GO documents carry just ID and aspect. Protein documents use an allowlist of sequence, length, taxonomy, component IDs, PDB and AlphaFold identifiers, and available measurements. RCSB geometry describes observed C-alpha coordinates of a chain with a matching sequence segment. Human Protein Atlas measurements cover human proteins where matched. Missing measurements remain absent. Never expose raw shared adjacency or unrestricted database queries to an agent.

## Run a KG25 experiment on K MoonProt proteins

From the project root, set `MONGODB_URI`, start Ollama and set `OLLAMA_MODEL` in `.env`.
The command uses the prepared MongoDB graphs and `data/kg25/index.sqlite`. Build the local
index with `python -m screening.proteinkg` if needed.

```bash
python -m screening.experiment --proteins 100 --out runs/kg25-100 --rounds 2 --steps 3
```

Replace 100 with the desired count. The first invocation selects the first K eligible records
in MoonProt ID order and saves them in `runs/kg25-100/cohort/`. It requires distinct accessions
and sequences, resolved MoonProt mappings with function descriptions, a prepared graph with
a STRING neighbor and protein–GO edges, and at least one positive ProteinKG25 molecular
function for the same accession and exact sequence. It stops before any model calls if fewer
than K qualify. It uses indexed studies when present and falls back to the record's citations
otherwise. Run `python -m screening studies` before selecting a cohort to include enriched
publication metadata.

Rerun the identical command to resume. The manifest, prompts, harness template, model and
settings must stay fixed. Each completed task updates the cumulative experience and these files.

| Output in the run directory | Contents |
|---|---|
| `function_comparison.html` | Table of predictions, every MoonProt function description and all positive KG25 molecular functions. Matched terms appear in green. |
| `function_comparison.csv` | One row per completed protein with the same lists, matched GO IDs and metrics. |
| `kg25_metrics.json` | Overall metrics and per-protein details, including each prediction's mapped GO ID or null. |

**Strict KG25 Accuracy** is the mean of each scored protein's Jaccard similarity, the number of
matched functions divided by the size of the union of predicted and reference functions.
**Relaxed KG25 Accuracy** (recall) divides the number of matched functions by the
number of actual KG25 functions for each protein, then averages across scored proteins.
Extra predictions do not lower this score. Both `relaxed_kg25_accuracy` and `recall`
contain this value in the JSON and CSV reports.

Only the frozen final report is scored. The reference set contains positive molecular
function annotations across the ProteinKG25 release splits. MoonProt descriptions are for
comparison and do not enter this score. The scorer never sends target annotations to agents.

A prediction must be an exact MF GO ID, an unambiguous label in the full MF vocabulary, or
a matching `label (GO:1234567)` pair. Matching ignores case, underscores, extra whitespace
and trailing periods. Paraphrases can miss. Each distinct unmapped activity counts as an
unmatched prediction. Duplicate predictions count once. A protein with no predictions
scores zero. Missing references or sequence mismatches in older runs are reported as
unscored and excluded from averages. Precision and recall are also averaged per protein.

To rebuild the reports from a complete or interrupted experiment without MongoDB or a model,
run the following command with the experiment directory containing `manifest.json`.

```bash
python -m screening.kg25_score runs/kg25-100
```

## Run and inspect

Set the installed model tag in the project root `.env`. For example:

```dotenv
OLLAMA_MODEL=mistral-small:latest
```

Run `ollama list` to see installed tags. Start `ollama serve` if the local service is stopped. All roles use the configured tag on the next invocation. Leave off `--model` for automatic selection. Shell values override the file. Optional `OLLAMA_HOST` defaults to `http://127.0.0.1:11434` and `OLLAMA_CONTEXT` defaults to 131072. Use a local chat model supporting structured outputs and enough context for all trials. The input length check is approximate on Ollama. Choose a fresh output directory when changing tags or context. Clearing `OLLAMA_MODEL` restores the Granite default.

Configure the existing OpenAI-compatible endpoint with `GRANITE_URL`, `GRANITE_MODEL` and `GRANITE_CONTEXT`. Use a long-context model server. The default 4096-token Granite window is too small for full trajectories. For example, set `GRANITE_CONTEXT=131072` if the server is configured for that window. Check the server configuration for every backend. The examples below are for a later experiment.

```bash
python -m screening predict target.fasta --out runs/prediction
python -m screening studies
python -m screening backtest --ids 5 --out runs/labeled
python -m screening audit runs/labeled
```

FASTA headers are discarded. Uncatalogued sequences require a unique exact hit in the cached STRING files. JSON targets can specify a taxon and accession. The labeled CLI requires resolved references and indexed studies. The manifest workflow uses `screening.cohort` and `screening.experiment` with the same graph reader.

Each round starts with one Constructor run. Bio and Graph independently review it and may each propose zero to three edits. Only a nonempty proposal triggers a Constructor rerun. The Chair combines both reviews and all available trials into one decision in `round-i/chair.json`. The saved decision has two fields.

- `prediction` gives the current protein's functions, pairs and conclusion. Python accepts new hypotheses even when earlier trials proposed no functions. Citations are optional and unverified. The saved function lists `evidence` and `against` default to empty arrays. Use `round-i/evidence_map.json` to look up known trial IDs in the pooled graph.
- `next_harness` contains all seven instructions for the following round. The Chair can combine improvements within any component. The last proposed harness carries forward to the next labeled observation.

The observation's `chair.json` is the last round's decision. Its `prediction` becomes `report.json` for scoring and reflection. The corresponding `local_graph.json` contains the pooled observations and accepted functions. Each trial's complete graph stays in its round directory.

`--rounds k` sets the maximum number of review rounds per protein. If both reviewers return `"edits": []`, the Chair finalizes the prediction immediately. The system preserves the current harness and version, skips any remaining rounds, completes scoring and reflection for labeled data, and moves to the next protein. With `--rounds 0`, only the baseline Constructor runs.

`complete.json` records the configured `round_limit`, actual `passes`, rounds with proposed changes in `revisions`, actual `constructor_runs` and `stop_reason` (`no_edits`, `round_limit` or `baseline_only`).

Only after freezing the report does the Reflector see feedback. The library retains lesson evidence across observations, counts one vote per distinct sequence and supports challenges and retirement. Reviewers receive recent and well-supported active guidance. The Constructor receives only its harness and graph evidence. Labeled runs carry the adopted harness and library forward. Unlabeled predictions leave both unchanged.

Run offline tests with `python -m pytest tests`. The dataset verifier checks stored graph memberships, edge counts, reverse GO indexes, document fields and target masks. With `--sources` it also compares stored associations, confidence scores and neighbor annotations against the downloaded files. Run all checks locally with the cache and a read-only MongoDB connection.
