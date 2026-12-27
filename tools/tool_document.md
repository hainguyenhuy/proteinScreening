# Protein screening tools

The Explorer calls these tools to add evidence to the graph. Every tool returns a measurement or a value computed from the sequence or structure.

## Molecular evidence

What the protein is: its sequence, domains, disorder, structure and binding sites.

| Tool | Definition | Purpose |
| --- | --- | --- |
| `sequence_properties` | Mass, isoelectric point, net charge, hydropathy and residue composition computed from the sequence. | Describe the chain's physical character, such as charged, hydrophobic or low complexity. |
| `aaindex_profile` | One AAindex property scale scored along the sequence. | Locate stretches with a property, such as hydrophobic or charged segments. |
| `interpro_domains` | InterPro domain, family, repeat and site boundaries, plus stretches no entry covers. Entry names are withheld. | Show the domain architecture and the regions outside it, where a second activity could sit. |
| `disorder_regions` | Predicted disordered regions, linear interaction peptides, low-complexity stretches and AlphaFold low-confidence stretches from MobiDB. | Mark flexible regions that can bind partners. |
| `alphafold_models` | AlphaFold predictions for the protein, with sequence range and mean pLDDT. | Show whether a predicted structure exists and how reliable it is. |
| `alphafold_download` | Saves an AlphaFold model and returns per-residue pLDDT. | Supply coordinates and per-residue confidence to the structure tools. |
| `pdb_structures` | Experimental structures that cover the protein, with chains, method, resolution and covered range. | Show which parts have an experimental structure and which entries to download. |
| `pdb_download` | Saves a PDB structure or biological assembly. | Supply coordinates to the structure tools. |
| `sifts_map` | Residue-by-residue mapping between a PDB entry and the UniProt sequence. | Move positions between structure and sequence to compare sites across tools. |
| `structure_summary` | Counts of chains, residues, atoms, ligands, ions and modified residues in a structure file. | Show which ligands and cofactors the structure holds. |
| `structure_atoms` | Three-dimensional coordinates of selected atoms. | Measure positions and distances within a site. |
| `residue_neighbors` | Residues and ligands within a radius of a chosen residue. | Describe what surrounds a site. |
| `dssp_assign` | Secondary structure, solvent accessibility and backbone angles for each residue. | Show which residues are buried or exposed and how the chain folds. |
| `pocket_prediction` | Ligand-binding pockets predicted from a structure by P2Rank, with residues and probability. | Locate candidate binding sites and test whether they lie outside the main domain. |

## Relational evidence

What the protein associates with: partners, complexes, regulated genes and RNAs.

| Tool | Definition | Purpose |
| --- | --- | --- |
| `string_partners` | STRING partners with a score and evidence channels: neighborhood, gene fusion, co-occurrence, co-expression and experiments. | Show which proteins associate with the target. |
| `partner_modules` | The target's STRING partners grouped into modules by how strongly the partners link to each other. | Show whether the protein works with one set of partners or several. |
| `intact_interactions` | Experimentally recorded interactions from IntAct, with method, interaction type, publications and negative results. | Show partners observed to bind in experiments. |
| `hts_interactions` | Partners found in BioPlex affinity purification–mass spectrometry screens, with cell line and probability. | Show screened partners and the cell line they occur in. |
| `trrust_regulation` | Transcription factor to target gene records from TRRUST, with activation or repression. | Show the genes the protein regulates or is regulated by. |
| `rnainter_interactions` | RNA–protein interactions from RNAInter, with experimental and predicted evidence. | Show the RNAs the protein binds. |
| `encode_experiments` | ENCODE ChIP-seq and eCLIP experiments for the protein, by biosample. | Find the DNA- or RNA-binding experiments to read peaks from. |
| `encode_peak_files` | Peak files of one ENCODE experiment. | Choose the file whose peaks to read. |
| `encode_peaks` | Binding intervals from one ENCODE peak file. | Show where on the genome the protein binds. |
| `gencode_lookup` | GENCODE gene and transcript records by symbol or identifier. | Place a gene on the genome. |
| `gencode_overlap` | Genes and transcripts that overlap a genomic interval. | Link binding intervals to the genes they fall in. |

## Conditional evidence

Where, when and under what condition the protein is found: compartment, tissue, cell type and abundance.

| Tool | Definition | Purpose |
| --- | --- | --- |
| `uniprot_conditions` | UniProt statements on subcellular location, tissue specificity, developmental stage and induction, each with its evidence. | Show where and under what condition the protein is reported. |
| `goa_components` | GO cellular component annotations with evidence code and references. | Show the compartments that have direct experimental support. |
| `hpa_localization` | Human Protein Atlas compartments seen by immunofluorescence, with reliability, and tissue, cell-type and cell-line RNA enrichment. | Show measured main and additional compartments and where the gene is enriched. |
| `paxdb_abundance` | Protein abundance in ppm by organ and study from PaxDb. | Show in which tissues the protein is abundant. |
| `bgee_expression` | Healthy gene expression calls by anatomical structure and developmental stage from Bgee. | Show where and when the gene is expressed. |
| `atlas_baseline` | Expression Atlas baseline expression of the gene in one study, by group. | Show expression across the tissues or conditions of one study. |
| `atlas_differential` | Expression Atlas log fold change of the gene between two conditions in one study. | Show which conditions change the gene's expression. |

## custom_tools

If no existing tool covers the task, agents with workspace write access can [create, test and register a tool](custom_tools/README.md).

<!-- custom_tools:start -->
<!-- custom_tools:end -->
