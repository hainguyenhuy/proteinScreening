# Molecular data

The [manifest](manifest.json) records the installed datasets. Generated data and caches are ignored by Git. Restore the datasets with `python -m tools.molecular_tools.setup_data` from the repository root.

| Path | Contents and source |
| --- | --- |
| `aaindex/aaindex1` | [AAindex1](https://www.genome.jp/aaindex/) original text. Each scale includes the source citation when available. |
| `swissprot/uniprot_sprot.dat.gz` | Complete [reviewed UniProtKB flat file](https://ftp.uniprot.org/pub/databases/uniprot/current_release/knowledgebase/complete/) with sequences and annotations. The UniProt Consortium provides the data under CC BY 4.0 as stated in the release metadata. |
| `swissprot/RELEASE.metalink` | UniProt release identifier and publisher checksum used to verify the download. |
| `swissprot/swissprot.sqlite` | Local index of the full compressed records by primary accession and entry name. |
| `structures/` | [RCSB PDB coordinates and assemblies](https://www.rcsb.org/docs/programmatic-access/file-download-services) and [AlphaFold DB](https://alphafold.ebi.ac.uk/api-docs) prediction files. Place additional local PDB or mmCIF files here. |
| `alphafold/` | Versioned per-residue confidence files from AlphaFold DB. |
| `sifts/` | [PDBe SIFTS](https://www.ebi.ac.uk/pdbe/docs/sifts/) residue-level XML files compressed with gzip. |
| `p2rank/` | [P2Rank 2.5.1](https://github.com/rdk/p2rank) (MIT) and an [Eclipse Temurin 17](https://adoptium.net/) Java runtime, both pinned by SHA-256 in `pockets_manifest.json`. Installed by `python -m tools.molecular_tools.setup_pockets`. |
| `faiss/` | Created on first use. Each named archive stores caller-supplied identifiers and normalized vectors for a FAISS cosine index. |

Keep source IDs, release numbers and file names with any saved analysis. Live records may advance independently of the local snapshot. Use `refresh=true` on file retrieval tools to replace cached files. Files supplied by the caller should have distinct names from remote downloads.

## Interaction sources

Run `python -m tools.interactional_tools.setup_data` to prepare the separate [interaction manifest](interaction_manifest.json) and local datasets.

| Path | Source and use |
| --- | --- |
| `trrust/` | [TRRUST v2](https://www.grnpedia.org/trrust/), Han et al., [Nucleic Acids Research](https://doi.org/10.1093/nar/gkx1013), CC BY-SA 4.0. The human and mouse TSVs retain each publication and regulation mode. Manifest counts refer to source rows, which can repeat gene pairs. |
| `gencode/` | Comprehensive chromosome GTFs from [GENCODE human release 50](https://www.gencodegenes.org/human/release_50.html) and [mouse release M39](https://www.gencodegenes.org/mouse/release_M39.html). SQLite indexes keep gene and transcript spans on GRCh38 and GRCm39. The source GTFs retain the exon annotations. |
| `rnainter/` | [RNAInter v4.0](https://doi.org/10.1093/nar/gkab997) [RNA–protein archive](http://www.rnainter.org/raidMedia/download/Download_data_RP.tar.gz) and a protein-sorted Parquet file. The publisher serves the archive over HTTP. The installer verifies the archive against the locally calculated SHA-256 digest of the installed v4.0 snapshot. |
| `bioplex/` | [BioPlex 3.0](https://bioplex.hms.harvard.edu/interactions.php) HEK293T and HCT116 network tables (Huttlin et al., [Cell 2021](https://doi.org/10.1016/j.cell.2021.04.011)) and a SQLite index that stores each pair in both directions. Cite the publication when reusing the data. |
| `encode/` | Downloaded BED peak files checked against [ENCODE](https://www.encodeproject.org/help/rest-api/) file metadata. Cite each file and experiment accession when reusing data. |

[STRING](https://string-db.org/help/api/), [IntAct](https://www.ebi.ac.uk/intact/), [Reactome](https://reactome.org/ContentService/) and ENCODE searches use live endpoints. Retain the retrieval date and source IDs with published results.

## Conditional sources

Run `python -m tools.conditional_tools.setup_data` to install the [conditional datasets](conditional_manifest.json). The [agent guide](../tools/conditional_tools/README.md) describes evidence rules, the optional worldwide GOA file and study downloads. The manifest records installed source URLs, SHA-256 checksums and index counts. On-demand caches can contain additional records.

| Path | Source and use |
| --- | --- |
| `uniprot/` | [UniProtKB REST](https://rest.uniprot.org/) entry JSON with gene cross-references, organism and evidence-tagged comments. |
| `goa/` | Seven [GOA organism GAF files](https://ftp.ebi.ac.uk/pub/databases/GO/goa/), a [QuickGO](https://www.ebi.ac.uk/QuickGO/) GAF export for taxon 284812, [GO Basic](https://current.geneontology.org/ontology/go-basic.obo) term names and a SQLite cellular component index. |
| `paxdb/` | [PaxDb 6.1 archives and UniProt cross-references](https://pax-db.org/downloads/6.1/) with indexed study metadata and abundance measurements. Retain the original publication link and tissue for each measurement. |
| `bgee/` | [Bgee 16.0](https://www.bgee.org/ftp/bgee_v16_0/download/calls/expr_calls/) simple calls across all conditions for five species. Parquet files preserve anatomical structure, stage, sex, strain, quality and statistics. |
| `hpa/` | [Human Protein Atlas](https://www.proteinatlas.org/about/download) table, CC BY-SA 4.0. The index keeps only subcellular location, its reliability grade and RNA specificity columns. The atlas's protein class, biological process, molecular function and disease columns are never copied. |
| `atlas/` | [Expression Atlas](https://ftp.ebi.ac.uk/pub/databases/microarray/data/atlas/) study catalog, design XML and selected baseline and differential gene matrices. |
| `test_reports/P35637_conditions.json` | Local FUS backtest results including the PRMT1 association and observed gene IDs. |
