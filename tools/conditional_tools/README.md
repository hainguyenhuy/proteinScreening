# Conditional tools

Use `ConditionalTools` to ask where, when and under which conditions a protein or a related gene product has been observed. Evidence applies to the reported condition or measurement. A location, expression call or association alone cannot establish a new biological function.

## Call from an agent

Run from the `proteinScreening` root. The same registry contract is used by the [molecular](../molecular_tools/README.md) and [interactional](../interactional_tools/README.md) tools.

```python
from tools.conditional_tools import ConditionalTools

with ConditionalTools() as kit:
    catalog = kit.list_tools()  # names, descriptions, JSON Schemas and example inputs
    response = kit.call("goa_components", {"accession": "P35637", "evidence": "direct"})
    if not response["ok"]:
        raise RuntimeError(response["error"])
    result = response["result"]
    for row in result["rows"]:
        print(row["label"], row["code"], row["references"])
```

Give the agent the catalog. Have it select a name and a JSON argument object. Run only the chosen tool through `kit.call`. A failed call returns `ok=false` with an error code and message. An empty successful page means no match within those filters and data. It cannot establish biological absence. For paginated results, `total` counts all matching rows before pagination. Advance `offset` by the number returned and stop at `total`. The maximum `limit` is 1,000.

### Record the relationship before inspecting a partner

Use primary UniProt accessions. The target remains fixed. Supplying `related` switches the observed entry and its linked gene IDs. The caller supplies and checks the relationship citation, for example using `InteractionalTools.intact_interactions` through its registry. The conditional tools validate the identifiers and require a relationship and reference. They do not verify arbitrary relationship claims.

```python
from tools.conditional_tools import ConditionalTools

partner = {
    "accession": "Q99873",
    "relationship": "physical association",
    "reference": "intact:EBI-731989|pubmed:16169070",
}
with ConditionalTools() as kit:
    reply = kit.call(
        "goa_components", {"accession": "P35637", "related": partner, "evidence": "indirect"}
    )
    if not reply["ok"]:
        raise RuntimeError(reply["error"])
    print(reply["result"]["subject"])  # target FUS, observed PRMT1
    print(reply["result"]["rows"][0])
```

Keep `subject` with every exported observation. It contains the target, observed accession, organism, taxon, stable gene IDs, UniProt entry version and any relationship. Isoform queries are rejected to avoid silently treating an entry-level measurement as isoform-specific. GOA retains any annotated product form. For a cross-species relationship, the filters apply to the observed species.

## Choosing a tool

| Tool | Inputs and use | Read the output as |
| --- | --- | --- |
| `uniprot_conditions` | Start with `accession`. Use `refresh=true` to replace the observed UniProt cache. | Organism and gene mapping plus tissue specificity, stage, induction and subcellular statements. Evidence belongs to the individual statement. |
| `goa_components` | Filter by `go_id` and/or `evidence`. | Component term, qualifier, negation flag, GO evidence code, supporting references, date, extension and product form. |
| `paxdb_abundance` | Use exact `organ`, a `study` name substring or `integrated=false`. | Relative abundance in ppm, study ID, organ, instrument, publication, external identifier and mapped accessions. Keep the sample and technique when comparing values. |
| `bgee_expression` | Match exact `anatomy` and `stage` by name or ID. Optionally filter `sex`, `strain` and `expression`. | Healthy gene expression calls with quality, score and p-value. Omit sex for all rows. The value `"any"` selects aggregate records. |
| `hpa_localization` | Start with `accession`. Human proteins only. | Subcellular compartments seen by antibody immunofluorescence, with the atlas's reliability grade, then tissues, cell types and cell lines where the gene's RNA is enriched. Localization is measured on the protein. RNA enrichment is indirect. No function annotation is returned. |
| `atlas_studies` | Search `query` in study title, factors or accession. Filter exact `species`, `kind` and `assay`. | Catalog hits and study IDs. Use `kind="Differential"` for comparisons or `"Baseline"` for levels. |
| `atlas_design` | Supply the catalog `study`. | Groups, assay counts, test and reference labels and supported filenames. An empty matrix list indicates an unsupported format. |
| `atlas_differential` | Supply `accession` and `study`. Optionally filter `contrast` or `max_p_value`. | Signed log₂ fold change for test versus reference, reported p-value, matched gene and any probe ID. Zero is preserved. Missing values become null and fail numeric cutoffs. |
| `atlas_baseline` | Supply `accession`, `study` and optionally an exact `group` ID or label. | RNA TPM or the study's within-sample protein abundance metric. Multi-value summaries retain the source order. Inspect the study methods before assigning summary labels or units. |

Every tool with an `accession` accepts `related`. The Atlas catalog and design tools handle metadata only. Expression lookups use stable identifiers from the observed UniProt record. The tools avoid gene-symbol joins and check study organism names. A missing mapping or unsupported format can limit coverage even when the organism is represented.

## Evidence review

| Source | Suitability and implemented rule |
| --- | --- |
| [UniProtKB](https://rest.uniprot.org/) | **Direct** for a location or explicit protein-level statement carrying experimental ECO:0000269 and an associated PubMed citation. Explicit experimental transcript observations are **indirect**. Unclear, mixed or uncited statements remain **context**. Check free text before drawing conclusions. Organism identifies the entry. |
| [GOA](https://www.ebi.ac.uk/GOA) | **Direct** for a positive, referenced cellular component annotation with IDA or HDA. The [GO evidence guide](https://geneontology.org/docs/guide-go-evidence-codes/) distinguishes direct assays from interaction, genetic and computational inferences. The conservative filter leaves generic EXP and other codes in **context**. Negated rows retain `negated=true` and never count as positive observations. |
| [PaxDb 6.1](https://pax-db.org/downloads/6.1/datasets/) | **Direct** for a positive single-study abundance with a study link, matching taxon and unambiguous entry mapping. The primary accession must occur in the cross-reference. Secondary IDs can clarify an existing match. Integrated estimates, unresolved multi-entry mappings and species-level estimates for a strain stay **context**. [Ppm is relative abundance](https://v6-0.pax-db.org/help). An entry match does not resolve shared peptides or isoforms. |
| [Bgee v16](https://www.bgee.org/support/tutorial-expression-calls) | **Indirect** for an encoding gene or a partner's gene. Calls may aggregate underlying conditions. The call p-value concerns expression in a condition. Use a differential study for changes between conditions. |
| [Expression Atlas catalog](https://ftp.ebi.ac.uk/pub/databases/microarray/data/atlas/experiments.json) | **Context** for finding studies and comparisons. A study title cannot establish target coverage. |
| [Expression Atlas matrices](https://ftp.ebi.ac.uk/pub/databases/microarray/data/atlas/experiments/) | **Indirect** for matched gene-level results including gene-mapped proteomics. The supported matrices do not uniquely identify a protein accession. An entirely missing result stays **context**. Check the experiment's methods for p-value adjustment. A cutoff filters reported values without recalculating significance. |

A qualifying experimental observation on a related protein is always **indirect** for the target. In each row `basis` explains the decision. Separate evidence on the target's encoding gene from evidence on a different protein using `subject.related`. Repeated entries, overlapping studies, GO annotations, aggregate calls and multiple records citing the same publication can share underlying evidence. Deduplicate by publication and experiment before describing independent support.

## Terminal examples

```bash
.venv/bin/python -m tools.conditional_tools
.venv/bin/python -m tools.conditional_tools --describe atlas_differential
.venv/bin/python -m tools.conditional_tools uniprot_conditions '{"accession":"P35637"}'
.venv/bin/python -m tools.conditional_tools paxdb_abundance '{"accession":"P35637","organ":"BRAIN","integrated":false,"limit":3}'
.venv/bin/python -m tools.conditional_tools bgee_expression '{"accession":"P35637","anatomy":"UBERON:0000955","sex":"any","limit":2}'
.venv/bin/python -m tools.conditional_tools atlas_studies '{"species":"Homo sapiens","query":"exercise training"}'
.venv/bin/python -m tools.conditional_tools atlas_design '{"study":"E-GEOD-60590"}'
.venv/bin/python -m tools.conditional_tools atlas_differential '{"accession":"P35637","study":"E-GEOD-60590","contrast":"g2_g1"}'
.venv/bin/python -m tools.conditional_tools atlas_baseline '{"accession":"P35637","study":"E-GTEX-8","group":"amygdala"}'
```

## Installation and coverage

Use Python 3.10+ in the project environment. The current workspace already has local data. For a new checkout run the following from the project root.

```bash
.venv/bin/python -m pip install -r tools/conditional_tools/requirements.txt
.venv/bin/python -m tools.conditional_tools.setup_data
```

See [data sources](../../data/README.md) and [the installation manifest](../../data/conditional_manifest.json). The default files and indexes use about 7 GiB. Allow additional space for temporary files. The installer supports `--only goa`, `--only paxdb`, `--only bgee`, `--only hpa` and `--only atlas`. Use `--refresh` to replace selected source files and rebuild indexes.

- GOA covers the collection's eight taxa, including a QuickGO cellular component export for fission yeast. To install the [full UniProt GAF](https://ftp.ebi.ac.uk/pub/databases/GO/goa/UNIPROT/goa_uniprot_all.gaf.gz) run `.venv/bin/python -m tools.conditional_tools.setup_data --only goa --global-goa`. This optional download alone is about 29 GB. Allow substantial additional space and time for indexing. When present, `global.sqlite` takes precedence. Refresh that index with the same flag.
- PaxDb includes human, mouse, rat, fruit fly, worm, Arabidopsis, budding yeast and fission yeast. Budding yeast abundance is at taxon 4932, broader than strain 559292.
- Bgee includes human, mouse, rat, fruit fly and worm. Missing species return a coverage error.
- The full Atlas catalog is local. Five studies are preloaded across RNA-seq baseline and differential, microarray differential and gene-mapped proteomics baseline and differential. Additional supported study files are cached upon use. Preload a study with `.venv/bin/python -m tools.conditional_tools.setup_data --only atlas --study E-GTEX-8`. Matrix naming and columns vary across studies. The parser requires recognized gene ID columns and the declared groups or paired contrast columns. It does not parse raw reads, arbitrary supplementary files or microRNA assays.
- UniProt entries are downloaded on first use. Cached entries, local indexes and study files can have different update dates. Preserve the returned entry version, study accession and manifest with any analysis.

## Verification

```bash
.venv/bin/python -m pytest -q tools/conditional_tools/tests
.venv/bin/python -m tools.conditional_tools.backtest
```

The backtest takes a read-only URI from `MONGODB_URI` or a hidden prompt. It reads one human FUS record from `protein_function_discovery.proteins`, refreshes its UniProt entry, checks all eight calls, and tests indirect evidence on PRMT1 using the IntAct record from the interaction backtest or a live IntAct query. It writes [a local JSON report](../../data/test_reports/P35637_conditions.json). This is a retrieval and evidence-classification check. It does not test predictive accuracy for undiscovered functions.
