"""Check how much the best-activity metric changes when reference sets are swapped."""

import argparse
import csv
import os
from pathlib import Path
from statistics import mean

from screening import score
from screening.storage import save

from .predict import OUT


def run(root):
    with (root / "all_pairs.csv").open(encoding="utf-8") as f:
        pairs = list(csv.DictReader(f))
    tasks = list(dict.fromkeys(p["accession"] for p in pairs))
    refs = {
        a: [
            next(
                p["reference"]
                for p in pairs
                if p["accession"] == a and p["reference_index"] == i
            )
            for i in ("1", "2")
        ]
        for a in tasks
    }
    arms = ("module", "direct")
    predictions = {
        (a, arm): [
            p["activity"]
            for p in pairs
            if p["accession"] == a and p["arm"] == arm and p["reference_index"] == "1"
        ]
        for a in tasks
        for arm in arms
    }
    # Encode all unique texts in one call. Keep each pair of references together.
    texts = list(
        dict.fromkeys(
            (hyp, ref)
            for seq in predictions.values()
            for hyp in seq
            for r in refs.values()
            for ref in r
        )
    )
    scorer = score.load_scorer(score.LOCAL)
    hyp, ref = zip(*texts)
    f1 = scorer.score(list(hyp), list(ref), batch_size=8)[2].tolist()
    values = dict(zip(texts, f1, strict=True))
    if (
        max(abs(values[p["activity"], p["reference"]] - float(p["f1"])) for p in pairs)
        > 1e-5
    ):
        raise ValueError("Scorer mismatch on original pairs")
    rows = []
    for a in tasks:
        for b in tasks:
            row = {
                "prediction_accession": a,
                "reference_accession": b,
                "matched": a == b,
            }
            for arm in arms:
                row[arm] = mean(
                    max(values[h, r] for h in predictions[a, arm]) for r in refs[b]
                )
            rows.append(row)
    summary = {}
    for arm in arms:
        correct = mean(r[arm] for r in rows if r["matched"])
        other = mean(r[arm] for r in rows if not r["matched"])
        summary[arm] = {
            "original": correct,
            "other_proteins": other,
            "difference": correct - other,
        }
    score.write_csv(root / "control_pairs.csv", rows)
    save(root / "control.json", summary)
    print(summary)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    run(parser.parse_args().out)
