"""Optional measurement-only enrichments. No titles, names, GO-MF or pathway annotations."""

import argparse
import csv
import gzip
import json
import math
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from io import TextIOWrapper
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import requests
from Bio.SeqUtils import seq1
from pymongo import UpdateOne

from .knowledge import FORMAT, digest
from .source_data import ROOT, VERSION, fetch
from .storage import database, save

HPA = Path("data/hpa.zip")


def hpa():
    fetch(HPA, "https://www.proteinatlas.org/download/proteinatlas.tsv.zip")
    genes = {}
    with ZipFile(HPA) as archive, archive.open("proteinatlas.tsv") as stream:
        for r in csv.DictReader(TextIOWrapper(stream), delimiter="\t"):
            values = {}
            for field, key in [
                ("RNA tissue specific nTPM", "tissue_ntpm"),
                ("RNA single cell type specific nCPM", "cell_type_ncpm"),
            ]:
                pairs = []
                for item in r[field].split(";"):
                    name, _, val = item.rpartition(":")
                    if name and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", val.strip()):
                        pairs.append((name.strip(), float(val)))
                if pairs:
                    values[key] = sorted(pairs, key=lambda pair: -pair[1])[:5]
            locations = r["Subcellular main location"]
            if locations:
                values["main_locations"] = [x.strip() for x in locations.split(",")]
            if values:
                genes[r["Ensembl"]] = values
    result = {}
    with gzip.open(ROOT / f"9606.protein.aliases.v{VERSION}.txt.gz", "rb") as f:
        for line in f:
            if line.endswith(b"\tEnsembl_gene\n"):
                sid, g, _ = line.decode().split("\t")
                if g in genes:
                    result[sid] = genes[g]
    return result


def geometry(lines, sequence):
    """Use only exact, ordered C-alpha matches to the query in one model and chain.

    Require a 30-residue anchor (the full query for shorter proteins). Other
    blocks must match at least eight consecutive residues. Dropping short
    matches keeps unrelated fusion partners and affinity tags out of the shape.
    """
    if not sequence:
        return
    chains = defaultdict(dict)
    for line in lines:
        if line.startswith("ENDMDL"):
            break
        if (
            line.startswith("ATOM  ")
            and len(line) >= 54
            and line[12:16].strip() == "CA"
            and line[16] in " A"
        ):
            aa = seq1(line[17:20])
            xyz = [float(line[i : i + 8]) for i in (30, 38, 46)]
            chains[line[21]][line[22:27]] = (
                aa
                if aa in "ACDEFGHIKLMNPQRSTVWYOU" and all(map(math.isfinite, xyz))
                else "?",
                xyz,
            )
    best = []
    best_chain = None
    anchor = min(30, len(sequence))
    for chain, residues in chains.items():
        if len(residues) < max(anchor, len(best) + 1):
            continue
        observed = "".join(aa for aa, _ in residues.values())
        # Avoid an expensive full alignment for unrelated chains.
        if not any(
            observed[i : i + anchor] in sequence
            for i in range(len(observed) - anchor + 1)
        ):
            continue
        blocks = SequenceMatcher(
            None, sequence, observed, autojunk=False
        ).get_matching_blocks()
        if max(block.size for block in blocks) < anchor:
            continue
        points = [xyz for _, xyz in residues.values()]
        selected = [
            xyz
            for block in blocks
            if block.size >= min(8, anchor)
            for xyz in points[block.b : block.b + block.size]
        ]
        if len(selected) > len(best):
            best_chain, best = chain, selected
    if len(best) < 3:
        return
    coords = np.array(best)
    center = coords - coords.mean(0)
    return {
        "chain": best_chain,
        "ca_atoms": len(coords),
        "target_coverage": round(len(coords) / len(sequence), 6),
        "ca_radius_gyration_angstrom": round(
            float(np.sqrt((center**2).sum() / len(coords))), 2
        ),
        "ca_principal_rms_angstrom": np.round(
            np.linalg.svd(center, compute_uv=False) / np.sqrt(len(coords)), 2
        ).tolist(),
    }


PDB_ID = re.compile("[0-9][a-zA-Z0-9]{3}")


def valid_geometry(shape, sequence):
    """Whitelist fields and check the cache and stored measurements against their sequence."""
    if (
        not sequence
        or not isinstance(shape, dict)
        or set(shape)
        != {
            "pdb",
            "chain",
            "ca_atoms",
            "target_coverage",
            "ca_radius_gyration_angstrom",
            "ca_principal_rms_angstrom",
        }
    ):
        return False
    n = shape["ca_atoms"]
    axes = shape["ca_principal_rms_angstrom"]
    return (
        isinstance(shape["pdb"], str)
        and PDB_ID.fullmatch(shape["pdb"]) is not None
        and isinstance(shape["chain"], str)
        and re.fullmatch("[A-Za-z0-9 ]", shape["chain"]) is not None
        and type(n) is int
        and min(len(sequence), 30) <= n <= len(sequence)
        and type(shape["target_coverage"]) in (int, float)
        and shape["target_coverage"] == round(n / len(sequence), 6)
        and isinstance(axes, list)
        and len(axes) == 3
        and all(
            type(numeric) in (int, float) and math.isfinite(numeric) and numeric >= 0
            for numeric in [*axes, shape["ca_radius_gyration_angstrom"]]
        )
    )


def _path(sequence):
    # Legacy measurements used the entire PDB chain after a single substring match.
    return ROOT / "geometry-v2" / f"{digest(sequence)}.json"


def _cached(sequence):
    try:
        data = json.loads(_path(sequence).read_text())
    except (FileNotFoundError, ValueError):
        return
    if valid_geometry(data, sequence):
        return data


def pdb_summary(t):
    sequence = t["sequence"]
    if not sequence or not t["pdb"]:
        return
    cached = _cached(sequence)
    if cached and cached["pdb"] in t["pdb"]:
        return cached
    best = None
    for pdb in t["pdb"][:3]:
        if not PDB_ID.fullmatch(pdb):
            continue
        try:
            response = requests.get(
                f"https://files.rcsb.org/download/{pdb}.pdb.gz", timeout=20
            )
            response.raise_for_status()
            result = geometry(
                gzip.decompress(response.content).decode().splitlines(), sequence
            )
        except (ValueError, OSError, EOFError):
            continue
        if result and (not best or result["ca_atoms"] > best["ca_atoms"]):
            candidate = dict(pdb=pdb, **result)
            if valid_geometry(candidate, sequence):
                best = candidate
                if best["target_coverage"] >= 0.9:
                    break
    if best:
        save(_path(sequence), best)
    return best


def collect(targets, workers=4):
    """Download coordinates for each distinct query sequence. Persist only numeric summaries."""
    by_sequence = defaultdict(set)
    for t in targets:
        if t["sequence"] and t["pdb"]:
            by_sequence[t["sequence"]].update(t["pdb"])
    tasks = ({"sequence": seq, "pdb": sorted(ids)} for seq, ids in by_sequence.items())
    with ThreadPoolExecutor(workers) as pool:
        count = sum(bool(result) for result in pool.map(pdb_summary, tasks))
    print(
        "Cached geometry",
        count,
        "of",
        len(by_sequence),
        "distinct queries with PDB IDs",
    )


def enrich(db):
    atlas = hpa()
    updates = []
    fields = {"target": 1, "sequence_hash": 1, "target_document": 1}
    targets = list(
        db.knowledge_graph.find(
            {"kind": "graph", "format": FORMAT, "target": {"$exists": True}}, fields
        )
    )
    keys = {r[k] for r in targets for k in ("target_document", "target")}
    proteins = {"format": FORMAT, "type": "protein"}
    docs = {
        row["_id"]: row
        for row in db.protein_documents.find(
            {**proteins, "_id": {"$in": sorted(keys)}},
            {"sequence": 1, "structure": 1},
        )
    }
    handled = set()
    for r in targets:
        target = docs[r["target_document"]]
        seq = target["sequence"]
        if digest(seq) != r["sequence_hash"]:
            raise ValueError(f"Target sequence changed for {target['_id']}")
        shape = _cached(seq)
        for key in (r["target_document"], r["target"]):
            doc = docs[key]
            if key in handled or doc["sequence"] != seq:
                continue
            handled.add(key)
            where = {**proteins, "_id": key, "sequence": seq}
            structure = doc["structure"]
            if shape:
                updates.append(
                    UpdateOne(where, {"$set": {"structure.ca_geometry": shape}})
                )
            elif "ca_geometry" in structure and not valid_geometry(
                structure["ca_geometry"], seq
            ):
                # A failed refresh must not delete good data or a concurrent replacement.
                where["structure.ca_geometry"] = structure["ca_geometry"]
                updates.append(
                    UpdateOne(where, {"$unset": {"structure.ca_geometry": ""}})
                )
        if r["target"] in atlas:
            atlas[r["target_document"]] = atlas[r["target"]]
    updates.extend(
        UpdateOne({**proteins, "_id": key}, {"$set": {"cellular_context.hpa": info}})
        for key, info in atlas.items()
    )
    if updates:
        print(
            "Enrichment matches",
            db.protein_documents.bulk_write(updates, ordered=False).matched_count,
        )


if __name__ == "__main__":
    from .prepare import inputs
    from .proteinkg import ProteinKG

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--collect-only",
        action="store_true",
        help="Cache RCSB measurements without database writes",
    )
    args = parser.parse_args()
    with database() as db, ProteinKG() as kg:
        collect(inputs(db, kg))
        if not args.collect_only:
            enrich(db)
