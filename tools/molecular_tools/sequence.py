"""AAindex1, reviewed Swiss-Prot records and Biopython protein analysis."""

import sqlite3
import zlib
from contextlib import closing
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Annotated

from Bio import SwissProt
from Bio.SeqFeature import ExactPosition
from Bio.SeqUtils.ProtParam import ProteinAnalysis
from pydantic import Field
from typing_extensions import TypedDict

from .common import Limit, Offset, Provider, tool

AMINO_ACIDS = "ACDEFGHIKLMNPQRSTVWY"


def parse_aaindex(path: Path):
    """Read the two rows in the order specified by the paired I header."""
    indices = {}
    raw = path.read_text(encoding="utf-8")
    if not raw.rstrip().endswith("//"):
        raise ValueError("Incomplete AAindex1 file")
    for block in raw.split("\n//"):
        if not block.strip():
            continue
        fields = {}
        key = None
        for line in block.strip().splitlines():
            if line.startswith(" "):
                fields[key] += " " + line.strip()
            else:
                key = line[0]
                fields[key] = line[1:].strip()
        code = fields["H"]
        parts = fields["I"].split()
        pairs = [pair.split("/") for pair in parts[:10]]
        residues = [pair[row] for row in (0, 1) for pair in pairs]
        if sorted(residues) != list(AMINO_ACIDS) or len(parts) != 30 or code in indices:
            raise ValueError(f"Invalid AAindex1 entry {code}")
        indices[code] = {
            "index_id": code,
            "description": fields["D"],
            "reference": fields.get("R"),
            "citation": fields.get("J"),
            "values": {
                aa: None if value == "NA" else float(value) for aa, value in zip(residues, parts[10:])
            },
        }
    return indices


class Region(TypedDict):
    kind: str
    start: int | None
    end: int | None
    description: str
    uncertain: bool
    isoform: str | None


class ProteinSummary(TypedDict):
    accession: str
    entry_name: str
    reviewed: bool
    protein_name: str
    organism: str
    genes: list[str]
    length: int


class ProteinRecord(ProteinSummary):
    source: str
    release: str | None
    sequence: str
    functions: list[str]
    domains_and_motifs: list[Region]
    keywords: list[str]
    pdb_ids: list[str]


class ScaleSummary(TypedDict):
    index_id: str
    description: str


class Scale(ScaleSummary):
    values: dict[str, float | None]
    reference: str | None
    citation: str | None


class Scales(TypedDict):
    total: int
    matches: list[ScaleSummary]


class Profile(TypedDict):
    index_id: str
    scores: list[float | None]
    mean: float | None
    missing_count: int


class Properties(TypedDict):
    length: int
    counts: dict[str, int]
    fractions: dict[str, float]
    molecular_weight_da: float
    isoelectric_point: float
    gravy: float
    aromaticity: float
    instability_index: float
    ph: float
    net_charge: float


Sequence = Annotated[
    str,
    Field(
        min_length=1,
        description="One raw sequence of the 20 standard amino acids. Whitespace and case are ignored. No FASTA header.",
    ),
]
IndexID = Annotated[
    str, Field(pattern=r"^[A-Za-z]{4}[0-9]{6}$", description="AAindex1 code from aaindex_search.")
]


def clean(sequence):
    seq = "".join(sequence.split()).upper()
    if not seq or set(seq) - set(AMINO_ACIDS):
        raise ValueError(f"Expected a nonempty protein sequence using only {AMINO_ACIDS}.")
    return seq


@lru_cache(maxsize=4)
def load_scales(path, mtime):
    return parse_aaindex(path)


def region(feature):
    loc = feature.location
    return Region(
        kind=feature.type.lower(),
        start=int(loc.start) + 1 if isinstance(loc.start, int) else None,
        end=int(loc.end) if isinstance(loc.end, int) else None,
        uncertain=not all(isinstance(p, ExactPosition) for p in (loc.start, loc.end)),
        isoform=loc.ref,
        description=feature.qualifiers.get("note", ""),
    )


class SequenceTools(Provider):
    @tool(identifier="P69905")
    def swissprot_get(
        self,
        identifier: Annotated[
            str, Field(min_length=1, description="Primary accession or entry name, e.g. HBA_HUMAN.")
        ],
    ) -> ProteinRecord:
        """Read one reviewed canonical protein and its annotations offline. Domain and motif ranges are 1-based inclusive. Returns the local release."""
        db = self.data / "swissprot" / "swissprot.sqlite"
        if not db.exists():
            raise FileNotFoundError("Run python -m tools.molecular_tools.setup_data first.")
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            row = conn.execute(
                "SELECT record FROM proteins WHERE accession=?1 OR entry=?1",
                (identifier.strip().upper(),),
            ).fetchone()
            release = conn.execute("SELECT release FROM metadata").fetchone()[0]
        if row is None:
            raise LookupError(
                f"No reviewed primary accession or entry name {identifier!r} in {release}."
            )
        r = SwissProt.read(BytesIO(zlib.decompress(row[0])))
        return ProteinRecord(
            source="UniProtKB/Swiss-Prot",
            release=release,
            accession=r.accessions[0],
            entry_name=r.entry_name,
            reviewed=True,
            protein_name=r.description.split(";")[0].split("Full=")[-1].split(" {")[0],
            organism=r.organism.rstrip("."),
            genes=[g["Name"].split(" {")[0] for g in r.gene_name if "Name" in g],
            sequence=r.sequence,
            length=len(r.sequence),
            functions=[c.removeprefix("FUNCTION: ") for c in r.comments if c.startswith("FUNCTION: ")],
            domains_and_motifs=[region(f) for f in r.features if f.type in ("DOMAIN", "MOTIF")],
            keywords=r.keywords,
            pdb_ids=[ref[1] for ref in r.cross_references if ref[0] == "PDB"],
        )

    def _scales(self):
        path = self.data / "aaindex" / "aaindex1"
        return load_scales(path, path.stat().st_mtime_ns)

    @tool(query="hydropathy")
    def aaindex_search(self, query: str = "", offset: Offset = 0, limit: Limit = 20) -> Scales:
        """Find AAindex1 property codes by case-insensitive substring of code or description. An empty query lists all scales in pages."""
        matches = [
            ScaleSummary(index_id=code, description=item["description"])
            for code, item in self._scales().items()
            if query.lower() in (code + " " + item["description"]).lower()
        ]
        return Scales(total=len(matches), matches=matches[offset : offset + limit])

    @tool(index_id="KYTJ820101")
    def aaindex_get(self, index_id: IndexID) -> Scale:
        """Read a property scale, its citation and values keyed by amino acid. Published NA values are null."""
        return self._scales()[index_id.upper()]

    @tool(index_id="KYTJ820101", sequence="MVLSPADK")
    def aaindex_profile(self, index_id: IndexID, sequence: Sequence) -> Profile:
        """Apply one AAindex1 property in sequence order. Missing scores remain null and are excluded from the mean."""
        scale = self.aaindex_get(index_id)
        scores = [scale["values"][aa] for aa in clean(sequence)]
        known = [score for score in scores if score is not None]
        return Profile(
            index_id=scale["index_id"],
            scores=scores,
            mean=sum(known) / len(known) if known else None,
            missing_count=len(scores) - len(known),
        )

    @tool(sequence="MVLSPADKTNVK", ph=7.4)
    def sequence_properties(
        self, sequence: Sequence, ph: Annotated[float, Field(ge=0, le=14)] = 7.0
    ) -> Properties:
        """Calculate Biopython ProtParam descriptors, composition fractions, average mass in daltons and estimated net charge at the supplied pH."""
        seq = clean(sequence)
        analysis = ProteinAnalysis(seq)
        counts = analysis.count_amino_acids()
        return Properties(
            length=len(seq),
            counts=counts,
            fractions={k: v / len(seq) for k, v in counts.items()},
            molecular_weight_da=analysis.molecular_weight(),
            isoelectric_point=analysis.isoelectric_point(),
            gravy=analysis.gravy(),
            aromaticity=analysis.aromaticity(),
            instability_index=analysis.instability_index(),
            ph=ph,
            net_charge=analysis.charge_at_pH(ph),
        )
