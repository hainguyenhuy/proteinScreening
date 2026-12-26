"""A readable index of verified artifacts in a single investigation directory."""

import json
from html import escape

from .models import COMPONENTS, LAYERS


def cell(value):
    return escape(str(value)).replace("|", "&#124;").replace("\n", " ").replace("[", "&#91;")


def action_label(row):
    name = row["action"]
    if name == "tool":
        result = row.get("error", {}).get("message") or ", ".join(row["ids"]) or "no observations"
        status = "cached " if row.get("cached") else ""
        return f"{row['tool']} → {status}{result}"
    if name == "plan":
        return row["goal"]
    if name == "load_skill":
        return "Load " + row["path"]
    if name == "graph":
        return "Build graph with " + " / ".join(", ".join(row[k]) or "empty" for k in LAYERS)
    if name == "deliver":
        return "Deliver " + str(len(row["output"]["hypotheses"])) + " hypotheses"
    return name.replace("_", " ")


def write_record(directory, result):
    def read(name):
        return json.loads((directory / name).read_text())

    text = [
        f"# Investigation of {cell(result['accession'] or 'an unmapped sequence')}",
        "",
        f"The [reviewers' experience file](experience.json) covers {result['experience_count']} earlier tasks.",
        "The tables pair the recorded actions with the model verdicts. A verdict can be wrong.",
        "Use the linked JSON files for complete arguments, descriptions and claims.",
        "",
    ]
    for info in result["rounds"]:
        t = info["round"]
        r = read(f"round-{t}.json")
        g = read(f"graph-{t}.json")
        links_to_files = []
        if (directory / f"H{t}").is_dir():
            links_to_files = [
                (
                    f"[Explorer files](H{t}/) · [Reviewer experience](round-{t}/context/library/experience.json) · "
                    f"[Adopted changes](round-{t}/adopted.diff) · [Next files](H{t + 1}/)"
                ),
                "",
            ]
        text.extend(
            [
                f"## Round {t}",
                "",
                (
                    f"[Starting harness](H{t}.json) · [Explorer graph](explorer-graph-{t}.json) · "
                    f"[Actions and reviews](round-{t}.json) · [Cumulative graph](graph-{t}.json) · "
                    f"[Next harness](H{t + 1}.json)"
                ),
                "",
                *links_to_files,
                (
                    f"The cumulative graph holds {len(g['layers']['molecular'])} molecular, "
                    f"{len(g['layers']['relational'])} relational and {len(g['layers']['conditional'])} conditional observations."
                ),
                "",
                "| ID | Actor | Action or result | Agent Domain Reviewer | Bio Domain Reviewer | Chair |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for key, row in r["actions"].items():
            values = [
                key,
                row["actor"],
                action_label(row),
                r["reviews"]["agent"]["checks"][key],
                r["reviews"]["bio"]["checks"][key],
                r["chair"]["checks"][key],
            ]
            text.append("| " + " | ".join(map(cell, values)) + " |")
        if links_to_files and r["candidates"]:
            text.extend(
                [
                    "",
                    "### Proposed file changes",
                    "",
                    "| Proposal | File | Chair selection |",
                    "| --- | --- | --- |",
                ]
            )
            for name, edit in r["candidates"].items():
                rel = f"round-{t}/context/pool/{name}"
                change = cell(edit["operation"] + " " + edit.get("path", ""))
                if name.isalnum() and (directory / rel / "changes.diff").is_file():
                    proposal = f"[{name}]({rel}/changes.diff) · [files]({rel}/harness/)"
                    selected = name in r["chair"]["composition"].get(edit["component"], [])
                    state = "Selected" if selected else "Skipped"
                else:
                    proposal, state = cell(name), "Invalid"
                text.append(f"| {proposal} | {change} | {state} |")
        text.extend(
            [
                "",
                "### Explorer harness",
                "",
                "| Component | Decision | Applied edits |",
                "| --- | --- | --- |",
            ]
        )
        for component in COMPONENTS:
            changes = [
                v["operation"] + " " + v.get("path", "") + " " + v["value"]
                for v in r["adopted"]
                if v["component"] == component
            ]
            state = "Changed" if component in info["changed"] else "Retained"
            text.append(f"| {component} | {state} | {cell(' / '.join(changes) or '—')} |")
        text.extend(["", "### Graph connections", ""])
        links = [link for link in g["links"] if link.get("author") and link["round"] == t]
        for link in links:
            text.append(
                f"- {link['from']} → {link['to']} ({link['relation']}, {link['status']}, "
                f"{link['author']}). {cell(link['basis'])}"
            )
        if not links:
            text.append("No new cross-layer links survived structural validation.")
        text.extend(["", "### Chair decision", "", cell(r["chair"]["assessment"]), ""])
    text.extend(
        ["## Frozen Chair report", "", "[Report](report.json) · [Full event log](events.jsonl)", ""]
    )
    for h in read("report.json")["hypotheses"]:
        text.append(
            f"- {cell(h['function'])} ({', '.join(h['evidence'])}). "
            f"Candidate conditions are {', '.join(h['conditions']) or 'unknown'}. "
            f"{cell(h['limitation'])}"
        )
    if "function_checks" in result:
        text.extend(
            [
                "",
                "## Post-task comparison",
                "",
                "[Feedback](feedback.json) · [Reflector assessment](reflection.json)",
                "",
                "| Reference | Function | Context |",
                "| --- | --- | --- |",
            ]
        )
        for label, v in result["function_checks"].items():
            text.append(f"| {cell(label)} | {v['function']} | {v['context']} |")
        if result["corrected_labels"]:
            text.extend(["", "The audit corrected scores that credited missing predictions."])
    (directory / "review.md").write_text("\n".join(text) + "\n", encoding="utf-8")
