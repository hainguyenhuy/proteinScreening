"""Select a reproducible MoonProt cohort and keep reviewer-only data separate."""

import json
from pathlib import Path

from .knowledge import lookup
from .storage import database, feedback_for, save, target_for
from .studies import ROOT, index_row


def eligible_graph(db, kg, mid, target):
    """Require an identifiable query, real STRING neighbors and scorable KG25 labels."""
    if kg.sequence(target.accession) != target.sequence:
        return False
    if not kg.molecular_functions(target.accession):
        return False
    graph = lookup(db, target=target, mid=mid)
    row = graph.row
    return (
        row["status"] == "mapped"
        and row["source_mapping"] == "resolved"
        and row["counts"]["first_hop"] > 0
        and row["counts"]["string_edges"] > 0
        and row["counts"]["protein_go_edges"] > 0
        and bool(graph.neighbors(graph.target, limit=1, kind="STRING"))
    )


def snapshot(db, directory, limit, *, kg=None):
    if limit < 1:
        raise ValueError("Choose at least one protein")
    seen_accessions, seen_sequences, tasks = set(), set(), []
    records = []
    cursor = db.moonprot.find(
        {"mapping_status": "resolved", "functions.0": {"$exists": True}},
        {
            "moonprot_id": 1,
            "mapping": 1,
            "mapping_status": 1,
            "protein_id": 1,
            "functions": 1,
            "references": 1,
        }
        if kg is not None
        else {"moonprot_id": 1},
    ).sort("moonprot_id", 1)
    for row in cursor:
        mid = row["moonprot_id"]
        try:
            target = target_for(db, mid)
            if target.accession in seen_accessions or target.sequence in seen_sequences:
                continue
            if kg is not None and not eligible_graph(db, kg, mid, target):
                continue
            if kg is not None and not (ROOT / f"{mid}.json").exists():
                # Keep the original citations when an enriched study index is unavailable.
                if row["protein_id"] != target.accession:
                    continue
                feedback = {
                    "functions": row["functions"],
                    "studies": index_row(row, None),
                }
            else:
                feedback = feedback_for(db, mid, target.accession, ROOT)
        except (ValueError, FileNotFoundError, KeyError):
            continue
        if not all((f.get("description") or "").strip() for f in feedback["functions"]):
            continue
        if kg is None and not (
            feedback["studies"]["papers"] or feedback["studies"]["citations"]
        ):
            continue
        seen_accessions.add(target.accession)
        seen_sequences.add(target.sequence)
        tasks.append(
            {"task": len(tasks) + 1, "moonprot_id": mid, "accession": target.accession}
        )
        records.append((mid, target, feedback))
        if len(tasks) == limit:
            break
    if len(tasks) != limit:
        raise ValueError(
            f"Requested {limit} proteins, found only {len(tasks)} eligible proteins"
        )
    for mid, target, feedback in records:
        save(directory / "targets" / f"{mid}.json", target.model_dump())
        save(directory / "feedback" / f"{mid}.json", feedback)
    save(directory / "manifest.json", tasks)
    print(f"Selected {len(tasks)} unique MoonProt proteins", flush=True)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--limit", type=int, default=150)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, mode=0o700, exist_ok=False)
    with database() as db:
        snapshot(db, args.directory, args.limit)
