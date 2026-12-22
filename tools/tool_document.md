# Protein screening tools

Check `ok` before reading `result`. An empty search result means no records matched the filters. It cannot prove biological absence. For paged results, `total` counts matches across all pages.

## molecular_tools

- `uniprot_search` — Use when you have a protein name or gene symbol but need a UniProt ID (accession). Returns candidate accessions, names, species, review status and sequence lengths. Match the gene and species before selecting an accession.
- `uniprot_get` — Use a known accession to check current UniProt annotations. Returns the sequence, organism, genes, reported functions, domains, motifs and PDB IDs. Domain and motif positions start at 1 and include both endpoints. Check the isoform before mapping a region.
- `swissprot_get` — Use for a reproducible, offline lookup of a reviewed protein by accession or entry name. Returns the canonical sequence, annotations, PDB IDs and local release. Record the release because live UniProt annotations may have changed.
- `sequence_properties` — Use to compare the physical and chemical properties of sequences or fragments. Returns length, amino acid composition, mass, charge at the chosen pH, isoelectric point, mean hydropathy, aromaticity and instability index. These estimates describe only the supplied sequence. Compare charges at the same pH.
- `aaindex_search` — Use when you know the property of interest, such as hydrophobicity, but need a numerical scale. Returns matching scale IDs and descriptions. Several scales may measure the same property differently, so check the definition with `aaindex_get`.
- `aaindex_get` — Use to interpret one amino acid property scale. Returns its definition, citation and a value for each of the 20 standard amino acids. Check what higher values mean on that scale. A null value means the score is unavailable.
- `aaindex_profile` — Use to locate regions with high or low values on a chosen scale. Returns one score per residue, the mean of known scores and the missing count. The first score corresponds to the first input residue. Preserve nulls to keep positions aligned.
- `pdb_entry` — Use to select an experimental structure before downloading it. Returns the experimental method, available resolution, chain count, molecule types, bound components and assembly IDs. Check that the entry includes the molecules relevant to your analysis.
- `pdb_download` — Use when you need experimental coordinates. Saves the deposited structure or a selected biological assembly and returns the source URL and local `file` name. Pass `file` to `structure_summary` to verify which chains are present.
- `sifts_map` — Use before transferring residue positions between UniProt and a PDB chain. Returns paired residue names and numbers, chain, accession and `observed`. If `observed=false`, the residue has a mapping but no observed coordinates.
- `alphafold_models` — Use to find predictions covering a target region. Returns model IDs, versions, sequence boundaries, mean confidence and file links. Select a model whose boundaries include the region. A high average can hide uncertain residues.
- `alphafold_download` — Use to inspect a prediction and its local confidence. Returns the saved coordinate filename, model details and paired residue numbers and pLDDT scores. Higher scores on the 0–100 scale indicate greater confidence in local geometry.
- `structure_summary` — Use to inventory a local experimental or predicted structure. Returns the model count and, for the selected model, residue counts by chain, atom count and counts of ligands, ions and other nonwater groups. A chain may cover only part of the protein.
- `structure_atoms` — Use to locate specific atoms in a coordinate file. Returns chain, residue, atom name, element, selected alternate location and x, y, z coordinates in ångströms (Å). Check the chain and residue labels before comparing positions.
- `residue_neighbors` — Use to find residues or ligands near a chosen site, including across chains. Returns their identities and minimum distances between non-hydrogen atoms in Å, closest first. Proximity suggests possible contact. It cannot establish binding affinity.
- `dssp_assign` — Use to assess local folding and solvent exposure in the first model. Returns secondary structure codes, accessible area in Å², relative accessibility and backbone angles per residue. Higher relative accessibility means more of the residue is exposed to solvent.
- `faiss_create` — Use when you already have protein embeddings and want to search them repeatedly. Saves the supplied vectors with their identifiers and returns the index name, entry count and vector dimension. Keep one embedding model and preprocessing method per index.
- `faiss_search` — Use a query embedding from the same model to find similar indexed proteins. Returns identifiers ranked by cosine similarity from −1 to 1. Higher scores indicate more similar vectors. Verify shared function independently.

## interactional_tools

- `string_resolve` — Use a gene symbol or accession to find the protein in STRING. Returns candidate STRING IDs, symbols, species IDs and descriptions. Verify the species and symbol, then pass the selected `string_id` to `string_partners`.
- `string_partners` — Use to identify proteins that may work together or physically associate. Returns partners, overall confidence and scores for experiments, databases, coexpression, genomic patterns and text mining. Check which evidence drives the score before inferring physical contact.
- `intact_interactions` — Use to inspect experimental support for a molecular interaction. Returns both molecules, method, interaction type, publications, confidence and flags for negative results and complex expansion. Check both flags before citing direct binding. A pair can come from a larger complex.
- `encode_experiments` — Use ChIP-seq to find studies of chromatin occupancy or eCLIP for RNA binding. Returns experiment IDs, targets, assays, species and samples. Select the relevant cell type or tissue before requesting peak files.
- `encode_peak_files` — Use an ENCODE experiment ID to select a file of regions with enriched signal (peaks). Returns file IDs, genome versions, peak types, processing methods, replicate numbers and URLs. Multiple files can represent the same experiment.
- `encode_peaks` — Use a selected file ID to locate enriched regions. Returns file metadata and each peak’s chromosome, start, end, strand and score. Coordinates are already 1-based and inclusive. Pass them unchanged to `gencode_overlap` with the same genome version.
- `gencode_lookup` — Use a human or mouse gene name or Ensembl ID to find its genomic location and transcripts. Returns gene and transcript IDs, types, coordinates, strand and annotation release. Multiple transcript rows can belong to one gene.
- `gencode_overlap` — Use to identify genes or transcripts intersecting a genomic interval. Returns each match’s identity, full span and strand. Spans include introns. Treat overlaps as candidates for investigation because overlap alone cannot identify the regulated gene.
- `trrust_regulation` — Use to find regulators of a human or mouse gene or genes controlled by a transcription factor. Returns regulator–target pairs, effects and publication IDs. Read each pair from factor to target. An unknown effect leaves activation versus repression unresolved.
- `rnainter_interactions` — Use to find RNA partners of a protein. Returns ranked pairs with identifiers, RNA types, species, scores and separate experimental and prediction fields. A prediction can also have experimental support. Use `predicted_only` to isolate pairs lacking experimental evidence.
- `reactome_events` — Use to place a protein in biological pathways or individual reactions. Returns event IDs, names, species and flags for inferred or disease-related events. Check the species and inference status before attributing an event to the target.
- `reactome_participants` — Use a Reactome event ID to identify other molecules involved. Returns names, types and reference IDs for molecules, complexes and sets. Shared participation supports a link to the same process. Direct contact requires separate evidence.

## conditional_tools

**Direct** evidence supports an experimental observation on the target protein. **Indirect** evidence concerns its encoding gene or a related protein or gene. **Context** covers study descriptions and observations with unclear support. For partner queries, keep `subject.target` separate from `subject.observed_accession`. Read each observation’s `basis` to understand its `evidence` grade.

- `uniprot_conditions` — Use for an overview of where and when a protein is reported. Returns species, gene IDs and statements about tissue, developmental stage, induction and cellular location. Check the evidence codes and references on each statement before treating it as experimental.
- `goa_components` — Use to check evidence for a cellular location or membership in a complex. Returns Gene Ontology terms, relationships, evidence codes, references and negation flags. A row with `negated=true` explicitly rejects the listed relationship and cannot support presence.
- `paxdb_abundance` — Use to compare protein abundance across tissues or cell lines. Returns abundance in parts per million (ppm), study details, protein IDs and publication links. Ppm measures the protein’s share of the sample. `integrated=true` marks a pooled estimate.
- `bgee_expression` — Use to check expression of the protein’s gene in healthy tissues. Returns present or absent calls by anatomy, stage, sex and strain, with quality, score and p-value. A present call supports gene expression. Use `paxdb_abundance` for protein measurements.
- `atlas_studies` — Use to find studies covering a condition or organism. Returns study IDs, titles, assays, factors and comparison counts. A matching study may lack data for the target gene. Inspect its design and expression results before citing it.
- `atlas_design` — Use before interpreting an Expression Atlas study. Returns sample groups, assay counts, comparison IDs, test and reference labels and available data files. Use the labels to establish which group is the reference for each comparison.
- `atlas_baseline` — Use to read expression levels within a sample group. Returns the gene, group, measurement type, values and source file. Check the units before comparing values. RNA levels in transcripts per million and gene-level protein abundance measure different quantities.
- `atlas_differential` — Use to compare expression between test and reference groups. Returns the gene, group labels, log₂ fold change, reported p-value and source file. A log₂ fold change of +1 means twice the reference expression and −1 means half. Check the study’s p-value adjustment before claiming significance.

## custom_tools

If no existing tool covers the task, agents with workspace write access can [create, test and register a tool](custom_tools/README.md).

<!-- custom_tools:start -->
<!-- custom_tools:end -->
