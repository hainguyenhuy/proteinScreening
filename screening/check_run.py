"""Offline verification of the current prompt, handoff and version contracts."""

import json

from tools.catalog import AllTools

from .cohort import read
from .contracts import apply_final_report, validate_prediction
from .evidence import shared_records
from .harness import read_tree
from .harness.keyed import collections, render, revise
from .harness.tree import diff
from .harness.workspace import EXPERIENCE_FILE
from .standalone_pipeline import publish_experience, studies_view
from .prompts import PROMPTS
from .storage import Target, save


def check(condition, detail):
    if not condition:
        raise ValueError(f"Audit failed: {detail}")


def check_task(path, catalog):
    events = [
        json.loads(line) for line in (path / "events.jsonl").read_text().splitlines()
    ]
    history = read(path / "investigation.json")
    prior = read(path / "experience.json")
    frozen = read(path / "report.json")
    target = Target.model_validate(read(path / "target.json"))
    status = read(path / "complete.json")
    check(status["passes"] == len(history) == status["revisions"] + 1, "pass count")
    requests = {}
    responses = {}
    released = False
    frozen_at = None
    for i, event in enumerate(events):
        name, role = event["event"], event.get("role")
        if name == "report_final":
            check(frozen_at is None and event["report"] == frozen, "freeze boundary")
            frozen_at = i
        if name == "feedback_released":
            check(frozen_at is not None and not released, "early or repeated release")
            released = True
        if name == "request":
            msgs = event["messages"]
            check(
                msgs[0] == {"role": "system", "content": PROMPTS[role]},
                "system prompt changed",
            )
            ctx = json.loads(msgs[1]["content"].split("\nJSON validation error: ")[0])
            check((role == "reflector") == released, "feedback order")
            if role != "reflector":
                check(
                    frozen_at is None
                    and not ({"ground_truth", "studies"} & ctx.keys()),
                    "early input",
                )
            if role == "executor":
                check(
                    ctx == {"graph": history[event["round"] - 1]["graph"]},
                    "executor input",
                )
            if role == "explorer":
                check(
                    "experience" not in ctx and "history" not in ctx,
                    "Explorer received Experience",
                )
            requests.setdefault((event["round"], role), []).append(ctx)
        if name == "response":
            responses[event["round"], role] = event["output"]
    check(
        frozen_at is not None and released == status["feedback"],
        "missing freeze or release",
    )
    base = collections(read_tree(path / "H1"))
    for i, rec in enumerate(history, 1):
        directory = path / f"round-{i}"
        check(
            rec["harness"] == base == read(directory / "harness.json"), "wrong harness"
        )
        check(render(base) == read_tree(path / f"H{i}"), "harness files changed")
        check(read(directory / "graph.json") == rec["graph"], "graph changed")
        check(
            read(directory / "prediction.json")
            == rec["prediction"]
            == json.loads(responses[i, "executor"]),
            "prediction changed",
        )
        validate_prediction(rec["prediction"])
        graph = rec["graph"]
        nodes = {n["id"] for n in graph["nodes"]}
        sources = {s["id"] for s in graph["sources"]}
        contexts = {c["id"] for c in graph["contexts"]}
        edges = {e["id"] for e in graph["edges"]}
        check(
            graph["query"]["sequence"] == target.sequence
            and graph["query"]["id"] in nodes,
            "query changed",
        )
        for edge in graph["edges"]:
            check(
                {edge["subject"], edge["object"]} <= nodes
                and edge["source_id"] in sources
                and edge["context_id"] in (contexts | {None}),
                "dangling edge",
            )
        for c in graph["contexts"]:
            check(set(c["node_ids"]) <= nodes, "unknown condition")
        for f in rec["prediction"]["functions"]:
            check(
                set(f["evidence"] + f["against"]) <= edges
                and set(f["context_ids"]) <= contexts,
                "unknown prediction reference",
            )
        for context in requests[i, "explorer"]:
            expected = {
                "protein": target.model_dump(exclude_none=True),
                "harness": base,
                "tools": context["tools"],
                "previous_graph": history[i - 2]["graph"] if i > 1 else None,
            }
            if "graph_interface" in context:
                expected = shared_records(expected)
            check(all(context[k] == v for k, v in expected.items()), "Explorer inputs")
        for role in ("explorer", "executor"):
            actions = {
                e["action_id"]: e["record"]
                for e in events
                if e["event"] == "action"
                and e["round"] == i
                and e["record"]["actor"] == role
            }
            check(
                actions == rec[role + "_trace"] and actions, "missing trajectory events"
            )
        if i == len(history):
            check(
                all((i, role) not in requests for role in ("agent", "bio")),
                "review after last pass",
            )
            # The final pass is the Chair's report, not a harness review.
            check((i, "chair") in requests, "missing final Chair report")
            final_input = {
                "graph": rec["graph"],
                "prediction": rec["prediction"],
                "experience": prior,
            }
            check(
                all(c == final_input for c in requests[i, "chair"]),
                "Chair final input",
            )
            decision = json.loads(responses[i, "chair"])
            check(
                frozen == apply_final_report(rec["prediction"], decision),
                "changed final report",
            )
            continue
        check(read(directory / EXPERIENCE_FILE) == prior, "review snapshot changed")
        common = {
            k: rec[k]
            for k in (
                "harness",
                "explorer_trace",
                "executor_trace",
                "graph",
                "prediction",
            )
        }
        common.update(history=history[: i - 1], experience=prior)
        for role in ("agent", "bio", "chair"):
            if role == "chair":
                common.update(
                    {k: rec[k] for k in ("agent_proposal", "bio_proposal", "round")}
                )
            expected = shared_records(common)
            check(
                all(c == expected for c in requests[i, role]), f"{role} context differs"
            )
            decision = rec["chair_decision" if role == "chair" else role + "_proposal"]
            check(
                decision
                == read(directory / f"{role}.json")
                == json.loads(responses[i, role]),
                "changed proposal or decision",
            )
            candidate = revise(base, decision, catalog)
            if role == "chair":
                check(candidate == rec["adopted_harness"], "wrong adoption")
                check(
                    diff(render(base), render(candidate))
                    == (directory / "adopted.diff").read_text(),
                    "wrong diff",
                )
                base = candidate
            else:
                check(
                    render(candidate)
                    == read_tree(directory / "context" / "pool" / role / "harness"),
                    "proposal not isolated",
                )
    if released:
        feedback = read(path / "feedback.json")
        contexts = requests[len(history), "reflector"]
        for context in contexts:
            check(
                context["investigation"] == shared_records(history)
                and context["experience"] == prior
                and context["ground_truth"] == feedback["functions"]
                and context["studies"] == studies_view(feedback)
                and context["final_prediction"] == frozen,
                "Reflector inputs",
            )
        last = json.loads(responses[len(history), "reflector"])
        after = publish_experience(
            prior, last, target, feedback, contexts[-1]["file_interface"]["reference"]
        )
        check(read(path / "experience_after.json") == after, "wrong Experience update")
    return {
        "task": path.name,
        "passes": len(history),
        "functions": len(frozen["functions"]),
        "adoptions": base["version"] - 1,
        "requests": sum(map(len, requests.values())),
        "tools": sum(e["event"] == "tool" for e in events),
        "failed_tools": sum(
            e["event"] == "tool" and "error" in e["result"] for e in events
        ),
        "retries": sum(e["event"] == "invalid_response" for e in events),
        "feedback": released,
    }


def audit_current(root):
    if (root / "complete.json").exists():
        paths = [root]
    elif (root / "manifest.json").exists():
        paths = [root / f"task-{t['task']:03d}" for t in read(root / "manifest.json")]
    else:
        paths = sorted(root.glob("moonprot-*"))
    check(paths, "no tasks")
    results = []
    with AllTools() as registry:
        catalog = {t["name"]: t["input_schema"] for t in registry.list_tools()}
        previous = None
        for path in paths:
            if previous and (root / "manifest.json").exists():
                check(
                    previous == read(path / "experience.json"),
                    "broken cross-task history",
                )
            results.append(check_task(path, catalog))
            if (path / "experience_after.json").exists():
                previous = read(path / "experience_after.json")
    if (root / "manifest.json").exists():
        check(previous == read(root / "experience.json"), "wrong final library")
    save(root / "audit.json", results)
    return results
