# Molecular tools for agents

Create one `MolecularTools()` per session and call `list_tools()` to discover the registered functions. Each entry contains `name`, `description`, `input_schema`, `output_schema` and `example`. The JSON Schemas describe the argument object and the successful `result` value. The registry validates both. Pass an alternative data root with `MolecularTools(data_dir=...)` to isolate runs.

```python
from tools.molecular_tools import MolecularTools

with MolecularTools() as kit:
    specs = {s["name"]: s for s in kit.list_tools()}
    spec = specs["aaindex_profile"]
    response = kit.call(spec["name"], spec["example"])
    if response["ok"]:
        print(response["result"]["mean"])
    else:
        print(response["error"]["code"], response["error"]["message"])
```

The command line accepts a JSON object or `-` to read it from standard input. Run these commands from the project root in the activated environment.

```bash
python -m tools.molecular_tools --describe
python -m tools.molecular_tools --describe structure_atoms
python -m tools.molecular_tools pdb_download '{"pdb_id":"4HHB"}'
python -m tools.molecular_tools structure_atoms '{"file":"4HHB.cif","chain":"A","residue":"1","atom_name":"CA"}'
python -m tools.molecular_tools sifts_map '{"pdb_id":"4HHB","chain":"A","pdb_residue":"1"}'
```

## Sequences and annotations

| Function | Input | Result and use |
| --- | --- | --- |
| `uniprot_search` | Protein name or UniProt query, optional limit | Live first page of candidate accessions, gene names, review status, organisms and lengths. Narrow broad queries by organism. |
| `uniprot_get` | UniProt accession | Live sequence, identifiers, review status, function descriptions, domains, motifs, keywords and PDB links. |
| `swissprot_get` | Primary accession or entry name | Same record fields from the local reviewed snapshot. Use the release field to track annotation changes. |
| `sequence_properties` | Raw sequence and optional pH | Biopython residue counts and fractions, mass in Da, pI, net charge, hydropathy, aromaticity and instability index. |
| `aaindex_search` | Optional text, offset and limit | Find local property codes by description or page through the catalog. |
| `aaindex_get` | AAindex1 code | Property definition, citation and 20 amino acid values. Check the original scale before comparing values. |
| `interpro_domains` | UniProt accession, offset and limit | Live InterPro domains, families, repeats and sites with member-database signatures and residue ranges, plus stretches of 40 or more residues that no entry covers. Computed from the sequence. GO terms and descriptions are not returned. |
| `disorder_regions` | UniProt accession, offset and limit | Live MobiDB predictions: disordered regions, linear interaction peptides, low-complexity stretches and AlphaFold low-confidence stretches. Curated, localization and processing fields are not returned. |
| `aaindex_profile` | Code and sequence | Scores in sequence order, count of missing scores and mean over known values. Missing values stay null. |

Use [UniProtKB](https://www.uniprot.org/uniprotkb) queries such as `gene_exact:HBA1 AND organism_id:9606 AND reviewed:true`. The sequence tools accept the 20 standard one-letter amino acid codes, with whitespace and case ignored. They reject ambiguous residues to preserve sequence positions. Raw sequences should omit FASTA headers. Domain and motif endpoints are 1-based and inclusive. A null endpoint is unknown. Inspect `uncertain` and `isoform` before interpreting a location. An empty annotation list means the record supplied no matching annotation.

## Structures and residue mapping

| Function | Input | Result and use |
| --- | --- | --- |
| `pdb_structures` | UniProt accession, offset and limit | Live SIFTS list of experimental structures that cover the protein, best first, with chains, method, resolution and covered range. An empty list means none is mapped. |
| `pdb_entry` | PDB ID | Live RCSB methods, resolution where available, polymer composition, assembly IDs and bound components. |
| `pdb_download` | PDB ID, optional numeric assembly ID | File name and source of the deposited mmCIF or requested biological assembly. |
| `alphafold_models` | UniProt accession | Live list of predictions with sequence bounds, version, mean pLDDT and links to coordinates, confidence and predicted aligned error where available. |
| `alphafold_download` | Accession and model ID when multiple models exist | Predicted mmCIF file name and aligned arrays of model residue numbers and pLDDT. Always checks live metadata. |
| `sifts_map` | PDB ID, optional chain, PDB residue, accession and UniProt position | Exact pairs from SIFTS XML with an observation flag. Filters work in both directions within the specified entry. |
| `structure_summary` | File name and optional model index | Counts of modeled amino acids by chain, selected atoms and nonwater hetero groups, including ions and modified residues. |
| `structure_atoms` | File name, optional model, chain, residue and atom name | Paged three-dimensional coordinates in Å and selected alternate locations. |
| `residue_neighbors` | File name, chain, residue and optional radius in Å | Nearby residues and ligands ordered by minimum heavy-atom distance. This includes sequential neighbors and omits water. |
| `pocket_prediction` | File name, offset and limit | Ligand-binding pockets predicted by the local P2Rank program, with residues, probability and center. Uses the AlphaFold profile for `AF-` files. An empty list does not show that the protein lacks a binding site. Install with `python -m tools.molecular_tools.setup_pockets`. |
| `dssp_assign` | File name and optional chain | First-model secondary structure, solvent-accessible area in Å², relative accessibility and backbone angles in degrees. Undefined angles are null. |

- Pass the returned `file` unchanged to structural tools. Files live in `data/structures`. The download tools and SIFTS use cached files unless `refresh` is true. Metadata queries use the network.
- Bio.PDB uses model index 0 by default and selects one alternate location per atom. Identify a residue by author chain and residue string, including an insertion code such as `"42A"`. Use `residue_name` to resolve collisions. For paged results, `offset` counts matching rows from zero and `total` is the full match count.
- Use SIFTS to translate positions. For example, chain A residue `"1"` in `4HHB` maps to position 2 in `P69905`. Some pairs lack observed coordinates. An assembly may contain copies of deposited chains.
- Keep experimental coordinates and predicted models distinct in any evidence record. pLDDT measures local prediction confidence on a 0–100 scale. For fragments, inspect the model sequence bounds before associating residue numbers with a full protein.
- DSSP uses the whole first model before applying a chain filter. Common codes include `H` for alpha helix, `E` for strand and `-` for no regular assignment. Relative accessibility uses Sander normalization. The classic DSSP output format can limit support for large structures or multi-character chain IDs.

## Embedding similarity

| Function | Input | Result and use |
| --- | --- | --- |
| `faiss_create` | Index name, unique identifiers and one vector per identifier | Persists normalized vectors under `data/faiss` and returns count and dimension. Replacing an index requires explicit `overwrite=true`. |
| `faiss_search` | Index name, query vector and optional k | Returns up to k identifiers ordered by decreasing cosine similarity. |

Supply nonzero, finite vectors of equal length from the same embedding model and preprocessing pipeline. The caller provides the embeddings. FAISS uses exact inner-product search on normalized vectors, rebuilding the in-memory index on first access in a new session. Similarity by itself cannot establish protein function.

## Handling failures and extending the catalog

Check `ok` before using a response. Both success and failure include `tool`. Failure includes `error.code` and `error.message`. Correct arguments for `invalid_input` or `invalid_data`. Check identifiers, local data and installed executables for `not_found`. Inspect the source status for `network_error`. Log `invalid_result` or `tool_error` for investigation. Keep an empty result distinct from a failed request.

To add a tool, define a typed provider method with a purpose docstring, annotate its parameters and return type, and decorate it with `@tool(...)` containing example arguments. Add a new provider class to the registry if needed. Undecorated helpers stay private to the provider. Add an offline fixture and check the generated schemas with `--describe`.
