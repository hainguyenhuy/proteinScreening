"""Run one baseline per round and rerun only the proposed harness changes."""

import json
from pathlib import Path

from jsonschema import Draft202012Validator

from .adjudication import pool_observations, reviewed_graph
from .constructor import construct, graph_overview, validate_run
from .experience import publish, reflect, reviewer_view
from .llm import Trace
from .reviewers import (
    DOMAINS,
    TEMPLATE,
    chair,
    chair_schema,
    load_harness,
    proposal_schema,
    propose,
    revise,
    validate_decision,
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


def _round_summary(history, limit):
    revisions = sum(bool(row.get("candidates")) for row in history)
    stop_reason = "baseline_only"
    if limit:
        stop_reason = "round_limit" if history[-1].get("candidates") else "no_edits"
    return {
        "round_limit": limit,
        "passes": len(history),
        "revisions": revisions,
        "constructor_runs": sum(1 + len(row.get("candidates", {})) for row in history),
        "report_source": "chair" if limit else "constructor",
        "stop_reason": stop_reason,
    }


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
    """Freeze the current prediction and carry the next harness forward separately."""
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
    for index in range(1, max(1, rounds) + 1):
        log.round = index
        log.actions = {}
        folder = directory / f"round-{index}"
        base = _run(chat, graph, harness, log, steps, "base", folder / "base")
        current = dict(base)
        if rounds:
            # Both domains finish their proposals on the very same baseline
            # before either can see any candidate result.
            plans = {
                domain: propose(
                    chat, graph, log, domain, overview, base, experience, target, folder
                )
                for domain in DOMAINS
            }
            proposals = {domain: plan["proposal"] for domain, plan in plans.items()}
            candidates = {
                domain: _run(chat, graph, plan["harness"], log, steps, domain, folder / domain)
                for domain, plan in plans.items()
                if plan["proposal"]["edits"]
            }
            trials = {"base": base, **candidates}
            pool = pool_observations(trials)
            decision = chair(
                chat, graph, log, overview, trials, pool, experience, target, folder, proposals
            )
            harness = decision["next_harness"]
            current.update(
                proposals=proposals,
                candidates=candidates,
                chair_decision=decision,
                evidence_map=pool["evidence_map"],
            )
            if candidates:
                save(directory / f"H{index + 1}.json", harness)
            report = decision["prediction"]
            local_graph = reviewed_graph(pool, report)
        else:
            report, local_graph = base["prediction"], base["local_graph"]
        history.append(current)
        save(directory / "investigation.json", history)
        if rounds and not current["candidates"]:
            log("early_stop", reason="no_edits")
            break

    if rounds:
        save(directory / "chair.json", history[-1]["chair_decision"])
    save(directory / "local_graph.json", local_graph)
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
            **_round_summary(history, rounds),
            "feedback": feedback is not None,
            "reference": reference or directory.name,
        },
    )
    return report


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _audit_chair(base, pool, decision, target, experience, final_only):
    schema = chair_schema(base, pool)
    if final_only:
        schema["properties"]["next_harness"] = {"const": base}
    error = next(Draft202012Validator(schema).iter_errors(decision), None)
    if error:
        raise ValueError(f"Invalid Chair decision: {error.message}")
    validate_decision(base, pool, decision, target, experience, final_only=final_only)


def _audit_rounds(complete, history):
    """Return the number of completed Chair reviews, including a final no-edit review."""
    _check(history and len(history) == complete["passes"], "Unexpected round count")
    if "round_limit" in complete:
        limit = complete["round_limit"]
        _check(0 <= limit and len(history) <= max(1, limit), "Invalid round limit")
        expected = _round_summary(history, limit)
        _check(
            all(complete.get(k) == value for k, value in expected.items())
            and (len(history) >= limit or expected["stop_reason"] == "no_edits"),
            "Inconsistent review counts or early stop",
        )
        return len(history) if limit else 0
    # Older runs always reran both domains and some ended with an extra baseline.
    rounds = complete["revisions"]
    archived = "report_source" not in complete
    _check(
        len(history) == (rounds + 1 if archived else max(1, rounds))
        and complete["constructor_runs"] == (3 * rounds + 1 if archived else max(1, 3 * rounds))
        and (archived or complete["report_source"] == ("chair" if rounds else "constructor")),
        "Unexpected trial count",
    )
    return rounds


def _audit_observation(path):
    """Rebuild the trial outputs, proposed edits, composition and published memory offline."""
    complete = _read(path / "complete.json")
    state = _read(path / "experience.json")
    target = Target.model_validate(_read(path / "target.json"))
    experience = reviewer_view(state)
    history = _read(path / "investigation.json")
    rounds = _audit_rounds(complete, history)
    archived = "report_source" not in complete
    _check(complete["protocol"] == state["protocol"] == PROTOCOL, "Unexpected protocol")
    events = [json.loads(line) for line in (path / "events.jsonl").read_text().splitlines()]
    names = [row["event"] for row in events]
    freeze = names.index("report_final")
    decisions = [row for row in events[:freeze] if row["event"] == "chair_decision"]
    if not archived:
        _check(len(decisions) == rounds, "Unexpected Chair decision count")
    if "round_limit" in complete:
        stops = [
            (row["round"], row["reason"]) for row in events[:freeze] if row["event"] == "early_stop"
        ]
        expected = [(rounds, "no_edits")] if complete["stop_reason"] == "no_edits" else []
        _check(stops == expected, "Early stop differs from log")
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
        reruns = []
        if index <= rounds:
            proposals = {d: _read(folder / d / "proposal.json") for d in DOMAINS}
            if "round_limit" in complete:
                logged = {
                    e["domain"]: e["proposal"]
                    for e in events[:freeze]
                    if e["event"] == "proposal" and e["round"] == index
                }
                _check(proposals == base["proposals"] == logged, "Reviewer proposal mismatch")
            validator = Draft202012Validator(proposal_schema(harness, experience))
            for domain, proposal in proposals.items():
                _check(validator.is_valid(proposal), "Invalid reviewer proposal")
                if proposal["edits"]:
                    reruns.append(domain)
            _check(reruns or index == rounds, "Observation continued after no edits")
        _check(list(trials) == ["base", *reruns], "Missing or unexpected rerun")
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
                proposal = proposals[branch]
                _check(
                    proposal == trial.get("proposal", proposal)
                    and revise(harness, proposal, target, experience) == trial["harness"],
                    "Invalid candidate harness",
                )
        if index <= rounds:
            decision = _read(folder / "chair.json")
            _check(decision == base["chair_decision"], "Chair decision mismatch")
            if archived:
                harness = {
                    "version": harness["version"] + 1,
                    **{
                        key: trials[source]["harness"][key]
                        for key, source in decision["composition"].items()
                    },
                }
                _check(harness == base["adopted_harness"], "Archived harness mismatch")
                continue
            pool = pool_observations(trials)
            _audit_chair(harness, pool, decision, target, experience, final_only=not reruns)
            event = decisions[index - 1]
            harness = decision["next_harness"]
            _check(
                event["round"] == index
                and event["decision"] == decision
                and _read(folder / "evidence_map.json")
                == base["evidence_map"]
                == pool["evidence_map"]
                and (not reruns or _read(path / f"H{index + 1}.json") == harness),
                "Chair evidence or harness mismatch",
            )
    _check(
        actions == expected_actions and next(starts, None) is None, "Trajectory differs from log"
    )
    final = history[-1]
    if rounds and not archived:
        decision = _read(path / "chair.json")
        _check(decision == final["chair_decision"], "Final Chair decision mismatch")
        report = decision["prediction"]
        local_graph = reviewed_graph(pool, report)
    else:
        report, local_graph = final["prediction"], final["local_graph"]
    _check(
        events[freeze]["report"] == _read(path / "report.json") == report
        and _read(path / "local_graph.json") == local_graph,
        "Final output differs from frozen decision",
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
        "functions": len(report["functions"]),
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
