"""Select a reproducible MoonProt cohort and keep reviewer-only data separate."""

import json
from pathlib import Path

from .storage import database, feedback_for, save, target_for
from .studies import ROOT


def snapshot(db, directory, limit):
    seen_accessions, seen_sequences, tasks = set(), set(), []
    cursor = db.moonprot.find(
        {"mapping_status": "resolved", "functions.0": {"$exists": True}},
        {"moonprot_id": 1},
    ).sort("moonprot_id", 1)
    for row in cursor:
        mid = row["moonprot_id"]
        try:
            target = target_for(db, mid)
            if target.accession in seen_accessions or target.sequence in seen_sequences:
                continue
            feedback = feedback_for(db, mid, target.accession, ROOT)
        except (ValueError, FileNotFoundError):
            continue
        if not all((f.get("description") or "").strip() for f in feedback["functions"]):
            continue
        if not (feedback["studies"]["papers"] or feedback["studies"]["citations"]):
            continue
        seen_accessions.add(target.accession)
        seen_sequences.add(target.sequence)
        tasks.append(
            {"task": len(tasks) + 1, "moonprot_id": mid, "accession": target.accession}
        )
        save(directory / "targets" / f"{mid}.json", target.model_dump())
        save(directory / "feedback" / f"{mid}.json", feedback)
        if len(tasks) == limit:
            break
    if len(tasks) != limit:
        raise ValueError(f"Found only {len(tasks)} eligible proteins")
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
