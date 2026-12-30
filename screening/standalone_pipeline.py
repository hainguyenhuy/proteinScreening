"""One initial graph, k reviewed revisions and one post-task reflection."""

import json
import re
from pathlib import Path

from . import contracts
from .evidence import expand, records, shared_records
from .graph import Graph
from .harness import TEMPLATE, Toolbox, compile_tree, read_tree
from .harness.keyed import collections, render, revise
from .harness.workspace import Workspace, checkpoint
from .llm import Trace
from .models import Batch, Plan
from .storage import save


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def explore(chat, box, harness, graph, previous, log, steps):
    runtime = compile_tree(render(harness), box.schemas)
    view = {
        "protein": box.target.model_dump(exclude_none=True),
        "harness": harness,
        "tools": box.menu(runtime, graph),
        "previous_graph": previous,
    }
    for i in range(steps):
        context = {
            **view,
            "tool_interface": {
                "stage": "Select tool calls before graph output. Use calls for extra tools or scripts.",
                "automatic_arguments": "Target sequence, accession, identifier, symbol, taxon and protein_species are supplied by the application.",
                "goal": "Short justification for these calls. Reference the chain as target.",
            },
        }
        if i:
            context["observations"] = records(graph)
        schema = contracts.tools(box.choices(runtime, graph), harness["skills"], i == 0)
        raw = chat.structured("explorer", "ToolCalls", context, schema, log, 650)
        plan = (Plan if i == 0 else Batch).model_validate({**raw, "new_script": ""})
        log.action("explorer", "select_tools", **raw)
        for skill in plan.skills:
            log.action("explorer", "skill", key=skill, source=f"harness.skills.{skill}")
        box.run(plan, runtime, graph, log)
    observations = records(graph)
    context = {
        **view,
        "observations": observations,
        "actions": {k: v for k, v in log.actions.items() if v["actor"] == "explorer"},
        "graph_interface": "@field copies observations.field exactly. Key edges by observation ID and supply the relation, or as_recorded to preserve it. The application resolves these bindings into full edges and graph fields.",
    }
    binding = chat.structured(
        "explorer",
        "Graph",
        shared_records(context),
        contracts.graph(observations),
        log,
        1800,
    )
    result = expand(observations, binding)
    log.action("explorer", "build_graph", binding=binding, result="graph")
    return result


def execute(chat, graph, log):
    log.action(
        "executor", "read_graph", input="graph", edges=[e["id"] for e in graph["edges"]]
    )
    prediction = chat.structured(
        "executor",
        "Prediction",
        {"graph": graph},
        contracts.prediction(graph),
        log,
        2800,
        contracts.validate_prediction,
    )
    for category in ("functions", "pairs"):
        for i, item in enumerate(prediction[category]):
            log.action(
                "executor",
                "report_" + category,
                output=f"prediction.{category}[{i}]",
                **item,
            )
    log.action("executor", "conclusion", result=prediction["conclusion"])
    return prediction


def review(chat, current, history, prior, box, workspace, log, k):
    h = current["harness"]
    files = render(h)
    context = {**current, "history": history, "experience": prior}
    save(workspace.experience_file, prior)
    save(workspace.context / "harness.json", h)

    def propose(role):
        proposal = chat.structured(
            role,
            "Proposal",
            shared_records(context),
            contracts.review(context, role),
            log,
            1450,
            lambda p: revise(h, p, box.schemas),
        )
        candidate = revise(h, proposal, box.schemas)
        workspace.candidate(role, files, render(candidate))
        save(workspace.root / (role + ".json"), proposal)
        return proposal

    # Both roles receive the same immutable data in independent requests.
    agent, bio = propose("agent"), propose("bio")
    additions = {
        "agent_proposal": agent,
        "bio_proposal": bio,
        "round": {"i": log.round, "k": k},
    }
    chair_input = {**context, **additions}

    def validate(decision):
        expected = {
            role + ".1" if p["edits"] else role
            for role, p in (("agent", agent), ("bio", bio))
        }
        if {row["proposal"] for row in decision["decisions"]} != expected:
            raise ValueError(
                "Give a disposition for each of " + ", ".join(sorted(expected))
            )
        revise(h, decision, box.schemas)

    chair = chat.structured(
        "chair",
        "Decision",
        shared_records(chair_input),
        contracts.review(chair_input, "chair"),
        log,
        2000,
        validate,
    )
    updated = revise(h, chair, box.schemas)
    save(workspace.root / "chair.json", chair)
    workspace.adopt(files, render(updated), box.schemas)
    log("adopt", decision=chair, version=updated["version"])
    current.update(**additions, chair_decision=chair, adopted_harness=updated)
    return updated


def studies_view(feedback):
    studies = feedback["studies"]
    return {
        "papers": [
            {
                field: p.get(field)
                for field in ("pmid", "doi", "source", "title", "abstractText")
            }
            for p in studies["papers"]
        ],
        "citations": studies["citations"],
    }


def update_experience(previous, changes, target, feedback, reference):
    """Expand inherited entries and screen updates for task-specific text."""
    entries = {e["id"]: e for e in previous["entries"]}
    seen = set()
    changed = False
    protected = [f["description"] for f in feedback["functions"]]
    protected += [s.get("abstractText") or "" for s in feedback["studies"]["papers"]]

    def phrases(text, n):
        words = re.findall(r"\w+", text.lower())
        return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}

    copied = set().union(*(phrases(text, 5) for text in protected))
    for entry in changes["entries"]:
        key = entry["id"]
        if key in seen:
            raise ValueError("Duplicate lesson ID")
        seen.add(key)
        body = " ".join(
            entry[field] for field in ("trigger", "lesson", "check", "exception")
        )
        if any(
            s and re.search(r"(?<!\w)" + re.escape(s) + r"(?!\w)", body, re.IGNORECASE)
            for s in (target.accession, target.gene, target.sequence)
        ) or (
            phrases(body, 5) & copied
            or re.search(r"\b(?:PMID:?\s*\d+|[ECSNF]\d+|R\d+A\d+)\b", body)
        ):
            raise ValueError(
                "Remove case-specific identifiers, local IDs and study text from reusable lessons"
            )
        old = entries.get(key)
        if old and old["domain"] != entry["domain"]:
            raise ValueError("Keep the previous lesson domain or use a new ID")
        if not old and entry["status"] != "active":
            raise ValueError("Only an existing lesson can be retired")
        # Re-affirming an unchanged lesson adds a supporting reference but is not a new version.
        # Only a substantive edit advances the version, so confidence tracks lessons, not tasks.
        def core(e):
            return {k: v for k, v in e.items() if k != "evidence_refs"}

        if old is None or core(old) != core(entry):
            changed = True
        refs = old["evidence_refs"] if old else []
        entries[key] = {
            **entry,
            "evidence_refs": list(dict.fromkeys([*refs, reference]))[-8:],
        }
    result = list(entries.values())
    return {
        "version": previous["version"] + int(changed),
        "entries": result,
    }


def publish_experience(prior, changes, target, feedback, reference, log=None):
    """Keep rejected material in the private audit, never in the next task."""
    accepted = []
    for entry in changes["entries"]:
        try:
            update_experience(
                prior, {"entries": [*accepted, entry]}, target, feedback, reference
            )
        except ValueError as exc:
            if log:
                log("lesson_withheld", identifier=entry["id"], reason=str(exc))
        else:
            accepted.append(entry)
    return update_experience(prior, {"entries": accepted}, target, feedback, reference)


def reflect(chat, target, history, report, prior, feedback, reference, log):
    context = {
        "investigation": shared_records(history),
        "final_prediction": report,
        "studies": studies_view(feedback),
        "ground_truth": feedback["functions"],
        "experience": prior,
        "file_interface": {
            "reference": reference,
            "entries": "The application copies unchanged entries and earlier evidence_refs. Encode only changed or new entries. An empty array with the existing version preserves the entire file.",
            "new_ids": contracts.next_ids(prior),
            "format": "One short complete clause per text field. Local record IDs, case identifiers and copied study text cannot be saved. Use only the supplied opaque reference in evidence_refs.",
        },
    }

    changes = chat.structured(
        "reflector",
        "Experience",
        context,
        contracts.reflection(prior, reference),
        log,
        1500,
    )
    return publish_experience(prior, changes, target, feedback, reference, log)


def finalize(chat, graph, prediction, prior, log):
    """Loop 1 ends with the Chair, not the Executor. The Chair issues the final report from the
    last graph: it keeps, qualifies or drops each proposed function and weakens overstated
    support, but adds nothing the Executor did not already support (README: the Chair reports)."""
    schema = contracts.final_report(prediction)
    context = {"graph": graph, "prediction": prediction, "experience": prior}
    decision = chat.structured("chair", "FinalReport", context, schema, log, 1200)
    return contracts.apply_final_report(prediction, decision)


def investigate(
    target,
    registry,
    chat,
    directory,
    library,
    rounds=2,
    feedback=None,
    steps=1,
    harness_dir=TEMPLATE,
    reference=None,
):
    directory = Path(directory)
    if rounds < 0 or steps < 1:
        raise ValueError("Invalid review or tool batch count")
    directory.mkdir(parents=True, exist_ok=False)
    box = Toolbox(registry, target)
    graph = Graph(target)
    log = Trace(directory / "events.jsonl")
    files = read_tree(harness_dir)
    h = collections(files)
    checkpoint(directory, 1, files, box.schemas)
    prior = read(library) if library.exists() else {"version": 0, "entries": []}
    if not isinstance(prior, dict) or set(prior) != {"version", "entries"}:
        raise ValueError("Choose a versioned Experience JSON file for this protocol")
    save(directory / "experience.json", prior)
    save(directory / "target.json", target.model_dump())
    previous = None
    history = []
    for index in range(1, rounds + 2):
        log.round = index
        log.actions = {}
        workspace = Workspace(directory, index)
        save(workspace.root / "harness.json", h)
        previous = explore(chat, box, h, graph, previous, log, steps)
        save(workspace.root / "graph.json", previous)
        prediction = execute(chat, previous, log)
        save(workspace.root / "prediction.json", prediction)
        traces = {
            r + "_trace": {k: v for k, v in log.actions.items() if v["actor"] == r}
            for r in ("explorer", "executor")
        }
        current = {"harness": h, **traces, "graph": previous, "prediction": prediction}
        save(workspace.root / "trajectories.json", traces)
        if index <= rounds:
            h = review(chat, current, history, prior, box, workspace, log, rounds)
        history.append(current)
        save(directory / "investigation.json", history)
    report = finalize(chat, previous, prediction, prior, log)
    save(directory / "report.json", report)
    log("report_final", report=report)
    if feedback:
        released = feedback()
        save(directory / "feedback.json", released)
        log("feedback_released")
        experience = reflect(
            chat,
            target,
            history,
            report,
            prior,
            released,
            reference or directory.name,
            log,
        )
        save(directory / "experience_after.json", experience)
        save(library, experience)
        log("experience_saved", version=experience["version"])
    save(
        directory / "complete.json",
        {"passes": len(history), "revisions": rounds, "feedback": bool(feedback)},
    )
    return report
