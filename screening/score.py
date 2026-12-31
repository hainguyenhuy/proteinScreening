"""Offline, post-freeze Prot2Text BERTScore for the MoonProt task manifest."""

import argparse
import csv
import json
import math
import statistics
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

from .cohort import read
from .storage import save

MODEL = "dmis-lab/biobert-large-cased-v1.1"
LOCAL = Path("data/models") / MODEL.split("/")[1]
SOURCE = "https://github.com/hadi-abdine/Prot2Text/blob/1bc9fcf7236cd7297974ed8d201545fa0491c93c/evaluate_prot2text.py#L105-L111"


def sentence(texts):
    return " ".join(" ".join(texts).split())


def extract(root, task):
    path = root / f"task-{task['task']:03d}"
    complete = read(path / "complete.json")
    target = read(path / "target.json")
    actual = read(path / "report.json")
    history = read(path / "investigation.json")
    feedback = read(path / "feedback.json")
    reviewed = complete.get("report_source") == "chair"
    if reviewed:
        final = history[-1]
        chair = final.get("final_chair") or final.get("chair_decision", {})
        grounded = actual == chair.get("prediction")
    else:
        # Archived runs may have dropped activities from the last trial.
        grounded = {(f["id"], f["activity"]) for f in actual["functions"]} <= {
            (f["id"], f["activity"]) for f in history[-1]["prediction"]["functions"]
        }
    if (
        complete["passes"] != len(history)
        or not grounded
        or task["accession"] != target["accession"]
        or task["accession"] != feedback["studies"]["protein_id"]
        or task["moonprot_id"] != feedback["studies"]["moonprot_id"]
    ):
        raise ValueError(f"Inconsistent inputs for {path.name}")
    reference = sentence(f["description"] for f in feedback["functions"])
    if not reference or any(
        not f["description"].strip() for f in feedback["functions"]
    ):
        raise ValueError(f"Missing reference for {path.name}")
    predictions = [
        sentence(f["activity"] for f in p["prediction"]["functions"]) for p in history
    ]
    constructor = "local_graph" in history[-1]
    final_graph = (
        read(path / "local_graph.json")
        if reviewed
        else history[-1]["local_graph" if constructor else "graph"]
    )
    rationale_limit, conclusion_limit = (240, 300) if constructor else (210, 240)
    adoptions = 0
    for record in history:
        decision = record.get("chair_decision", {})
        if "next_harness" in decision:
            adoptions += any(
                text != record["harness"][key]
                for key, text in decision["next_harness"].items()
                if key != "version"
            )
        else:
            adoptions += decision.get("decision") == "ADOPT"
    # Constructor versions advance even when the Chair keeps all instructions.
    changes = adoptions if constructor else (
        history[-1]["harness"]["version"] - history[0]["harness"]["version"]
    )
    with (path / "events.jsonl").open(encoding="utf-8") as trace:
        calls = [
            event for line in trace if (event := json.loads(line))["event"] == "tool"
        ]
    errors = [e["tool"] for e in calls if "error" in e["result"]]
    return {
        **task,
        "_inputs": (
            feedback["functions"],
            history[0]["prediction"]["functions"],
            actual["functions"],
        ),
        "gene": target["gene"],
        "species": target["species"],
        "function_count": len(actual["functions"]),
        "tool_events": len(calls),
        "tool_failures": len(errors),
        "failed_tools": " ".join(sorted(set(errors))),
        "activity_limit": sum(len(f["activity"]) == 220 for f in actual["functions"]),
        "rationale_limit": sum(len(f["rationale"]) == rationale_limit for f in actual["functions"]),
        "conclusion_limit": int(len(actual["conclusion"]) == conclusion_limit),
        "harness_changes": changes,
        "reference_count": len(feedback["functions"]),
        "graph_layers": len(
            {n.get("layer", n.get("type")) for n in final_graph["nodes"] if n["id"] != "target"}
        ),
        "edges": len(final_graph["edges"]),
        "adoptions": adoptions,
        "supported_pair": any(p["status"] == "supported" for p in actual["pairs"]),
        "prediction": sentence(f["activity"] for f in actual["functions"]),
        "reference": reference,
        "initial_prediction": predictions[0],
        "conclusion": actual["conclusion"],
    }


def load_scorer(model):
    from bert_score import BERTScorer

    return BERTScorer(
        model_type=str(model.resolve()),
        num_layers=24,
        device="cpu",
        batch_size=8,
        nthreads=2,
        use_fast_tokenizer=False,
        idf=False,
        rescale_with_baseline=False,
    )


def match_distinct(matrix):
    """Maximum total F1 with no prediction assigned twice. Missing matches score zero.

    The Executor returns at most six activities, so there are at most 64 states
    for each reference. Ties prefer earlier ranked predictions.
    """
    states = {0: (0.0, ())}
    for row in matrix:
        following = {}
        for mask, (total, assignments) in states.items():
            for j, value in enumerate([*row, 0.0]):
                bit = 1 << j if j < len(row) else 0
                if mask & bit:
                    continue
                key = mask | bit
                candidate = total + value
                if key not in following or candidate > following[key][0]:
                    following[key] = (candidate, (*assignments, j if bit else None))
        states = following
    return max(states.values(), key=lambda pair: pair[0])[1]


def score(scorer, rows):
    """Compute every activity/reference cell. Never select references by rank."""
    pairs = []
    by_task = {}
    for row in rows:
        refs, initial, final = row.pop("_inputs")
        groups = {}
        for phase, activities in (("initial", initial), ("final", final)):
            groups[phase] = []
            for index, ref in enumerate(refs, 1):
                block = []
                for activity in activities or [{"id": "", "activity": ""}]:
                    item = {
                        **{
                            k: row[k]
                            for k in ("task", "moonprot_id", "accession", "gene")
                        },
                        "pass": phase,
                        "reference_index": index,
                        "label": ref.get("source_label") or f"Function {index}",
                        "reference": sentence([ref["description"]]),
                        "prediction_id": activity["id"],
                        "activity": sentence([activity["activity"]]),
                    }
                    block.append(item)
                    pairs.append(item)
                groups[phase].append(block)
        by_task[row["task"]] = groups
    texts = [(p["activity"], p["reference"]) for p in pairs]
    texts.extend(
        (row[key], row["reference"])
        for row in rows
        for key in ("initial_prediction", "prediction")
    )
    unique = list(dict.fromkeys((a, b) for a, b in texts if a))
    scores = {}
    if unique:
        precision, recall, f1 = scorer.score(
            [a for a, b in unique], [b for a, b in unique], batch_size=8
        )
        for key, p, r, f in zip(unique, precision, recall, f1, strict=True):
            values = float(p), float(r), float(f)
            if not all(math.isfinite(v) for v in values):
                raise ValueError("Nonfinite BioBERT score")
            scores[key] = values
    for pair in pairs:
        pair["precision"], pair["recall"], pair["f1"] = scores.get(
            (pair["activity"], pair["reference"]), (0.0, 0.0, 0.0)
        )
    function_rows = []
    for row in rows:
        groups = by_task[row["task"]]
        details = []
        for phase, prefix in (("final", ""), ("initial", "initial_")):
            blocks = groups[phase]
            matrix = [
                [item["f1"] for item in group if item["prediction_id"]]
                for group in blocks
            ]
            assignments = match_distinct(matrix)
            for i, (group, choice) in enumerate(zip(blocks, assignments, strict=True)):
                best = max(group, key=lambda p: p["f1"])
                assigned = group[choice] if choice is not None else None
                for item in group:
                    item["best_match"] = item is best and bool(best["prediction_id"])
                    item["distinct_match"] = item is assigned
                if phase == "final":
                    details.append(
                        {
                            k: best[k]
                            for k in (
                                "task",
                                "moonprot_id",
                                "accession",
                                "gene",
                                "reference_index",
                                "label",
                                "reference",
                            )
                        }
                    )
                d = details[i]
                for key in ("prediction_id", "activity", "precision", "recall", "f1"):
                    d[prefix + key] = best[key]
                d[prefix + "distinct_id"] = (
                    assigned["prediction_id"] if assigned else ""
                )
                d[prefix + "distinct_f1"] = assigned["f1"] if assigned else 0.0
                row[f"{prefix}function_{i + 1}_f1"] = best["f1"]
            for key in ("precision", "recall", "f1", "distinct_f1"):
                row[prefix + key] = statistics.mean(d[prefix + key] for d in details)
            row[prefix + "joined_f1"] = scores.get(
                (row[prefix + "prediction"], row["reference"]), (0.0, 0.0, 0.0)
            )[2]
        for d in [*details, row]:
            d["delta_f1"] = d["f1"] - d["initial_f1"]
        function_rows.extend(details)
    return function_rows, pairs


def summary(rows, total, functions):
    def avg(key):
        return statistics.mean(r[key] for r in rows)

    return {
        "completed": len(rows),
        "planned": total,
        "status": "complete" if len(rows) == total else "partial",
        "model": MODEL,
        "layer": 24,
        "idf": False,
        "rescale_with_baseline": False,
        "reference_functions": len(functions),
        "function_means": {
            str(i): statistics.mean(
                d["f1"] for d in functions if d["reference_index"] == i
            )
            for i in sorted({d["reference_index"] for d in functions})
        },
        "function_macro_f1": statistics.mean(d["f1"] for d in functions),
        "macro_precision": avg("precision"),
        "macro_recall": avg("recall"),
        "macro_f1": avg("f1"),
        "median_f1": statistics.median(r["f1"] for r in rows),
        "initial_macro_f1": avg("initial_f1"),
        "mean_delta_f1": avg("delta_f1"),
        "distinct_macro_f1": avg("distinct_f1"),
        "initial_distinct_macro_f1": avg("initial_distinct_f1"),
        "unmatched_distinct_functions": sum(not d["distinct_id"] for d in functions),
        "joined_macro_f1": avg("joined_f1"),
        "initial_joined_macro_f1": avg("initial_joined_f1"),
        "improved": sum(r["delta_f1"] > 1e-6 for r in rows),
        "declined": sum(r["delta_f1"] < -1e-6 for r in rows),
        "unchanged": sum(abs(r["delta_f1"]) <= 1e-6 for r in rows),
        "empty_predictions": sum(not r["prediction"] for r in rows),
        "multiple_predicted_functions": sum(r["function_count"] >= 2 for r in rows),
        "predicted_supported_pairs": sum(r["supported_pair"] for r in rows),
        "all_three_layers": sum(r["graph_layers"] == 3 for r in rows),
        "adopted_revisions": sum(r["adoptions"] for r in rows),
        "harness_changes": sum(r["harness_changes"] for r in rows),
        "tool_events": sum(r["tool_events"] for r in rows),
        "tool_failures": sum(r["tool_failures"] for r in rows),
        "proteins_with_tool_failures": sum(bool(r["tool_failures"]) for r in rows),
        "predicted_activities": sum(r["function_count"] for r in rows),
        "activity_limit": sum(r["activity_limit"] for r in rows),
        "rationale_limit": sum(r["rationale_limit"] for r in rows),
        "conclusion_limit": sum(r["conclusion_limit"] for r in rows),
    }


def write_csv(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with NamedTemporaryFile(
        "w", encoding="utf-8", newline="", dir=path.parent, delete=False
    ) as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    Path(f.name).replace(path)


def publish(root, rows, total, functions, pairs):
    values = summary(rows, total, functions)
    write_csv(root / "per_protein.csv", rows)
    write_csv(root / "per_function.csv", functions)
    write_csv(root / "all_pairs.csv", pairs)
    save(root / "metrics.json", values)
    title = "Final" if len(rows) == total else "Partial"
    func_avgs = " · ".join(
        f"Function {index} **{score:.4f}**"
        for index, score in values["function_means"].items()
    )
    lines = [
        f"# {title} MoonProt report for {root.name}",
        "",
        (
            f"Granite 4.2 8B completed **{len(rows)} of {total} proteins** with "
            f"**{len(functions)} reference functions**. Mean BERTScore F1 was **{values['macro_f1']:.4f}**. "
            f"Mean precision was {values['macro_precision']:.4f} and recall was {values['macro_recall']:.4f}."
        ),
        "",
        func_avgs,
        "",
        "| Scoring method | Initial F1 | Final F1 | Change |",
        "| --- | ---: | ---: | ---: |",
    ]
    for key, label in (
        ("macro_f1", "Best activity for each function"),
        ("distinct_macro_f1", "One-to-one matching"),
        ("joined_macro_f1", "Joined descriptions"),
    ):
        first = values["initial_" + key]
        lines.append(
            f"| {label} | {first:.4f} | {values[key]:.4f} | {values[key] - first:+.4f} |"
        )
    lines.extend(
        [
            "",
            (
                f"After review, {values['improved']} proteins improved, {values['declined']} declined and "
                f"{values['unchanged']} were unchanged within 0.000001 on the per-function measure. "
                f"The final graphs covered all three layers for {values['all_three_layers']} proteins. "
                f"The Executor predicted multiple activities for {values['multiple_predicted_functions']} proteins "
                f"and returned no activity for {values['empty_predictions']}."
            ),
            "",
            "[Per-function matches](per_function.csv) · [Per-protein scores](per_protein.csv) · [Every activity and reference pair](all_pairs.csv)",
            "",
            "## Run quality",
            "",
            (
                f"The Chair adopted changes in {values['adopted_revisions']} decisions. "
                f"{values['harness_changes']} revisions changed the file contents. "
                f"Of {values['tool_events']} tool events, {values['tool_failures']} failed "
                f"across {values['proteins_with_tool_failures']} proteins. The evaluation retains these proteins."
            ),
            "",
            (
                f"Of {values['predicted_activities']} final activity descriptions, {values['activity_limit']} reached "
                f"the 220-character limit. {values['rationale_limit']} rationales and {values['conclusion_limit']} "
                "conclusions also reached their limits. Some text may end mid-sentence. "
                "Only activity descriptions enter the score."
            ),
            "",
            "## Interpretation",
            "",
            (
                "Each MoonProt function description is scored separately against every predicted activity. "
                "The highest F1 for each reference contributes equally to the protein mean. The overall score "
                "averages the protein means. A single activity can be the best match for more than one reference. "
                "The one-to-one result assigns each predicted activity at most once to maximize total F1. "
                f"It assigns zero to {values['unmatched_distinct_functions']} unmatched reference functions. "
                "The joined result compares both lists as two continuous texts."
            ),
            "",
            (
                f"The [Prot2Text evaluator]({SOURCE}) uses BioBERT-large-cased v1.1 layer 24, "
                "without IDF weighting or baseline rescaling. The matching methods here adapt that metric "
                "to MoonProt. Function numbers follow the source order. Retrieved annotations may overlap the "
                "references. Semantic similarity alone cannot establish a biological function, its conditions, "
                "or the cause of any score change."
            ),
            "",
            "## Per-protein scores",
            "",
        ]
    )
    cols = list(values["function_means"])
    lines.append(
        "| Task | MoonProt | Accession | Gene | "
        + " | ".join("Function " + c + " F1" for c in cols)
        + " | Initial mean | Final mean | One-to-one |"
    )
    lines.append("| ---: | ---: | --- | --- |" + " ---: |" * (len(cols) + 3))
    for row in rows:
        cells = " | ".join(
            f"{row['function_' + c + '_f1']:.4f}"
            if "function_" + c + "_f1" in row
            else ""
            for c in cols
        )
        lines.append(
            f"| [{row['task']}](task-{row['task']:03d}/report.json) | {row['moonprot_id']} | "
            f"{row['accession']} | {row['gene'] or ''} | {cells} | {row['initial_f1']:.4f} | "
            f"{row['f1']:.4f} | {row['distinct_f1']:.4f} |"
        )
    with NamedTemporaryFile("w", encoding="utf-8", dir=root, delete=False) as f:
        f.write("\n".join(lines) + "\n")
    Path(f.name).replace(root / "REPORT.md")
    print(
        f"{len(rows)}/{total} scored, {len(functions)} functions, F1 {values['macro_f1']:.5f}",
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--model", type=Path, default=LOCAL)
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    tasks = read(args.root / "manifest.json")
    scorer = load_scorer(args.model)
    rows, functions, pairs = [], [], []
    while True:
        ready = []
        for task in tasks[len(rows) :]:
            if not (args.root / f"task-{task['task']:03d}" / "complete.json").exists():
                break
            ready.append(extract(args.root, task))
        if ready:
            new_functions, new_pairs = score(scorer, ready)
            functions.extend(new_functions)
            pairs.extend(new_pairs)
            rows.extend(ready)
            publish(args.root, rows, len(tasks), functions, pairs)
        if len(rows) == len(tasks) or not args.watch:
            return
        time.sleep(10)


if __name__ == "__main__":
    main()
