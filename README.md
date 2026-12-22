# proteinScreening

See the [tool guide](tools/tool_document.md) to choose a tool and interpret its output. The [molecular guide](tools/molecular_tools/README.md) covers sequence analysis, structures, embeddings and coordinate conventions.

## Agent harness and custom tools

Use `AllTools` to discover and call the molecular, interactional, conditional and enabled custom tools in one session. The combined registry requires the dependencies of all three built-in toolkits.

```python
from tools.catalog import AllTools

with AllTools() as kit:
    catalog = kit.list_tools()
    response = kit.call("aaindex_get", {"index_id": "KYTJ820101"})
```

Run `.venv/bin/python -m tools` to list the combined catalog or `.venv/bin/python -m tools.custom_tools` to list only enabled extensions. Agents with workspace access can [add, test and document a custom tool](tools/custom_tools/README.md) without changing any built-in toolkit.

## Conditional tools

Use [ConditionalTools](tools/conditional_tools/README.md) for tissue, developmental stage, induction, localization, abundance and gene expression. Each observation separates direct experiments on the target from indirect evidence on encoding genes or related proteins. The guide covers evidence rules, local coverage, installation and the MongoDB backtest.

```bash
.venv/bin/python -m tools.conditional_tools
.venv/bin/python -m tools.conditional_tools --describe goa_components
.venv/bin/python -m tools.conditional_tools goa_components '{"accession":"P35637","evidence":"direct"}'
```

## Interactional tools

The [interaction guide](tools/interactional_tools/README.md) covers STRING, IntAct, ENCODE, Reactome, TRRUST, RNAInter and GENCODE. Import `InteractionalTools` from `tools.interactional_tools`. This toolkit shares the agent interface with the molecular tools.

```bash
.venv/bin/python -m tools.interactional_tools
.venv/bin/python -m tools.interactional_tools --describe encode_experiments
.venv/bin/python -m tools.interactional_tools trrust_regulation '{"symbol":"FUS"}'
```

For a new checkout, run the interaction guide's installation and data setup commands after creating the environment below.

## Start the molecular tools in this workspace

Run from the repository root. The local environment already contains Biopython (including Bio.PDB), FAISS CPU and the DSSP executable. The datasets are ready under [data/](data/README.md).

```bash
source .venv/bin/activate
python -m tools.molecular_tools
python -m tools.molecular_tools --describe swissprot_get
python -m tools.molecular_tools swissprot_get '{"identifier":"P69905"}'
```

Use the same interface from Python. The catalog includes JSON Schemas and example arguments for each registered method.

```python
from tools.molecular_tools import MolecularTools

with MolecularTools() as kit:
    catalog = kit.list_tools()
    reply = kit.call("swissprot_get", {"identifier": "HBA_HUMAN"})
    if not reply["ok"]:
        raise RuntimeError(reply["error"])
    sequence = reply["result"]["sequence"]
    print(kit.call("sequence_properties", {"sequence": sequence, "ph": 7.4}))
```

## Set up a fresh checkout

Use Python 3.10+ with a compatible FAISS CPU wheel and DSSP 4.x. For example, with Micromamba installed, run the following in a fresh checkout. The package manager supplies the native `mkdssp` program. An existing virtual environment with `mkdssp` on PATH can use the same pip and data commands.

```bash
micromamba create -y -p "$PWD/.venv" -c conda-forge python=3.11 pip dssp=4.5.3
.venv/bin/python -m pip install -r tools/molecular_tools/requirements.txt
.venv/bin/python -m tools.molecular_tools.setup_data
```

Data setup needs about 3 GiB for this release. A refresh temporarily requires space for a second index. The script downloads the current release on first run and reuses an existing local snapshot on subsequent runs. Use `--refresh` to fetch the latest release and rebuild. The [manifest](data/manifest.json) records the sources, digests and counts.

## Run checks

```bash
.venv/bin/python -m pip install pytest
.venv/bin/python -m pytest -q tools/molecular_tools/tests
MOLECULAR_LIVE=1 .venv/bin/python -m pytest -q tools/molecular_tools/tests
```

The first test run stays offline and skips the downloaded-data check when the local index is absent. The second also uses the local Swiss-Prot index, all four remote sources and DSSP with a fresh temporary cache.
