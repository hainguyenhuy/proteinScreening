"""One read-only global graph per observation and three independent trials per revision."""

import json
from pathlib import Path

from .constructor import construct, graph_overview, validate_run
from .experience import publish, reflect, reviewer_view
from .llm import Trace
from .reviewers import (
    DOMAINS,
    TEMPLATE,
    chair,
    compose,
    load_harness,
    propose,
    revise,
    validate_harness,
)
from .storage import Target, save

PROTOCOL = "constructor-rsi-v1"


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def initial_state(harness_dir=TEMPLATE):
    return {
        "protocol": PROTOCOL,
        "version": 0,
        "entries": [],
        "observations": [],
        "harness": load_harness(harness_dir),
    }


def _run(chat, graph, harness, log, steps, branch, folder):
    save(folder / "harness.json", harness)
    log("trial_start", branch=branch, harness=harness)
    result = construct(chat, graph, dict(harness), log, steps)
    for name, value in result.items():
        save(folder / (name + ".json"), value)
    log("trial_end", branch=branch)
    return {"harness": harness, **result}


def investigate(
    target,
    graph,
    chat,
    directory,
    library,
    rounds=2,
    feedback=None,
    steps=3,
    harness_dir=TEMPLATE,
    reference=None,
):
    """Run k reviews, freeze the final Constructor result and only then release feedback."""
    if rounds < 0 or steps < 1:
        raise ValueError("Invalid review or selection count")
    directory, library = Path(directory), Path(library)
    prior = _read(library) if library.exists() else initial_state(harness_dir)
    if prior.get("protocol") != PROTOCOL:
        raise ValueError("Choose a Constructor RSI experience file or a new path")
    harness = validate_harness(prior["harness"])
    experience = reviewer_view(prior)
    overview = graph_overview(graph)
    directory.mkdir(parents=True, exist_ok=False)
    log = Trace(directory / "events.jsonl")
    save(directory / "target.json", target.model_dump())
    save(directory / "experience.json", prior)
    save(directory / "global_graph.json", overview)
    save(directory / "H1.json", harness)
    history = []
    for index in range(1, rounds + 2):
        log.round = index
        log.actions = {}
        folder = directory / f"round-{index}"
        base = _run(chat, graph, harness, log, steps, "base", folder / "base")
        current = dict(base)
        if index <= rounds:
            # Both domains finish their proposals on the very same baseline
            # before either can see any candidate result.
            plans = {
                domain: propose(
                    chat, graph, log, domain, overview, base, experience, target, folder
                )
                for domain in DOMAINS
            }
            candidates = {}
            for domain, plan in plans.items():
                trial = _run(chat, graph, plan["harness"], log, steps, domain, folder / domain)
                candidates[domain] = {"proposal": plan["proposal"], **trial}
            decision, harness = chair(
                chat, graph, log, overview, {"base": base, **candidates}, experience, folder
            )
            current.update(candidates=candidates, chair_decision=decision, adopted_harness=harness)
            save(directory / f"H{index + 1}.json", harness)
        history.append(current)
        save(directory / "investigation.json", history)

    report = history[-1]["prediction"]
    save(directory / "local_graph.json", history[-1]["local_graph"])
    save(directory / "report.json", report)
    log("report_final", report=report)
    after = prior
    if feedback is not None:
        released = feedback()
        save(directory / "feedback.json", released)
        log("feedback_released")
        after = reflect(
            chat, log, directory, prior, history, target, released, reference or directory.name
        )
        # A single replacement advances both the adopted harness and the lesson ledger.
        # An unlabeled prediction never changes future observations.
        after["harness"] = harness
        save(library, after)
        log("experience_saved", version=after["version"])
    save(directory / "experience_after.json", after)
    save(
        directory / "complete.json",
        {
            "protocol": PROTOCOL,
            "passes": len(history),
            "revisions": rounds,
            "constructor_runs": 3 * rounds + 1,
            "feedback": feedback is not None,
            "reference": reference or directory.name,
        },
    )
    return report


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _audit_observation(path):
    """Rebuild the trial outputs, proposed edits, composition and published memory offline."""
    complete = _read(path / "complete.json")
    state = _read(path / "experience.json")
    target = Target.model_validate(_read(path / "target.json"))
    experience = reviewer_view(state)
    history = _read(path / "investigation.json")
    _check(
        complete["protocol"] == state["protocol"] == PROTOCOL
        and len(history) == complete["revisions"] + 1 == complete["passes"]
        and 3 * complete["revisions"] + 1 == complete["constructor_runs"],
        "Unexpected protocol or trial count",
    )
    events = [json.loads(line) for line in (path / "events.jsonl").read_text().splitlines()]
    names = [row["event"] for row in events]
    freeze = names.index("report_final")
    _check(names.count("report_final") == 1, "Multiple predictions frozen")
    _check(("feedback_released" in names) == complete["feedback"], "Unexpected feedback")
    release = names.index("feedback_released") if complete["feedback"] else len(events)
    _check(release > freeze, "Feedback released before report")
    for i, row in enumerate(events):
        if row["event"] == "request":
            _check(
                (i > release and row["role"] == "reflector_rsi")
                or (i < freeze and row["role"] != "reflector_rsi"),
                "Model request outside its stage",
            )
            if row["role"] == "constructor":
                body = row["messages"][1]["content"].split("\nJSON validation error: ")[0]
                context = json.loads(body)
                _check(
                    not {"experience", "ground_truth", "feedback", "studies"} & context.keys(),
                    "Private data in Constructor context",
                )
    starts = iter(e for e in events if e["event"] == "trial_start")
    actions = [
        {k: v for k, v in row["record"].items() if k != "actor"}
        for row in events
        if row["event"] == "action"
        and row["record"]["actor"] == "constructor"
        and row["record"]["action"] != "invalid_response"
    ]
    expected_actions = []
    harness = state["harness"]
    for index, base in enumerate(history, 1):
        folder = path / f"round-{index}"
        _check(base["harness"] == _read(path / f"H{index}.json") == harness, "Stale harness")
        trials = {"base": base, **base.get("candidates", {})}
        _check(
            list(trials) == (["base", *DOMAINS] if index < len(history) else ["base"]),
            "Missing or unexpected rerun",
        )
        for branch, trial in trials.items():
            start = next(starts, {})
            _check(
                start.get("branch") == branch
                and start["round"] == index
                and start["harness"] == trial["harness"],
                "Trial or harness mismatch",
            )
            for field in ("harness", "trajectory", "prediction", "local_graph"):
                _check(_read(folder / branch / f"{field}.json") == trial[field], f"Changed {field}")
            validate_run(trial)
            expected_actions.extend(trial["trajectory"])
            if branch != "base":
                proposal = _read(folder / branch / "proposal.json")
                _check(
                    proposal == trial["proposal"]
                    and revise(harness, proposal, target, experience) == trial["harness"],
                    "Invalid candidate harness",
                )
        if index < len(history):
            decision = _read(folder / "chair.json")
            harness = compose(trials, decision)
            _check(
                decision == base["chair_decision"] and harness == base["adopted_harness"],
                "Chair composition mismatch",
            )
    _check(
        actions == expected_actions and next(starts, None) is None, "Trajectory differs from log"
    )
    final = history[-1]
    _check(
        events[freeze]["report"] == _read(path / "report.json") == final["prediction"]
        and _read(path / "local_graph.json") == final["local_graph"],
        "Final output differs from Constructor",
    )
    if complete["feedback"]:
        state = publish(
            state,
            _read(path / "reflection.json")["changes"],
            target,
            _read(path / "feedback.json"),
            complete["reference"],
            lambda *args, **kwargs: None,
        )
        state["harness"] = harness
    _check(_read(path / "experience_after.json") == state, "Incorrect library update")
    return {
        "task": path.name,
        "passes": len(history),
        "constructor_runs": complete["constructor_runs"],
        "functions": len(final["prediction"]["functions"]),
        "feedback": complete["feedback"],
    }


def audit_rsi(root):
    root = Path(root)
    manifest = root / "manifest.json"
    if (root / "complete.json").exists():
        paths = [root]
    elif manifest.exists():
        paths = [root / f"task-{task['task']:03d}" for task in _read(manifest)]
    else:
        paths = sorted(p.parent for p in root.glob("moonprot-*/complete.json"))
    _check(paths, "No completed Constructor observations")
    reports, previous = [], None
    for path in paths:
        if manifest.exists() and previous is not None:
            _check(previous == _read(path / "experience.json"), "Broken observation chain")
        reports.append(_audit_observation(path))
        previous = _read(path / "experience_after.json")
    if manifest.exists():
        _check(_read(root / "experience.json") == previous, "Final library differs")
    save(root / "audit.json", reports)
    return reports
