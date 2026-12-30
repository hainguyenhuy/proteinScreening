"""Check actual MongoDB graphs, masks and document coverage without calling a model."""

import argparse
import re
from collections import Counter, defaultdict
from itertools import chain
from pathlib import Path

import numpy as np

from .knowledge import ASPECT, FORMAT, GlobalGraph, digest, validate_document
from .prepare import (
    LINK,
    annotations,
    current,
    files,
    inputs,
    load_species,
    network,
    packed,
)
from .proteinkg import ProteinKG
from .storage import database, save


def require(condition, key):
    if not condition:
        raise ValueError(f"Corrupt dataset: {key}")


def audit_documents(db, terms):
    ids = set()
    counters = Counter()
    for row in db.protein_documents.find({"format": FORMAT}):
        key = row["_id"]
        ids.add(key)
        validate_document(row)
        if row["type"] != "protein":
            require(ASPECT[terms[key]] == row["type"], key)
            counters["go"] += 1
            continue
        require(all(terms[g] == "CC" for g in row["spatial_context"]), key)
        cc = row["cellular_context"]
        counters["proteins"] += 1
        counters["structure_reference"] += bool(
            row["structure"]["pdb_ids"] or row["structure"]["alphafold_id"]
        )
        counters["ca_geometry"] += "ca_geometry" in row["structure"]
        counters["hpa"] += "hpa" in cc
        counters["components"] += bool(row["spatial_context"])
    return ids, counters


def verify_reverse(graphs, net, go, rows):
    expected = defaultdict(list)
    for sid, terms in sorted(go.items()):
        for term in terms:
            expected[term].append(sid)
    for row in rows:
        for term in row["target_go"]:
            expected.setdefault(term, [])
    prefix = net + ":"
    for rev in graphs.find({"_id": {"$regex": "^" + re.escape(prefix) + "GO:"}}):
        term = rev["_id"][len(prefix) :]
        require(rev["proteins"] == expected.pop(term, []), rev["_id"])
    require(not expected, net + " missing reverse edges")


def edge_count(adjacency, nodes, members):
    # All edges are present in both directions. Count a dense induced subgraph
    # via its complement to avoid looping over every internal edge for every target.
    selected = np.fromiter(
        (name in members for name in nodes), dtype=bool, count=len(nodes)
    )
    if len(members) * 2 <= len(adjacency):
        internal = sum(np.count_nonzero(selected[adjacency[key]]) for key in members)
    else:
        directed = sum(len(adjacency[key]) for key in members)
        outside = set(adjacency) - members
        internal = directed - sum(
            np.count_nonzero(selected[adjacency[k]]) for k in outside
        )
        # Exclude links to proteins outside the union of all stored neighborhoods.
        if len(nodes) != len(adjacency):
            represented = np.fromiter(
                (name in adjacency for name in nodes), dtype=bool, count=len(nodes)
            )
            internal -= sum(
                len(adjacency[k]) - np.count_nonzero(represented[adjacency[k]])
                for k in members
            )
    return internal // 2


def verify(db, kg, sources=False):
    graphs = db.knowledge_graph
    labels = {
        go: (aspect, label)
        for go, aspect, label in kg.db.execute("SELECT go,aspect,label FROM term")
    }
    terms = {}
    for item in graphs.find({"format": FORMAT, "kind": "term"}):
        require(labels[item["_id"]] == (item["aspect"], item["label"]), item["_id"])
        terms[item["_id"]] = item["aspect"]
    docs, measurements = audit_documents(db, terms)
    print("Document audit", measurements, flush=True)
    source_rows = {t["mid"]: t for t in inputs(db, kg)}
    mids = set(db.moonprot.distinct("moonprot_id"))
    groups = defaultdict(list)
    coverage = {}
    for row in graphs.find({"kind": "graph", "format": FORMAT}):
        mid = row["moonprot_id"]
        mids.remove(mid)
        require(current(source_rows[mid], row), mid)
        coverage[mid] = {
            k: v
            for k, v in row.items()
            if k
            in (
                "status",
                "counts",
                "match",
                "sequence_source",
                "reason",
                "string_sequence_exact",
                "source_mapping",
                "identity_evidence",
                "accession",
                "taxon",
            )
        }
        if row["status"] == "unresolved":
            require(row["reason"] == "missing_sequence", mid)
            continue
        groups[row["network"]].append(row)
    for net, rows in groups.items():
        nodes = []
        adjacency = {}
        go = {}
        if net:
            nodes = graphs.find_one({"_id": net})["nodes"]
            prefix = net.split(":")[-1]
            if sources:
                fasta, aliases, links_path = files(prefix)
                sequences, accessions, _ = load_species(fasta, aliases)
                require(nodes == sorted(sequences), net)
                table = network(links_path, nodes)
            node_index = {sid: i for i, sid in enumerate(nodes)}
            for item in graphs.find({"_id": {"$regex": r"^adj:" + prefix + r"\."}}):
                sid = item["_id"][4:]
                links = np.frombuffer(item["links"], dtype=LINK)
                require(
                    (links["score"] <= 1000).all()
                    and (links["node"] < len(nodes)).all(),
                    sid,
                )
                if sources:
                    require(
                        item["go"] == annotations(kg, accessions[sid], {}),
                        sid + " annotations",
                    )
                    require(packed(table, node_index[sid]) == item["links"], sid)
                adjacency[sid] = links["node"]
                go[sid] = item["go"]
                require(sid in docs, sid)
            verify_reverse(graphs, net, go, rows)
            if sources:
                del table
        for row in rows:
            root = row["target"]
            graph = GlobalGraph(db, row)
            target_doc = graph.document(root)
            seq = target_doc["sequence"]
            require(
                set(target_doc["spatial_context"])
                == {g for g in row["target_go"] if terms[g] == "CC"},
                root,
            )
            if net and sources:
                require((sequences[root] == seq) == row["string_sequence_exact"], root)
            require(digest(seq) == row["sequence_hash"], root)
            require(all(terms[x] != "MF" for x in row["target_go"]), root)
            if row["accession"]:
                expected = {
                    g for g, aspect, _ in kg.terms(row["accession"]) if aspect != "MF"
                }
                require(expected == set(row["target_go"]), root)
            if net:
                one = adjacency[root]
                ids = {nodes[i] for i in one} | {root}
                for i in one:
                    ids.update(nodes[j] for j in adjacency[nodes[i]])
                require(
                    edge_count(adjacency, nodes, ids) == row["counts"]["string_edges"],
                    root,
                )
                require(
                    ids == graph.members
                    and ids <= docs
                    and len(one) == row["counts"]["first_hop"],
                    root,
                )
            else:
                require(graph.members == {root}, root)
            term_lists = [row["target_go"]] + [go[x] for x in graph.members - {root}]
            require(
                set(chain.from_iterable(term_lists)) == graph.terms
                and graph.terms <= docs,
                root,
            )
            require(
                sum(map(len, term_lists)) == row["counts"]["protein_go_edges"], root
            )
            require(
                len(graph.terms) == row["counts"]["go_nodes"]
                and len(graph.members) == row["counts"]["proteins"],
                root,
            )
        print("Verified", net, len(rows), flush=True)
    return {
        "counts": dict(Counter(v["status"] for v in coverage.values())),
        "documents": dict(measurements),
        "mapped_sequence_exact": sum(
            v.get("string_sequence_exact", False) for v in coverage.values()
        ),
        "by_source": dict(
            Counter(v.get("sequence_source") or "missing" for v in coverage.values())
        ),
        "reference_only": sum(
            v.get("sequence_source") == "UniProt_reference" for v in coverage.values()
        ),
        "pending": sorted(mids),
        "records": dict(sorted(coverage.items())),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("data/coverage.json"))
    parser.add_argument(
        "--sources",
        action="store_true",
        help="Compare every stored score and adjacency with the raw STRING files",
    )
    args = parser.parse_args()
    with database() as db, ProteinKG() as kg:
        report = verify(db, kg, args.sources)
        report["verified_raw_links"] = args.sources
        save(args.out, report)
        print(report["counts"], report["documents"], len(report["pending"]), "pending")
        if report["pending"]:
            raise SystemExit(1)
