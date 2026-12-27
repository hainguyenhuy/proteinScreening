# Interactional tools

Use `InteractionalTools` from the package `tools.interactional_tools`. The package uses the same registry, JSON schema generation and error format as `MolecularTools`. Each registered function has a description, input schema, result schema and an example. The backtest and bulk downloads are separate commands outside the agent registry.

## Quick start

From the project root in the activated environment, list functions, inspect one definition or run it with JSON arguments.

```bash
python -m tools.interactional_tools
python -m tools.interactional_tools --describe string_partners
python -m tools.interactional_tools trrust_regulation '{"symbol":"FUS","direction":"outgoing"}'
python -m tools.interactional_tools gencode_lookup '{"query":"FUS","feature":"gene"}'
```

Use the same session for related calls. Every response contains `tool` and `ok`. On success, `result` follows the published output schema. A failure includes `error.code` and `error.message`. An empty successful lookup means the query found no indexed evidence. It cannot establish that two molecules never interact.

```python
from tools.interactional_tools import InteractionalTools

with InteractionalTools() as kit:
    catalog = {item["name"]: item for item in kit.list_tools()}
    reply = kit.call("string_resolve", {"identifier": "P35637", "taxon": 9606})
    if not reply["ok"]:
        raise RuntimeError(reply["error"])
    for candidate in reply["result"]:
        if candidate["symbol"] == "FUS" and candidate["taxon"] == 9606:
            print(
                kit.call(
                    "string_partners",
                    {"identifier": candidate["string_id"], "taxon": 9606, "min_score": 0.7},
                )
            )
            break
```

## Choosing a tool

| Method | Inputs | Output and interpretation |
| --- | --- | --- |
| `string_resolve` | UniProt accession or symbol, NCBI taxon | Candidate STRING IDs with symbols, species and descriptions. Check the match before querying partners. |
| `string_partners` | Identifier, taxon, network, minimum score and limit | Partner IDs, symbols, a score and its evidence channels (neighborhood, gene fusion, co-occurrence, co-expression, experiments). Scores range from 0 to 1. STRING's text-mining and curated-database channels are left out and the score is recomputed from the five that remain. Functional associations can be indirect. An accession or symbol is resolved to a STRING ID first, so a separate `string_resolve` call is optional. STRING lists species, not strains. An accession whose strain taxon STRING rejects, such as 559292, is looked up without a species and the partners use the species STRING returns. A gene symbol is not retried that way. An empty list means STRING has no record. |
| `partner_modules` | Identifier, taxon, minimum score, number of partners and limit | The target's STRING partners grouped into modules by how strongly the partners link to each other, leaving the target out. Each module lists its size, members, best score to the target and internal density. Module 0 holds partners that link to no other partner. Uses the same five channels as `string_partners`. |
| `intact_interactions` | UniProt accession, offset and limit | Experimental interaction records with molecular types, methods, publication IDs, confidence, expansion and negative flags. The queried protein can appear on either side. Retain negative flags and do not count expanded complexes as direct contacts. |
| `encode_experiments` | Exact target symbol, ChIP-seq or eCLIP, species and optional biosample | Released ENCODE experiments. ChIP-seq measures chromatin occupancy, eCLIP reports RNA crosslink enrichment. Keep the assay and biosample with each observation. |
| `encode_peak_files` | Experiment accession, optional assembly | Narrow, broad and gapped BED peak files with accession, replicate numbers, output type, assembly and download URL. Select a file suited to the analysis. Multiple files may describe the same experiment. |
| `encode_peaks` | File accession, optional chromosome, offset, limit and refresh | Checksum-verified peak intervals converted to 1-based inclusive coordinates. The original BED score need not be comparable across assays. ENCODE metadata is live even for cached files. |
| `reactome_events` | UniProt accession and either `pathways` or `reactions` | Stable event IDs, names, species and flags for inferred and disease-related events. |
| `reactome_participants` | Stable event ID such as `R-HSA-72103` | Molecular entities, sets, complexes and their component reference IDs. Membership in a set does not prove physical interaction between its members. |
| `trrust_regulation` | Symbol, species, incoming/outgoing/both and optional mode | TF, target gene, mode and publication IDs. Outgoing means the query is the TF. Multiple rows can reflect different reported effects for one pair. Unknown leaves the direction of effect unresolved. |
| `rnainter_interactions` | Protein symbol, scientific species name, optional RNA species, RNA category, evidence and score filters | RNA–protein pairs and separate strong, weak and computational evidence fields. `experimental` combines strong and weak. `predicted` may include experimentally supported rows. `predicted_only` excludes both experimental fields. |
| `hts_interactions` | Human UniProt accession, optional cell line, minimum probability, offset and limit | Partners that co-purified with the protein in BioPlex 3.0 affinity purification–mass spectrometry screens, with cell line (HEK293T or HCT116) and interaction probability. Measured in the screen, not taken from papers. Install with `--only bioplex`. |
| `gencode_lookup` | Human or mouse gene symbol, transcript name or Ensembl identifier and feature filter | Versioned GENCODE gene and transcript annotations. Versioned queries require the supplied version. With `feature="both"` a gene query returns its gene and transcript records. |
| `gencode_overlap` | Assembly, chromosome, start, end, optional feature and strand | Overlapping gene or transcript spans on reference chromosomes, including introns. Overlap alone cannot establish the regulated gene. |

The first eight methods use remote services. The final four run entirely offline after data setup. For paginated tools use a zero-based `offset` and a positive `limit`. ENCODE search returns up to the first 1,000 filtered records. Narrow the search for larger sets. IntAct returns one page of evidence rows. A page length is not a total partner count.

## Connect peaks to annotations

For example, query the first interval in a human FUS K562 eCLIP peak file. Use the returned assembly. `encode_peaks` already converts the BED start by adding one and keeps the end unchanged. Avoid converting twice or joining different genome assemblies.

```python
from tools.interactional_tools import InteractionalTools

with InteractionalTools() as kit:
    peaks = kit.call("encode_peaks", {"file_id": "ENCFF861KMV", "limit": 1})
    if not peaks["ok"]:
        raise RuntimeError(peaks["error"])
    page = peaks["result"]
    for peak in page["peaks"]:
        print(
            kit.call(
                "gencode_overlap",
                {
                    "assembly": page["file"]["assembly"],
                    "chrom": peak["chrom"],
                    "start": peak["start"],
                    "end": peak["end"],
                    "feature": "gene",
                },
            )
        )
```

## Installation and checks

The existing project environment is configured. A new environment needs Python 3.10+ and the package requirements. Setup downloads the data and builds indexes under `data/`. Allow additional temporary storage for the 4.3 GB RNAInter text file and DuckDB sorting. The setup command reuses unchanged local files. Use `--only bioplex`, `--only gencode`, `--only rnainter` or `--only trrust` to select sources, and `--refresh` to download them again. See [data sources](../../data/README.md) and the [interaction manifest](../../data/interaction_manifest.json).

```bash
python -m pip install -r tools/interactional_tools/requirements.txt pytest
python -m tools.interactional_tools.setup_data
python -m pytest -q tools/interactional_tools/tests
python -m tools.interactional_tools.backtest
```

The final command is a live integration check for human FUS. It reads one record from `protein_function_discovery.proteins` through an authenticated `MONGODB_URI` environment variable or a hidden interactive prompt. It requests only identifiers, taxonomy, sequence length and release. It checks all registered tools, K562 ChIP-seq and eCLIP files, and Reactome participant membership. The test uses specific accessions to make changes in upstream data visible. It writes `data/test_reports/P35637_interactions.json` after all checks pass. It never writes to MongoDB. The test demonstrates retrieval and cross-source consistency for this protein. It does not assess functional prediction accuracy.
