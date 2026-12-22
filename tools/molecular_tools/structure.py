"""Bio.PDB coordinate access and local DSSP calculations."""

import shutil
import sys
from collections import Counter
from pathlib import Path
from typing import Annotated

from Bio.PDB import DSSP, MMCIFParser, NeighborSearch, PDBParser, is_aa
from pydantic import Field
from typing_extensions import TypedDict

from .common import Chain, Limit, Offset, Provider, tool

File = Annotated[
    str,
    Field(
        pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]*\.(cif|mmcif|pdb)$",
        description="Filename in data/structures, as returned by pdb_download or alphafold_download.",
    ),
]
ResidueID = Annotated[
    str,
    Field(
        pattern=r"^-?[0-9]+[a-zA-Z]?$",
        description="Author residue number with optional insertion code, e.g. 42A.",
    ),
]
ModelIndex = Annotated[int, Field(ge=0, description="Zero-based model index, in file order.")]


class Site(TypedDict):
    chain: str
    residue: str
    name: str


class Summary(TypedDict):
    model_count: int
    model_index: int
    amino_acids_by_chain: dict[str, int]
    nonwater_hetero_groups: dict[str, int]
    atom_count: int


class Atom(Site):
    atom: str
    element: str
    altloc: str
    xyz_angstrom: list[float]


class Atoms(TypedDict):
    total: int
    atoms: list[Atom]


class Neighbor(Site):
    distance_angstrom: float


class Assignment(Site):
    secondary_structure: str
    accessible_area_angstrom2: int
    relative_accessibility: float | None
    phi_degrees: float | None
    psi_degrees: float | None


class Assignments(TypedDict):
    total: int
    assignments: list[Assignment]


def site(res):
    _, number, insertion = res.id
    return Site(chain=res.parent.id, residue=f"{number}{insertion.strip()}", name=res.resname)


def mkdssp():
    for prefix in (Path(sys.prefix), Path(sys.prefix) / "dssp"):
        local = prefix / "bin" / "mkdssp"
        if local.is_file():
            return str(local)
    binary = shutil.which("mkdssp") or shutil.which("dssp")
    if binary is None:
        raise FileNotFoundError("Install DSSP 4.x (mkdssp) as described in the README.")
    return binary


class StructureTools(Provider):
    def _load(self, file, model_index):
        root = (self.data / "structures").resolve()
        path = (root / file).resolve()
        if path.parent != root or not path.is_file():
            raise FileNotFoundError(f"Expected {file} under data/structures.")
        parser = PDBParser(QUIET=True) if path.suffix == ".pdb" else MMCIFParser(QUIET=True)
        structure = parser.get_structure(file, str(path))
        if model_index >= len(structure):
            raise ValueError(f"Only {len(structure)} model(s) available.")
        return path, structure[model_index]

    @tool(file="4HHB.cif")
    def structure_summary(self, file: File, model_index: ModelIndex = 0) -> Summary:
        """Count observed amino acids by chain, selected atoms and non-water HET groups (including ligands, ions and modified residues) in one Bio.PDB model."""
        _, model = self._load(file, model_index)
        groups = Counter(r.resname for r in model.get_residues() if r.id[0].startswith("H_"))
        return Summary(
            model_count=len(model.parent),
            model_index=model_index,
            amino_acids_by_chain={c.id: sum(is_aa(r) for r in c) for c in model},
            nonwater_hetero_groups=dict(groups),
            atom_count=sum(1 for _ in model.get_atoms()),
        )

    @tool(file="4HHB.cif", chain="A", residue="1", atom_name="CA")
    def structure_atoms(
        self,
        file: File,
        chain: Chain | None = None,
        residue: ResidueID | None = None,
        atom_name: str | None = None,
        model_index: ModelIndex = 0,
        offset: Offset = 0,
        limit: Limit = 100,
    ) -> Atoms:
        """Return a page of atom coordinates in Å. Filters intersect. Bio.PDB selects one alternate location per atom. Use atom_name='CA' for alpha carbons in proteins."""
        _, model = self._load(file, model_index)
        rows = []
        count = 0
        for res in model.get_residues():
            label = site(res)
            if (chain is not None and chain != label["chain"]) or (
                residue is not None and residue != label["residue"]
            ):
                continue
            for atom in res:
                if atom_name is not None and atom.name != atom_name:
                    continue
                if offset <= count < offset + limit:
                    rows.append(
                        Atom(
                            **label,
                            atom=atom.name,
                            element=atom.element,
                            altloc=atom.altloc.strip(),
                            xyz_angstrom=atom.coord.tolist(),
                        )
                    )
                count += 1
        return Atoms(total=count, atoms=rows)

    @tool(file="4HHB.cif", chain="A", residue="1", radius_angstrom=5)
    def residue_neighbors(
        self,
        file: File,
        chain: Chain,
        residue: ResidueID,
        residue_name: str | None = None,
        radius_angstrom: Annotated[float, Field(gt=0, le=50)] = 5,
        model_index: ModelIndex = 0,
    ) -> list[Neighbor]:
        """Find nearby residues and ligands by minimum heavy-atom distance in Å, across chains. Excludes water and the selected residue. Use residue_name to resolve ambiguous numbers."""
        _, model = self._load(file, model_index)
        residues = [r for r in model.get_residues() if r.id[0] != "W"]
        matches = [
            r
            for r in residues
            if r.parent.id == chain
            and site(r)["residue"] == residue
            and (residue_name is None or r.resname == residue_name)
        ]
        if len(matches) != 1:
            raise ValueError(
                f"Found {len(matches)} sites. Check chain, residue and residue_name with structure_atoms."
            )
        target = matches[0]
        heavy = [a for r in residues for a in r if a.element not in ("H", "D")]
        search = NeighborSearch(heavy)
        distances = {}
        for atom in target:
            if atom.element in ("H", "D"):
                continue
            for hit in search.search(atom.coord, radius_angstrom):
                other = hit.parent
                if other == target:
                    continue
                distances[other] = min(distances.get(other, float("inf")), float(atom - hit))
        return [
            Neighbor(**site(r), distance_angstrom=d)
            for r, d in sorted(distances.items(), key=lambda pair: pair[1])
        ]

    @tool(file="4HHB.cif", chain="A", limit=10)
    def dssp_assign(
        self, file: File, chain: Chain | None = None, offset: Offset = 0, limit: Limit = 100
    ) -> Assignments:
        """Run mkdssp on the first model. Report secondary structure, absolute and relative solvent accessibility (Sander normalization) and backbone angles. Chain filtering occurs after assignment."""
        path, model = self._load(file, 0)
        DSSP(model, str(path), dssp=mkdssp(), acc_array="Sander")
        rows = []
        for residue in model.get_residues():
            x = residue.xtra
            if "SS_DSSP" not in x or (chain is not None and residue.parent.id != chain):
                continue
            rows.append(
                Assignment(
                    **site(residue),
                    secondary_structure=x["SS_DSSP"],
                    accessible_area_angstrom2=x["EXP_DSSP_ASA"],
                    relative_accessibility=None if x["EXP_DSSP_RASA"] == "NA" else x["EXP_DSSP_RASA"],
                    phi_degrees=None if x["PHI_DSSP"] == 360 else x["PHI_DSSP"],
                    psi_degrees=None if x["PSI_DSSP"] == 360 else x["PSI_DSSP"],
                )
            )
        return Assignments(total=len(rows), assignments=rows[offset : offset + limit])
