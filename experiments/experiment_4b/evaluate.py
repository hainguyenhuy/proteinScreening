"""Evaluate already frozen answers with experiment 4's original offline scorer."""

import argparse
import csv
import json
import os
import random
from collections import Counter
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from statistics import mean

from screening import score
from screening.storage import save

from .predict import MODEL, OUT, SOURCE, prepare, read


def inputs(root):
    tasks, requests = prepare(SOURCE)
    hashes = read(root / "frozen.json")
    claims = read(root / "activities.json")
    if read(root / "manifest.json") != tasks or set(claims) != {
        str(i) for i in range(1, 18)
    }:
        raise ValueError("Cohort or annotation mismatch")
    for task in tasks:
        n = task["task"]
        name = f"task-{n:03d}"
        path = root / name
        for file in ("request.json", "response.json"):
            if sha256((path / file).read_bytes()).hexdigest() != hashes[name][file]:
                raise ValueError(f"Frozen file changed for {name}")
        if read(path / "request.json") != requests[name]:
            raise ValueError(f"Unexpected input for {name}")
        direct = read(path / "response.json")
        response = direct["response"]
        choice = response["choices"][0]
        if response["model"] != MODEL or choice["finish_reason"] != "stop":
            raise ValueError(f"Check the model and stop condition for {name}")
        plain = choice["message"]["content"].replace("**", "").replace("`", "")
        labels = claims[str(n)]
        if (
            len(labels) > 6
            or len(set(labels)) != len(labels)
            or any(not s or s not in plain or len(s) > 220 for s in labels)
        ):
            raise ValueError(f"Check verbatim spans for {name}")
        activities = [{"id": f"Q{i}", "activity": s} for i, s in enumerate(labels, 1)]
        yield task, direct, activities


def costs(task, direct):
    folder = SOURCE / f"task-{task['task']:03d}"
    with (folder / "events.jsonl").open() as f:
        events = list(map(json.loads, f))
    responses = [e for e in events if e["event"] == "response"]
    requests = [e for e in events if e["event"] == "request"]
    if (
        len(responses) != len(requests)
        or any(e["model"] != MODEL for e in [*requests, *responses])
        or json.loads(requests[0]["messages"][1]["content"])["protein"]
        != read(folder / "target.json")
    ):
        raise ValueError(f"Unexpected module trace in {folder}")
    start, end = [datetime.fromisoformat(events[i]["utc"]) for i in (0, -1)]
    result = {
        "module_calls": len(responses),
        "direct_calls": 1,
        "module_seconds": (end - start).total_seconds(),
        "direct_seconds": direct["seconds"],
    }
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        result["module_" + key] = sum(e["usage"][key] for e in responses)
        result["direct_" + key] = direct["response"]["usage"][key]
    return result


def paired_stats(diffs):
    # Descriptive paired bootstrap over proteins. The cohort includes related proteins.
    rng = random.Random(42)
    draws = sorted(mean(rng.choices(diffs, k=len(diffs))) for _ in range(10000))
    return {
        "module_minus_direct": mean(diffs),
        "module_higher": sum(x > 1e-6 for x in diffs),
        "direct_higher": sum(x < -1e-6 for x in diffs),
        "ties": sum(abs(x) <= 1e-6 for x in diffs),
        "bootstrap_95": [draws[249], draws[9749]],
    }


def compare_fields(raw, metadata, fields):
    row = {k: raw[k] for k in ("task", "moonprot_id", "accession", "gene", *metadata)}
    for field in fields:
        row["module_" + field] = raw[field]
        row["direct_" + field] = raw["initial_" + field]
    row["delta_f1"] = raw["delta_f1"]
    return row


def evaluate(root):
    # Use the two input slots of score.score for the direct and module arms.
    # Neither arm is a revision of the other. Rename them on export.
    frozen = list(inputs(root))
    rows = []
    for task, direct, activities in frozen:
        row = score.extract(SOURCE, task)
        refs, _, final = row["_inputs"]
        if len(refs) != 2:
            raise ValueError("Expected two source functions per protein")
        row["_inputs"] = (refs, activities, final)
        row["initial_prediction"] = score.sentence(a["activity"] for a in activities)
        row["direct_count"] = len(activities)
        row["costs"] = costs(task, direct)
        rows.append(row)
    scorer = score.load_scorer(score.LOCAL)
    functions, pairs = score.score(scorer, rows)
    for pair in pairs:
        pair["arm"] = {"initial": "direct", "final": "module"}[pair.pop("pass")]
    # Compare against the archived values, which were generated in a different batch.
    with (SOURCE / "per_protein.csv").open() as f:
        archived = {r["accession"]: r for r in csv.DictReader(f)}
    diffs = [
        abs(float(archived[r["accession"]][k]) - r[k])
        for r in rows
        for k in (
            "f1",
            "precision",
            "recall",
            "joined_f1",
            "distinct_f1",
            "function_1_f1",
            "function_2_f1",
        )
    ]
    if max(diffs) > 1e-5:
        raise ValueError(f"Module re-score differs by {max(diffs)}")

    proteins = []
    totals = Counter()
    for r in rows:
        p = compare_fields(
            r,
            ("species", "reference_count"),
            (
                "f1",
                "precision",
                "recall",
                "distinct_f1",
                "joined_f1",
                "function_1_f1",
                "function_2_f1",
                "prediction",
            ),
        )
        usage = {
            "module_count": r["function_count"],
            "direct_count": r["direct_count"],
            "equal_count": min(r["direct_count"], r["function_count"]),
            "module_tools": r["tool_events"],
            "module_failed_tools": r["tool_failures"],
            **r["costs"],
        }
        p.update(usage)
        totals.update(usage)
        k = p["equal_count"]
        for arm in ("module", "direct"):
            best = []
            for i in (1, 2):
                candidates = [
                    a["f1"]
                    for a in pairs
                    if a["task"] == p["task"]
                    and a["arm"] == arm
                    and a["reference_index"] == i
                ]
                best.append(max(candidates[:k], default=0))
            p[arm + "_equal_count_f1"] = mean(best)
        proteins.append(p)
    matches = [
        compare_fields(
            d,
            ("reference_index", "label", "reference"),
            (
                "prediction_id",
                "activity",
                "precision",
                "recall",
                "f1",
                "distinct_id",
                "distinct_f1",
            ),
        )
        for d in functions
    ]
    summary = {
        "proteins": len(proteins),
        "references": len(matches),
        "model": MODEL,
        "scorer": score.MODEL,
        "layer": 24,
        "idf": False,
        "rescale_with_baseline": False,
        "max_module_rescore_error": max(diffs),
        "activities_sha256": sha256(
            (root / "activities.json").read_bytes()
        ).hexdigest(),
        "totals": dict(totals),
    }
    for key in (
        "f1",
        "precision",
        "recall",
        "function_1_f1",
        "function_2_f1",
        "distinct_f1",
        "joined_f1",
        "equal_count_f1",
    ):
        summary[key] = {
            arm: mean(p[arm + "_" + key] for p in proteins)
            for arm in ("module", "direct")
        }
        summary[key].update(
            paired_stats([p["module_" + key] - p["direct_" + key] for p in proteins])
        )
    score.write_csv(root / "per_protein.csv", proteins)
    score.write_csv(root / "per_function.csv", matches)
    score.write_csv(root / "all_pairs.csv", pairs)
    save(root / "metrics.json", summary)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    os.umask(0o077)
    evaluate(parser.parse_args().out)
