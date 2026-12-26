"""Sequential protein investigations with an explicit, frozen prediction boundary."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import legacy_prompts as prompts
from .graph import DESCRIBERS, Graph
from .harness import TEMPLATE, Toolbox, apply, compile_tree, read_tree
from .harness.tree import targeted
from .harness.workspace import Workspace, checkpoint, explorer_view
from .llm import Trace
from .models import (
    COMPONENTS,
    LAYERS,
    Batch,
    Edit,
    GraphPlan,
    Plan,
    Prediction,
    Reflection,
    checked_comparison,
)
from .legacy_review import prepare, review
from .storage import compact, save


def screen_lesson(entry, functions=()):
    """Keep task-specific text in the trace. Check older libraries without reopening feedback."""

    def phrases(text):
        words = re.findall(r"[^\W_]+", text.casefold())
        return set(zip(words, words[1:], words[2:], words[3:]))

    copied = set()
    for label in functions:
        copied.update(phrases(label.get("description") or ""))
    identifiers = [
        entry.get("accession"),
        entry.get("gene"),
        entry.get("sequence"),
        *entry.get("studies_used", []),
    ]

    def specific(text):
        # Local observation IDs, accession-like symbols and named factors are poor cross-task cues.
        if re.search(r"\b(?:E\d+|R\d+A\d+|[A-Z]{2,}\d+[A-Z\d]*|[A-Z]{2,}-[a-z]+[A-Z]\w*)\b", text):
            return True
        return bool(phrases(text) & copied) or any(
            s and re.search(r"(?<!\w)" + re.escape(str(s)) + r"(?!\w)", text, re.IGNORECASE)
            for s in identifiers
        )

    checked = dict(entry)
    for key in ("cue", "insight"):
        if specific(entry.get(key, "")):
            checked[key] = ""
    if (
        not checked["cue"]
        or specific(entry["reusable"]["value"])
        or specific(entry["reusable"].get("path", ""))
    ):
        checked["reusable"] = Edit(component="keep", value="").model_dump()
    return checked


def prior_entries(library, target):
    if not library.exists():
        return []
    prior = []
    for line in library.read_text().splitlines():
        entry = json.loads(line)
        if (target.accession and entry["accession"] == target.accession) or entry[
            "sequence"
        ] == target.sequence:
            continue
        # Transfer general lessons only. Previous answers stay in their original task directories.
        entry = screen_lesson(entry)
        prior.append(
            {
                "cue": entry["cue"],
                "edit": entry["reusable"],
                "insight": entry.get("insight", ""),
                "effect": entry.get("effect", ""),
                "evidence": entry.get("evidence", []),
                "studies": entry.get("studies_used", []),
            }
        )
    return prior


def revise(files, edit, toolbox, log):
    try:
        return apply(files, edit, toolbox.schemas)
    except ValueError as exc:
        log("rejected_edit", edit=edit.model_dump(), reason=str(exc))
        return files


def options(graph, visible):
    return {k: [eid for eid in ids if eid in visible] for k, ids in graph.choices().items()}


def studies_view(feedback):
    studies = feedback["studies"]
    papers = {}
    for paper in studies["papers"]:
        key = paper.get("pmid") or paper["doi"]
        papers[str(key)] = {
            "source": paper["source"],
            "title": paper.get("title"),
            "abstract": paper.get("abstractText") or "Unavailable",
        }
    if not papers:
        for i, ref in enumerate(studies["citations"]):
            papers[f"ref{i + 1}"] = ref["text"]
    return papers


def reflect(
    chat,
    graph,
    harness,
    toolbox,
    history,
    actions,
    report,
    feedback,
    library,
    directory,
    log,
    template,
):
    studies = studies_view(feedback)
    context = {
        "target": graph.nodes["target"],
        "final": report,
        "graph": graph.snapshot(),
        "actions": actions,
        "history": history,
        "adopted_harness": harness,
        "ground_truth": feedback["functions"],
        "study_ids": list(studies),
        "studies": studies,
    }
    labels = [f["source_label"] for f in feedback["functions"]]
    context = prepare(
        chat,
        "reflector",
        prompts.REFLECTOR,
        context,
        970,
        log,
        ["graph", "actions", "history", "studies", "adopted_harness"],
    )
    assessment = chat.ask(
        "reflector",
        prompts.REFLECTOR,
        context,
        Reflection,
        {"studies_used": list(studies), "evidence": list(graph.edges), "labels": labels},
        log,
        970,
    )
    if (
        set(assessment.function_checks) != set(labels)
        or not set(assessment.studies_used) <= studies.keys()
        or (studies and not assessment.studies_used)
        or not set(assessment.evidence) <= graph.edges.keys()
    ):
        raise ValueError("Incomplete or ungrounded reflection")
    checked = assessment.model_dump()
    comparisons = checked_comparison(
        checked["function_checks"], feedback["functions"], context["final"]["hypotheses"]
    )
    if comparisons != checked["function_checks"]:
        log("corrected_comparison", original=checked["function_checks"], checked=comparisons)
        checked["function_checks"] = comparisons
    save(directory / "reflection.json", checked)
    edit = assessment.reusable
    cue, insight = assessment.cue, assessment.insight
    if not assessment.evidence or not cue:
        edit = Edit(component="keep", value="")
    if edit.component != "keep":
        try:
            edit = targeted(edit)
            apply(template, edit, toolbox.schemas)
        except ValueError as exc:
            log("rejected_transfer", reason=str(exc))
            edit = Edit(component="keep", value="")
    entry = {
        "accession": graph.target.accession,
        "gene": graph.target.gene,
        "sequence": graph.target.sequence,
        "run": str(directory),
        "cue": cue,
        "reusable": edit.model_dump(),
        "insight": insight,
        "evidence": assessment.evidence,
        "studies_used": assessment.studies_used,
        "effect": assessment.effect,
        "adopted_harness": harness,
    }
    screened = screen_lesson({**entry, "studies_used": list(studies)}, feedback["functions"])
    for key in ("cue", "insight", "reusable"):
        if entry[key] != screened[key]:
            log("rejected_transfer", field=key, reason="task-specific lesson or missing trigger")
            entry[key] = screened[key]
    with library.open("a", encoding="utf-8") as file:
        file.write(compact(entry) + "\n")
    log("library_updated", reusable=entry["reusable"], study_ids=assessment.studies_used)


def explore(chat, common, steps, toolbox, graph, directory, log):
    harness = common["harness"]
    plans = []
    loaded = {}
    common = {**common, "harness": explorer_view(harness), "loaded_skills": loaded}
    for step in range(steps):
        mission = prompts.explorer(
            harness, prompts.PLAN + (prompts.NEXT if step else prompts.FIRST)
        )
        context = {
            **common,
            "tools": toolbox.menu(harness, graph),
            "graph_preview": graph.view(1150),
            "previous_calls": toolbox.actions,
        }
        context = prepare(
            chat,
            "explorer",
            mission,
            context,
            480,
            log,
            ["previous_calls"],
        )
        plan = chat.ask(
            "explorer",
            mission,
            context,
            Batch if step else Plan,
            {**toolbox.choices(harness, graph), "skills": list(harness["skills"])},
            log,
            480,
        )
        plans.append(plan)
        log.action("explorer", "plan", **plan.model_dump())
        for name in dict.fromkeys(plan.skills):
            if name not in harness["skills"]:
                raise ValueError("Unknown skill requested")
            loaded[name] = harness["skills"][name]["body"]
            log.action(
                "explorer", "load_skill", path=f"skills/{name}/SKILL.md", instructions=loaded[name]
            )
        toolbox.run(plan, harness, graph, log)
        if step and not plan.calls:
            break
    mission = prompts.explorer(harness, prompts.BUILD)
    context = {
        **common,
        "layers": graph.layers,
        "observations": graph.view(),
        "calls": [a for a in toolbox.actions if a["round"] == log.round],
        "links": [l for l in graph.links if "author" in l],
    }
    context = prepare(
        chat,
        "explorer",
        mission,
        context,
        480,
        log,
        ["links", "observations"],
    )
    plan = chat.ask(
        "explorer",
        mission,
        context,
        GraphPlan,
        {**graph.layers, "flag": list(graph.edges)},
        log,
        480,
    )
    build = graph.build(log.round, plan)
    name = f"explorer-graph-{log.round}.json"
    save(directory / name, graph.snapshot())
    log.action("explorer", "graph", file=name, **build)
    return plans


def execute(chat, graph, log):
    descriptions = {}
    for tool in DESCRIBERS:
        text = tool(graph)
        descriptions[tool.__name__] = text
        log.action("executor", tool.__name__, text=text)
    visible = {e for key in LAYERS for e in graph.builds[-1][key]}
    choices = options(graph, visible)
    context = {
        "target": graph.nodes["target"],
        "graph_descriptions": descriptions,
        "gaps": graph.builds[-1]["gaps"],
        "direct_condition_ids": choices["conditions"],
    }
    raw = chat.ask("executor", prompts.EXECUTOR, context, Prediction, choices, log, 510)
    log.action("executor", "predict", output=raw.model_dump())
    prediction = graph.grounded(
        raw, visible, lambda kind, **data: log.action("executor", kind, **data)
    )
    log.action("executor", "deliver", output=prediction.model_dump())
    return prediction.model_dump(), visible


def compose(chat, trajectory, graph, plans, toolbox, visible, log, workspace, files):
    workspace.evidence(trajectory)

    def reviewer_input():
        data = workspace.inputs()
        if data["harness"] != files or data["experience"] != trajectory["experience"]:
            raise ValueError("Review files changed during investigation")
        return {**trajectory, **data}

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {
            role: pool.submit(review, chat, role, mission, reviewer_input(), {}, log)
            for role, mission in (("agent", prompts.AGENT), ("bio", prompts.BIO))
        }
        reviews = {role: job.result().model_dump() for role, job in jobs.items()}
    candidates = {}
    for role, result in reviews.items():
        for i, edit in enumerate(result["edits"], 1):
            candidates[f"{role}{i}"] = edit
    for i, plan in enumerate(plans, 1):
        if plan.new_script and plan.new_script != "{}":
            candidates[f"explorer{i}"] = Edit(
                component="scripts", value=plan.new_script
            ).model_dump()
    invalid = {}
    for name, proposal in candidates.items():
        try:
            edit = targeted(Edit.model_validate(proposal))
            candidates[name] = edit.model_dump()
            proposed = apply(files, edit, toolbox.schemas)
            workspace.candidate(name, files, proposed)
        except ValueError as exc:
            invalid[name] = str(exc)
            log("invalid_proposal", name=name, proposal=proposal, reason=str(exc))
    by_component = {
        c: [k for k, v in candidates.items() if v["component"] == c and k not in invalid]
        for c in COMPONENTS
    }
    votes = {
        key: [reviews[r]["checks"][key] for r in ("agent", "bio")] for key in trajectory["actions"]
    }
    findings = {key: r["finding"] for key, r in reviews.items()}
    chair_input = {
        **reviewer_input(),
        "votes": votes,
        "findings": findings,
        "candidates": candidates,
        "invalid_proposals": invalid,
    }
    last = trajectory["round"] == trajectory["k"]
    choices = {
        **options(graph, visible),
        "flag": list(graph.edges),
        "candidates": by_component,
        "final_round": last,
    }
    decision = review(chat, "chair", prompts.chair(last), chair_input, choices, log)
    if last != (decision.report is not None) or (not last and decision.flag):
        raise ValueError("The Chair reports only in the final round")
    if set(decision.composition) != set(COMPONENTS) or not set(decision.flag) <= graph.edges.keys():
        raise ValueError("Incomplete composition or unknown flag")
    selected = []
    for key, names in decision.composition.items():
        if not set(names) <= set(by_component[key]):
            raise ValueError("Invalid proposal for " + key)
        selected.extend(Edit.model_validate(candidates[name]) for name in dict.fromkeys(names))
    updated = files
    adopted = []
    for edit in [*selected, *decision.revisions]:
        if edit.model_dump() in adopted:
            continue
        revised = revise(updated, edit, toolbox, log)
        if revised != updated:
            adopted.append(targeted(edit).model_dump())
        updated = revised
    harness = workspace.adopt(files, updated, toolbox.schemas)
    return reviews, candidates, invalid, decision, harness, adopted


def investigate(
    target,
    registry,
    chat,
    directory: Path,
    library: Path,
    rounds=2,
    feedback=None,
    steps=1,
    *,
    harness_dir=TEMPLATE,
):
    """No access to MoonProt labels or publication feedback until after the final Chair report."""
    if rounds < 1 or steps < 1:
        raise ValueError("Rounds and Explorer steps must be positive")
    directory.mkdir(parents=True, exist_ok=False)
    library.parent.mkdir(parents=True, exist_ok=True)
    log = Trace(directory / "events.jsonl")
    graph = Graph(target)
    toolbox = Toolbox(registry, target)
    prior = prior_entries(library, target)
    save(directory / "experience.json", prior)
    save(directory / "input.json", target.model_dump())
    log(
        "start",
        experience_count=len(prior),
        rounds=rounds,
        steps=steps,
        feedback_expected=feedback is not None,
        harness_format="files-v1",
        workflow="single-reflector",
    )
    template = read_tree(harness_dir)
    history = []
    all_actions = {}
    # Prior lessons reach the Explorer only through changes adopted by the Chair.
    checkpoint(directory, 1, template, toolbox.schemas)
    for t in range(1, rounds + 1):
        log.round = t
        log.actions = {}
        workspace = Workspace(directory, t)
        files = workspace.prepare()
        harness = compile_tree(files, toolbox.schemas)
        common = {
            "round": t,
            "k": rounds,
            "target": graph.nodes["target"],
            "harness": harness,
        }
        plans = explore(chat, common, steps, toolbox, graph, directory, log)
        prediction, visible = execute(chat, graph, log)
        all_actions.update(log.actions)
        trajectory = {
            **common,
            "experience": prior,
            "history": [
                {"round": r["round"], "assessment": r["chair"]["assessment"], "adopted": r["adopted"]}
                for r in history
            ],
            "actions": log.actions,
            "accepted_argument_names": toolbox.used_signatures(),
            "observations": {e: v for e, v in graph.view().items() if e not in visible},
            "executor": prediction,
        }
        reviews, candidates, invalid, decision, harness, adopted = compose(
            chat, trajectory, graph, plans, toolbox, visible, log, workspace, files
        )
        record = {
            "round": t,
            "executor": prediction,
            "reviews": reviews,
            "candidates": candidates,
            "invalid_proposals": invalid,
            "chair": decision.model_dump(exclude={"report", "flag"} if t < rounds else set()),
            "adopted": adopted,
        }
        if t == rounds:
            final = graph.grounded(decision.report, visible.difference(decision.flag), log)
            record["accepted"] = final.model_dump()
        history.append(record)
        save(directory / f"graph-{t}.json", graph.snapshot())
        save(
            directory / f"round-{t}.json",
            {
                "plans": [p.model_dump() for p in plans],
                "actions": log.actions,
                **record,
            },
        )
        log("harness_adopted", observations=len(graph.edges), adopted=harness, checkpoint=t + 1)
    report = graph.report(final)
    save(directory / "report.json", report)
    log("report_frozen", report=report)
    if feedback is not None:
        answers = feedback()
        save(directory / "feedback.json", answers)
        log("feedback_loaded", functions=len(answers["functions"]))
        reflect(
            chat,
            graph,
            harness,
            toolbox,
            history,
            all_actions,
            report,
            answers,
            library,
            directory,
            log,
            template,
        )
    return report
