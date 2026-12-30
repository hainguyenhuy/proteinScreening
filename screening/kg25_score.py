"""Score completed MoonProt predictions against held-out ProteinKG25 molecular functions."""

import argparse
import csv
import io
import re
from collections import defaultdict
from html import escape
from pathlib import Path
from statistics import mean
from tempfile import NamedTemporaryFile

from .cohort import read
from .proteinkg import ProteinKG
from .storage import save


def normalize(text):
    return " ".join(text.casefold().replace("_", " ").split()).rstrip(".").strip()


class Vocabulary:
    """Resolve predictions without consulting which terms belong to the target."""

    def __init__(self, terms):
        self.terms = terms
        self.labels = defaultdict(set)
        for go, label in terms.items():
            self.labels[normalize(label)].add(go)

    def resolve(self, text):
        key = normalize(text)
        if key.upper() in self.terms:
            return key.upper()
        # A supplied label and ID must agree. Never extract IDs from arbitrary prose.
        pair = re.fullmatch(r"(.+?)\s*\((go:[0-9]{7})\)", key)
        if pair:
            label, go = pair.groups()
            if go.upper() in self.labels.get(label, ()):
                return go.upper()
            return None
        matches = self.labels.get(key, ())
        return next(iter(matches)) if len(matches) == 1 else None


def compare(activities, references, vocab):
    """Each distinct unmatched activity contributes one false positive."""
    resolved = [vocab.resolve(text) for text in activities]
    predicted = {go for go in resolved if go}
    unknown = {normalize(text) for text, go in zip(activities, resolved) if not go}
    matched = sorted(predicted.intersection(references))
    count = len(predicted) + len(unknown)
    hits = len(matched)
    recall = hits / len(references) if references else None
    return {
        "predicted_functions": activities,
        "predicted_go_ids": resolved,
        "kg25_functions": references,
        "matched_go_ids": matched,
        "prediction_count": count,
        "unmapped_count": len(unknown),
        "kg25_accuracy": hits / (len(references) + count - hits)
        if references
        else None,
        "precision": hits / max(count, 1) if references else None,
        "relaxed_kg25_accuracy": recall,
        "recall": recall,
    }


def evaluate(folder, task, kg, vocab):
    """Only the final, completed report can enter the comparison."""
    if not read(folder / "complete.json")["feedback"]:
        raise ValueError(f"No labeled observation in {folder}")
    target = read(folder / "target.json")
    feedback = read(folder / "feedback.json")
    studies = feedback["studies"]
    accession = target["accession"]
    if (
        task["accession"] != accession
        or accession != studies["protein_id"]
        or task["moonprot_id"] != studies["moonprot_id"]
    ):
        raise ValueError(f"Target and feedback disagree in {folder}")
    activities = [f["activity"] for f in read(folder / "report.json")["functions"]]
    reason = None
    references = {}
    seq = kg.sequence(accession)
    if not seq:
        reason = "Missing KG25 accession"
    elif seq != target["sequence"]:
        reason = "KG25 sequence mismatch"
    else:
        references = kg.molecular_functions(accession)
        if not references:
            reason = "No positive KG25 molecular functions"
    return {
        **task,
        "gene": target.get("gene"),
        "moonprot_functions": [f["description"] for f in feedback["functions"]],
        "unscored_reason": reason,
        **compare(activities, references, vocab),
    }


def summarize(rows, total):
    scored = [r for r in rows if r["kg25_accuracy"] is not None]
    recall = mean(r["recall"] for r in scored) if scored else None
    return {
        "planned": total,
        "completed": len(rows),
        "scored": len(scored),
        "unscored": len(rows) - len(scored),
        "abstentions": sum(not r["prediction_count"] for r in scored),
        "prediction_count": sum(r["prediction_count"] for r in scored),
        "unmapped_count": sum(r["unmapped_count"] for r in scored),
        "matched_count": sum(len(r["matched_go_ids"]) for r in scored),
        "definition": "Mean per-protein Jaccard accuracy on positive GO molecular functions",
        "relaxed_definition": "Mean fraction of actual KG25 molecular functions recovered per protein (recall)",
        "relaxed_kg25_accuracy": recall,
        "recall": recall,
        **{
            name: mean(r[name] for r in scored) if scored else None
            for name in ("kg25_accuracy", "precision")
        },
        "exact_match_rate": mean(r["kg25_accuracy"] == 1 for r in scored)
        if scored
        else None,
        "any_match_rate": mean(bool(r["matched_go_ids"]) for r in scored)
        if scored
        else None,
    }


def percent(value):
    return "N/A" if value is None else f"{value:.2%}"


def write_text(path, content):
    with NamedTemporaryFile(
        "w", dir=path.parent, encoding="utf-8", newline="", delete=False
    ) as fp:
        fp.write(content)
    Path(fp.name).replace(path)


def csv_cell(text):
    # Model output and source descriptions are untrusted spreadsheet cells.
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def listing(values, ids=(), hits=()):
    items = []
    for i, value in enumerate(values):
        css = ' class="hit"' if ids and ids[i] in hits else ""
        items.append(f"<li{css}>{escape(value)}</li>")
    return "<ol>" + "".join(items) + "</ol>" if items else "—"


def write_report(root, rows, total):
    summary = summarize(rows, total)
    save(root / "kg25_metrics.json", {**summary, "proteins": rows})
    csv_text = io.StringIO()
    writer = csv.writer(csv_text)
    writer.writerow(
        [
            "task",
            "moonprot_id",
            "accession",
            "gene",
            "predicted_functions",
            "moonprot_functions",
            "kg25_functions",
            "matched_go_ids",
            "prediction_count",
            "unmapped_count",
            "kg25_accuracy",
            "relaxed_kg25_accuracy",
            "precision",
            "recall",
            "unscored_reason",
        ]
    )
    html = [
        """<!doctype html><html lang="en"><meta charset="utf-8">
<title>MoonProt function comparison</title>
<style>
body{font:15px/1.45 system-ui;color:#173347;margin:2rem}
table{width:100%;border-collapse:collapse}td,th{padding:.8rem;vertical-align:top;text-align:left}
th{background:#153e54;color:white;position:sticky;top:0}tr:nth-child(even){background:#edf5f6}
ol{margin:0;padding-left:1.5rem}li{margin-bottom:.35rem;overflow-wrap:anywhere}
.hit{color:#006647;font-weight:650}small{display:block;color:#425b6a}
</style><h1>MoonProt function comparison</h1>""",
        (
            f"<p><b>Strict KG25 Accuracy {percent(summary['kg25_accuracy'])}</b> · "
            f"<b>Relaxed KG25 Accuracy {percent(summary['relaxed_kg25_accuracy'])}</b> · "
            f"{len(rows)} of {total} completed · {summary['scored']} scored · "
            f"{summary['abstentions']} abstentions</p>"
            f"<p>Of {summary['prediction_count']} distinct predictions across scored proteins, "
            f"{summary['matched_count']} matched and {summary['unmapped_count']} could not be "
            "mapped to a unique molecular function.</p>"
        ),
        (
            "<p>Strict accuracy divides matches by the union of predictions and references. "
            "Relaxed accuracy divides matches by the number of reference functions. "
            "Both scores are averaged across scored proteins. "
            "Green marks exact GO matches. Unmapped activities count as unmatched. "
            "MoonProt descriptions are shown separately.</p>"
        ),
        (
            "<table><thead><tr><th>MoonProt ID / accession</th><th>Predicted activities</th>"
            "<th>All MoonProt functions</th><th>ProteinKG25 molecular functions</th>"
            "<th>Strict KG25 Accuracy</th><th>Relaxed KG25 Accuracy</th></tr></thead><tbody>"
        ),
    ]

    for row in rows:
        hits = row["matched_go_ids"]
        ids = row["predicted_go_ids"]
        activities = row["predicted_functions"]
        moon = row["moonprot_functions"]
        kg25 = [f"{go} {name}" for go, name in row["kg25_functions"].items()]
        gene = row["gene"] or ""
        reason = row["unscored_reason"]
        writer.writerow(
            [
                row["task"],
                row["moonprot_id"],
                row["accession"],
                csv_cell(gene),
                csv_cell("\n".join(activities)),
                csv_cell("\n".join(moon)),
                "\n".join(kg25),
                " ".join(hits),
                row["prediction_count"],
                row["unmapped_count"],
                row["kg25_accuracy"],
                row["relaxed_kg25_accuracy"],
                row["precision"],
                row["recall"],
                reason,
            ]
        )
        html.append(
            f"<tr><td>#{row['moonprot_id']}<br><b>{escape(row['accession'])}</b>"
            f"<small>{escape(gene)}</small></td><td>{listing(activities, ids, hits)}</td>"
            f"<td>{listing(moon)}</td><td>{listing(kg25, list(row['kg25_functions']), hits)}</td>"
            f"<td>{percent(row['kg25_accuracy'])}<small>{escape(reason or '')}</small></td>"
            f"<td>{percent(row['relaxed_kg25_accuracy'])}</td></tr>"
        )
    html.append("</tbody></table></html>")
    write_text(root / "function_comparison.csv", csv_text.getvalue())
    write_text(root / "function_comparison.html", "\n".join(html))
    print(
        f"Strict KG25 Accuracy {percent(summary['kg25_accuracy'])} · "
        f"Relaxed KG25 Accuracy {percent(summary['relaxed_kg25_accuracy'])} "
        f"({summary['scored']} scored, {len(rows)}/{total} completed)",
        flush=True,
    )
    return summary


def score_run(root):
    manifest = read(root / "manifest.json")
    rows = []
    with ProteinKG() as kg:
        vocab = Vocabulary(kg.function_vocabulary())
        for task in manifest:
            folder = root / f"task-{task['task']:03d}"
            if (folder / "complete.json").exists():
                rows.append(evaluate(folder, task, kg, vocab))
    if not rows:
        raise ValueError("No completed observations to score")
    return write_report(root, rows, len(manifest))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    score_run(parser.parse_args().run)
