"""Sequence-derived domain, disorder and structure-coverage evidence.

Every value here is computed from the sequence or measured on a structure. The sources also
carry curated function text (InterPro GO terms and descriptions, MobiDB's UniProt-derived fields),
so each tool names the fields it keeps and drops everything else.
"""

import time
from typing import Literal

from typing_extensions import TypedDict

from .common import Accession, Limit, Offset, Provider, tool

INTERPRO = "https://www.ebi.ac.uk/interpro/api/entry/interpro/protein/uniprot"
MOBIDB = "https://mobidb.org/api/download"
PDBE = "https://www.ebi.ac.uk/pdbe/api/mappings/best_structures"
# A stretch no InterPro entry covers is reported when it is at least this long.
GAP = 40
# Shorter predicted regions are single-residue noise in MobiDB.
SHORT = 5


class Domain(TypedDict):
    kind: str
    interpro_id: str | None
    signatures: list[str]
    start: int
    end: int
    segments: list[str]


class Region(TypedDict):
    kind: Literal[
        "disordered",
        "linear_interaction_peptide",
        "low_complexity",
        "low_confidence_structure",
    ]
    start: int
    end: int
    length: int
    predictor: str


class Structure(TypedDict):
    pdb_id: str
    chains: list[str]
    method: str
    resolution_angstrom: float | None
    uniprot_start: int
    uniprot_end: int
    coverage: float


def spans(regions):
    """Join overlapping or touching [start, end] pairs."""
    merged = []
    for start, end in sorted(regions):
        if merged and start <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def runs(values, test):
    """Return 1-based [start, end] stretches where test(value) holds."""
    out, begin = [], None
    for position, value in enumerate(values, 1):
        if test(value) and begin is None:
            begin = position
        elif not test(value) and begin is not None:
            out.append([begin, position - 1])
            begin = None
    if begin is not None:
        out.append([begin, len(values)])
    return out


class AnnotationTools(Provider):
    def _json(self, url, *, none_if_missing=False, **params):
        """Return the JSON body. InterPro answers 204 and PDBe 404 when a protein has no data."""
        for attempt in range(3):
            response = self.session.get(url, params=params or None, timeout=(10, 90))
            # InterPro sometimes times out on its own side. The shared session does not retry 408.
            if response.status_code != 408 or attempt == 2:
                break
            time.sleep(2 * (attempt + 1))
        if none_if_missing and response.status_code == 404:
            return None
        response.raise_for_status()
        return (
            response.json()
            if response.status_code != 204 and response.content
            else None
        )

    @tool(accession="P30041", limit=12)
    def interpro_domains(
        self, accession: Accession, offset: Offset = 0, limit: Limit = 25
    ) -> list[Domain]:
        """List InterPro domains, families, repeats and sites on the sequence, with their member-database signatures and residue ranges, plus every stretch of 40 or more residues that no entry covers. Computed from the sequence. Entry names, GO terms and descriptions are not returned, because a family name states the function. Coordinates are 1-based inclusive. An empty list means InterPro has no entry for this protein."""
        # A page of 200 makes InterPro answer 408 for some proteins, so read pages of 50.
        page = self._json(
            f"{INTERPRO}/{accession.upper()}", none_if_missing=True, page_size=50
        )
        results = []
        for _ in range(20):
            results += (page or {}).get("results", [])
            if not (page or {}).get("next"):
                break
            page = self._json(page["next"])
        rows, covered, length = [], [], 0
        for item in results:
            meta, protein = item["metadata"], item["proteins"][0]
            length = protein["protein_length"]
            signatures = [
                f"{db}:{ac}"
                for db, members in (meta.get("member_databases") or {}).items()
                for ac in members
            ]
            segments = [
                [f["start"], f["end"]]
                for location in protein["entry_protein_locations"]
                for f in location["fragments"]
            ]
            covered += segments
            rows.append(
                Domain(
                    kind=meta["type"],
                    interpro_id=meta["accession"],
                    signatures=sorted(signatures),
                    start=min(s for s, _ in segments),
                    end=max(e for _, e in segments),
                    segments=[f"{s}-{e}" for s, e in spans(segments)],
                )
            )
        previous = 0
        for start, end in [*spans(covered), [length + 1, length + 1]] if length else []:
            if start - previous - 1 >= GAP:
                rows.append(
                    Domain(
                        kind="not_covered",
                        interpro_id=None,
                        signatures=[],
                        start=previous + 1,
                        end=start - 1,
                        segments=[f"{previous + 1}-{start - 1}"],
                    )
                )
            previous = end
        rows.sort(key=lambda row: (row["start"], row["end"]))
        return rows[offset : offset + limit]

    @tool(accession="P03069", limit=12)
    def disorder_regions(
        self, accession: Accession, offset: Offset = 0, limit: Limit = 25
    ) -> list[Region]:
        """List predicted intrinsically disordered regions, predicted linear interaction peptides, low-complexity stretches and AlphaFold low-confidence (pLDDT below 50) stretches of at least 5 residues. These are MobiDB predictions from the sequence. Its curated experimental, localization and processing fields are not returned. Coordinates are 1-based inclusive."""
        data = self._json(MOBIDB, acc=accession.upper(), format="json") or {}

        def regions(*names):
            for name in names:
                if data.get("prediction-" + name, {}).get("regions") is not None:
                    return name, data["prediction-" + name]["regions"]
            return None, []

        found = []
        for kind, names in (
            (
                "disordered",
                ("disorder-priority", "disorder-th_50", "disorder-mobidb_lite"),
            ),
            ("linear_interaction_peptide", ("lip-priority", "lip-anchor")),
            ("low_complexity", ("low_complexity-merge", "low_complexity-seg")),
        ):
            predictor, spans_ = regions(*names)
            found += [(kind, s, e, predictor) for s, e in spans_]
        scores = data.get("prediction-plddt-alphafold", {}).get("scores") or []
        found += [
            ("low_confidence_structure", s, e, "AlphaFold pLDDT below 50")
            for s, e in runs(scores, lambda v: v < 0.5)
        ]
        rows = [
            Region(kind=k, start=s, end=e, length=e - s + 1, predictor=p)
            for k, s, e, p in sorted(found, key=lambda r: (r[1], r[2]))
            if e - s + 1 >= SHORT
        ]
        return rows[offset : offset + limit]

    @tool(accession="P30041", limit=10)
    def pdb_structures(
        self, accession: Accession, offset: Offset = 0, limit: Limit = 25
    ) -> list[Structure]:
        """List experimental PDB structures that cover this protein, best first, with the chains, method, resolution and the covered residue range. The mapping comes from SIFTS. Use a returned pdb_id with pdb_download. An empty list means no experimental structure is mapped."""
        data = self._json(f"{PDBE}/{accession.upper()}", none_if_missing=True) or {}
        grouped = {}
        for row in next(iter(data.values()), []):
            entry = grouped.setdefault(
                row["pdb_id"].upper(),
                Structure(
                    pdb_id=row["pdb_id"].upper(),
                    chains=[],
                    method=row["experimental_method"],
                    resolution_angstrom=row.get("resolution"),
                    uniprot_start=row["unp_start"],
                    uniprot_end=row["unp_end"],
                    coverage=row["coverage"],
                ),
            )
            if row["chain_id"] not in entry["chains"]:
                entry["chains"].append(row["chain_id"])
        return list(grouped.values())[offset : offset + limit]
