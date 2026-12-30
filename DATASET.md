# MoonProt graph coverage

The build targets `protein_function_discovery` and uses the two collections `knowledge_graph` and `protein_documents`. Query graph manifests with `{"kind":"graph"}`. Other records in the graph collection store shared data. Each observation has its own target, masked target annotations and node membership. For a target with no reliable sequence, the manifest records the reason it cannot be constructed.

| Outcome | MoonProt records | Interpretation |
| --- | ---: | --- |
| Mapped with an exact STRING sequence | 438 | The root sequence matches the STRING representative. |
| Mapped by accession cross-reference | 76 | The STRING representative differs from the query. The target document preserves the query sequence. |
| Isolated | 169 | The query has a document and any available ProteinKG25 component and process edges. No STRING edges are inferred. |
| Unresolved | 19 | The available identifiers and sources did not establish a usable sequence. |
| Total | 702 | The 683 sequence-bearing records represent 672 distinct sequences. |

Of the isolated targets, 137 lack an unambiguous STRING taxon and 32 lack an unambiguous protein in the selected proteome. STRING v12.5 contributes 103 different taxon networks. Counts refer to MoonProt observations, so repeated sequences are included.

## Choosing records

For a stringent sequence-based analysis, require `status="mapped"`, `string_sequence_exact=true` and exclude `sequence_source="UniProt_reference"`. The existing labeled workflow also requires an independently resolved MongoDB mapping. Among its 255 resolved targets, 254 have STRING neighborhoods. No model experiment or accuracy evaluation was performed.

| Sequence source | Count |
| --- | ---: |
| Resolved MongoDB protein | 255 |
| MoonProt FASTA | 398 |
| Listed UniProt record | 6 |
| Supplemental UniProt reference | 24 |

The [reference table](screening/reference_ids.json) supplies 24 substitutes for records with missing sequences. Sixteen have mapped neighborhoods and eight are isolated. The table records the matching evidence and expected taxon. Species-level matches can differ from the studied strain or isoform. Treat these records as provisional. They are flagged in the graph summary and excluded by the labeled CLI. The Constructor sees the match quality, without the publication identifiers or matching notes.

Where the FASTA header disagreed with the listed accession, the build checked for an exact sequence match. In particular, records 8, 40, 513 and 619 use the accession supported by their FASTA sequences. The organism reported for record 8 still conflicts with that sequence's UniProt organism. Its graph describes the supplied sequence. Record 202 retains the residues without assigning either conflicting accession.

The following unresolved MoonProt IDs require a confirmed full sequence or accession before they can be used as queries.

```text
109 264 281 298 301 343 406 525 547 590 591 592 593 595 596 597 599 695 701
```

## Reading a graph

```python
from screening.knowledge import lookup
from screening.storage import database

with database() as db:
    graph = lookup(db, mid=5)
    print(graph.summary())
    print(graph.neighbors(graph.target, kind="STRING", limit=5))
    print(graph.neighbors(graph.target, kind="ProteinKG25", limit=5))
    print(graph.document(graph.target)["structure"])
```

The underlying adjacency arrays are shared across observations. The reader restricts all endpoints to the selected graph on each traversal. It also uses the filtered target-specific GO list in both directions. A GO term shared with a neighbor remains visible through that neighbor. Constructed nodes and edges belong to local run artifacts and never modify the source network.

## Documents

The 805,772 node documents consist of 778,534 protein documents and 27,238 GO documents. They include dedicated observation documents so a representative STRING sequence never replaces the query in the Constructor's view. The same sequence can appear in both roles. Counts below are overlapping fields across documents.

| Field available | Protein documents |
| --- | ---: |
| Sequence and length | 778,534 |
| GO cellular component identifiers | 120,208 |
| PDB or AlphaFold cross-references | 21,776 |
| Human Protein Atlas measurements | 18,020 |
| Measured C-alpha geometry | 432 |

The geometry collection found matches for 244 distinct query sequences among 269 with PDB references. Where an identical sequence appears as a neighbor, it can reuse the measurement.

## Evidence boundaries and source material

[STRING](https://string-db.org/cgi/download) provides scored functional associations, sequences and aliases. [ProteinKG25](https://zjunlp.github.io/project/ProteinKG25/) provides GO types, labels and protein associations. The index combines the supplied data splits, deduplicates positive associations and excludes negated assertions. Cross-references come from [UniProt](https://www.uniprot.org/). The supplemental identifiers include the [yeast NAG5 locus](https://pmc.ncbi.nlm.nih.gov/articles/PMC4376941/), [two plant RefSeq accessions](https://link.springer.com/article/10.1007/s12298-025-01606-1) and the [TVAG_190450 locus](https://pmc.ncbi.nlm.nih.gov/articles/PMC3955661/). These references serve only to resolve identity.

Structure summaries use [RCSB PDB](https://www.rcsb.org/) coordinates and include the fraction of target residues measured. [Human Protein Atlas](https://www.proteinatlas.org/about/download) locations and expression values apply only to matched human proteins. A structure identifier by itself supplies no geometry. Missing location, structure and expression data are left empty. GO documents expose only identifiers and aspect. Neighbor GO labels and target process terms can be informative by design. Functional labels and pathway descriptions are excluded from node documents.

The [build guide](README.md) describes the reproducible commands. The local [coverage report](data/coverage.json) provides per-record statuses, counts, and the results of the source checks.
