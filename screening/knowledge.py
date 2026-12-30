"""Read a single induced STRING neighborhood. No unrestricted queries from agents."""

import hashlib
import math
import re
import struct
from functools import lru_cache

from .storage import Target

ASPECT = {"MF": "GO-Function", "BP": "GO-Process", "CC": "GO-Component"}
FORMAT = "moonprot-string-kg25-v1"


def digest(sequence):
    return hashlib.sha256(sequence.encode()).hexdigest()


def validate_document(row):
    """Fail closed on extra fields, including descriptions inside nested records."""
    from .context_data import valid_geometry

    def require(ok):
        if not ok:
            raise ValueError(f"Invalid node document: {row.get('_id')}")

    require(row.get("format") == FORMAT)
    if row["type"] in ASPECT.values():
        require(
            set(row) == {"_id", "type", "format"}
            and re.fullmatch(r"GO:\d{7}", row["_id"])
        )
        return
    require(
        row["type"] == "protein"
        and set(row)
        == {
            "_id",
            "type",
            "format",
            "sequence",
            "length",
            "taxon",
            "spatial_context",
            "structure",
            "cellular_context",
        }
    )
    require(
        row["length"] == len(row["sequence"])
        and re.fullmatch("[A-Z]+", row["sequence"])
    )
    require(row["taxon"] is None or type(row["taxon"]) is int)
    require(all(re.fullmatch(r"GO:\d{7}", go) for go in row["spatial_context"]))
    structure = row["structure"]
    require(set(structure) <= {"pdb_ids", "alphafold_id", "ca_geometry"})
    require(all(re.fullmatch("[0-9][A-Za-z0-9]{3}", x) for x in structure["pdb_ids"]))
    require(
        structure["alphafold_id"] is None
        or re.fullmatch("[A-Z0-9]{6,10}", structure["alphafold_id"])
    )
    if "ca_geometry" in structure:
        require(valid_geometry(structure["ca_geometry"], row["sequence"]))
    context = row["cellular_context"]
    require(
        set(context) <= {"taxon", "component_count", "hpa"}
        and context["taxon"] == row["taxon"]
        and context["component_count"] == len(row["spatial_context"])
    )
    hpa = context.get("hpa", {})
    require(set(hpa) <= {"main_locations", "cell_type_ncpm", "tissue_ntpm"})

    def safe_name(label):
        return (
            isinstance(label, str)
            and 0 < len(label) < 100
            and not re.search(
                r"(?i)\b(?:pathway|function|enzyme|activity|GO:\d+)\b", label
            )
        )

    require(all(safe_name(label) for label in hpa.get("main_locations", [])))
    for category in ("cell_type_ncpm", "tissue_ntpm"):
        require(
            all(
                safe_name(label)
                and type(value) in (int, float)
                and math.isfinite(value)
                and value >= 0
                for label, value in hpa.get(category, [])
            )
        )


def lookup(db, target=None, mid=None):
    query = {
        "format": FORMAT,
        "kind": "graph",
        "status": {"$in": ["mapped", "isolated"]},
    }
    if mid is not None:
        query["moonprot_id"] = mid
    if target:
        query["sequence_hash"] = digest(target.sequence)
        if target.accession:
            query["accession"] = target.accession
        if target.taxon:
            query["taxon"] = target.taxon
    rows = list(db.knowledge_graph.find(query))
    if not rows:
        if target and mid is None:
            from .prepare import from_sequence

            return from_sequence(target)
        raise ValueError(
            "No matching prepared graph. Check dataset coverage and target identity."
        )
    if len({r["target"] for r in rows}) > 1:
        raise ValueError("Ambiguous sequence, specify accession or MoonProt ID")
    graph = GlobalGraph(db, rows[0])
    if target and graph.document(graph.target)["sequence"] != target.sequence:
        raise ValueError("Target sequence mismatch")
    return graph


class GlobalGraph:
    def __init__(self, db, row):
        self.db = db
        self.row = row
        self.target = row["target"]
        self.members = set(row["proteins"])
        self.terms = set(row["go_nodes"])
        self.catalog = None
        if row["network"]:
            self.catalog = db.knowledge_graph.find_one({"_id": row["network"]})
            if not self.catalog:
                raise ValueError("Missing network")
        self._doc = lru_cache(128)(self._get_doc)

    def as_target(self):
        return Target(
            sequence=self.document(self.target)["sequence"],
            taxon=self.row["taxon"],
            accession=self.row["accession"],
        )

    def summary(self):
        return {
            "target": self.target,
            "status": self.row["status"],
            "counts": self.row["counts"],
            "string_version": self.row["string_version"],
            "match": self.row["match"],
            "string_sequence_exact": self.row.get("string_sequence_exact"),
            "reference_only": self.row.get("sequence_source") == "UniProt_reference",
        }

    def _get_doc(self, key):
        item = self.db.knowledge_graph.find_one({"_id": key})
        if not item:
            raise KeyError(key)
        return item

    def node(self, key):
        if key in self.members:
            return {"id": key, "type": "protein"}
        if key in self.terms:
            term = self._doc(key)
            return {"id": key, "type": ASPECT[term["aspect"]], "label": term["label"]}
        raise KeyError(key)

    def document(self, key):
        node = self.node(key)
        doc_id = self.row["target_document"] if key == self.target else key
        row = self.db.protein_documents.find_one({"_id": doc_id})
        if not row or row["type"] != node["type"]:
            raise KeyError(doc_id)
        validate_document(row)
        if key in self.terms:
            return {"id": key, "type": node["type"]}
        return dict(
            id=key,
            **{
                k: row[k]
                for k in (
                    "type",
                    "sequence",
                    "length",
                    "taxon",
                    "structure",
                    "spatial_context",
                    "cellular_context",
                )
            },
        )

    def _edge(self, protein, go):
        term = self.node(go)
        if protein == self.target and term["type"] == "GO-Function":
            raise ValueError("Target function edge is forbidden")
        return {
            "source": protein,
            "target": go,
            "type": "ProteinKG25",
            "label": term["label"],
            "aspect": term["type"],
        }

    def _edges(self, key, kind):
        if key in self.terms:
            if kind != "STRING":
                if key in self.row["target_go"]:
                    yield self._edge(self.target, key)
                if self.catalog:
                    reverse = self._get_doc(self.row["network"] + ":" + key)
                    for protein in reverse["proteins"]:
                        if protein != self.target and protein in self.members:
                            yield self._edge(protein, key)
            return
        adj = self._get_doc("adj:" + key) if self.catalog else {}
        if kind != "ProteinKG25" and self.catalog:
            for idx, score in struct.iter_unpack("<IH", adj["links"]):
                other = self.catalog["nodes"][idx]
                if other in self.members:
                    yield {
                        "source": key,
                        "target": other,
                        "type": "STRING",
                        "score": score,
                    }
        if kind != "STRING":
            for term in self.row["target_go"] if key == self.target else adj["go"]:
                yield self._edge(key, term)

    def neighbors(self, key, offset=0, limit=20, kind=None):
        from itertools import islice

        self.node(key)
        if kind not in (None, "STRING", "ProteinKG25") or offset < 0 or limit < 0:
            raise ValueError("Invalid page")
        return list(islice(self._edges(key, kind), offset, offset + limit))
