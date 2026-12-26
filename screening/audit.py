"""Verify the two loops offline from immutable task inputs, checkpoints and model traces."""

import json
from collections import Counter

from tools.catalog import AllTools

from .graph import DESCRIBERS, Graph
from .harness import apply, compile_tree, read_tree
from .harness.tree import diff
from .harness.workspace import EXPERIENCE_FILE, Workspace, explorer_view
from .models import COMPONENTS, LAYERS, Edit, checked_comparison
from .legacy_pipeline import studies_view
from .record import write_record
from .storage import Target, compact, save


def require(condition, detail):
    if not condition:
        raise ValueError(f"Audit failed: {detail}")


def payload(event):
    return json.loads(event["messages"][-1]["content"])


def verify_experience_pages(requests, role, prior, file_mode):
    """Verify the ordered input pages, including splits inside a long single entry."""
    batches = []
    for event in requests:
        if event["role"] != role:
            continue
        page = payload(event)
        if page.get("field") != "experience":
            continue
        if file_mode and role != "explorer":
            require(page.get("experience_file") == EXPERIENCE_FILE, "missing experience file")
        if page["page"] == 1:
            batches.append([])
        require(batches and page["page"] == len(batches[-1]) + 1, "missing experience page")
        batches[-1].append(page["content"])
    require(batches, "prior experience not supplied")
    for batch in batches:
        offset = 0
        fragment = ""
        for page in batch:
            if isinstance(page, str):
                require(offset < len(prior), "extra experience page")
                fragment += page
                expected = compact([prior[offset]])
                require(expected.startswith(fragment), "altered experience page")
                if fragment == expected:
                    fragment = ""
                    offset += 1
            else:
                require(
                    not fragment and page == prior[offset : offset + len(page)],
                    "altered experience page",
                )
                offset += len(page)
        require(not fragment and offset == len(prior), "incomplete experience pages")


def verify_outputs(trace, record, built):
    """Match agent deliverables to model replies, including failed attempts."""
    replies = {"explorer": [], "executor": []}
    for e in trace:
        if e["event"] == "response" and e["role"] in replies:
            replies[e["role"]].append(e["output"])
    for name, rows in replies.items():
        expected = []
        for a in record["actions"].values():
            if a["actor"] != name:
                continue
            if a["action"] == "invalid_response":
                expected.append(a["output"])
            elif a["action"] == "read_page":
                expected.append({"notes": a["notes"]})
            elif a["action"] == "plan":
                expected.append({k: v for k, v in a.items() if k not in ("actor", "action")})
            elif a["action"] == "graph":
                expected.append(
                    {k: v for k, v in built["builds"][-1].items() if k not in ("round", "rejected")}
                )
            elif a["action"] == "predict":
                expected.append(a["output"])
        require(len(rows) == len(expected), f"untracked {name} response")
        for raw, value in zip(rows, expected):
            actual = raw if isinstance(value, str) else json.loads(raw)
            require(actual == value, f"altered {name} response")


def verify_reviews(trace, requests, record, checkpoint):
    actions = record["actions"]
    for role in ("agent", "bio", "chair"):
        received = {}
        judged = {}
        responses = []
        for event in trace:
            if event.get("role") != role or event["event"] != "response":
                continue
            try:
                output = json.loads(event["output"])
            except ValueError:
                continue
            if isinstance(output, dict):
                responses.append(output)
                judged.update(output.get("checks", {}))
        for event in requests:
            if event["role"] != role:
                continue
            ctx = payload(event)
            if "page" in ctx:
                continue
            require(
                ctx["harness"] == checkpoint and ctx["executor"] == record["executor"],
                f"{role} received wrong checkpoint or prediction",
            )
            for key, action in ctx.get("actions", {}).items():
                require(key not in received, f"{role} duplicate action")
                received[key] = action
                if role == "chair":
                    require(
                        ctx["votes"][key]
                        == [record["reviews"][r]["checks"][key] for r in ("agent", "bio")],
                        f"missing review on {key}",
                    )
            if role == "chair" and "candidates" in ctx:
                require(ctx["candidates"] == record["candidates"], "wrong Chair proposals")
                require(
                    ctx["findings"] == {k: r["finding"] for k, r in record["reviews"].items()},
                    "wrong Chair findings",
                )
        result = record["chair"] if role == "chair" else record["reviews"][role]
        require(received == actions, f"{role} received incomplete action history")
        require(
            actions.keys() == result["checks"].keys()
            and judged == result["checks"]
            and all(x.strip() for x in judged.values()),
            f"{role} missing per-action review",
        )
        require(
            any(
                all(v == out.get(k) for k, v in result.items() if k != "checks")
                for out in responses
            ),
            f"{role} changed after review",
        )


def verify_workspace(directory, t, checkpoint, following, record, prior, schemas, trace):
    files = read_tree(directory / f"H{t}")
    after = read_tree(directory / f"H{t + 1}")
    workspace = Workspace(directory, t)
    require(
        compile_tree(files, schemas) == checkpoint and compile_tree(after, schemas) == following,
        "file checkpoint differs from runtime",
    )
    ctx = workspace.inputs()
    require(ctx["harness"] == files, "review workspace differs from active checkpoint")
    require(ctx["experience"] == prior, "review experience differs from task experience")
    require(
        (workspace.root / "adopted.diff").read_text() == diff(files, after), "adopted diff mismatch"
    )
    for path, content in (
        ("rollouts/actions.json", record["actions"]),
        ("deliverables/executor.json", record["executor"]),
    ):
        require(
            json.loads((workspace.context / path).read_text()) == content,
            "review evidence mismatch",
        )
    rejected = {e["name"] for e in trace if e["event"] == "invalid_proposal"}
    for name, proposal in record["candidates"].items():
        if name in rejected:
            continue
        require(name.isalnum(), "invalid candidate ID")
        folder = workspace.context / "pool" / name
        expected = apply(files, Edit.model_validate(proposal), schemas)
        require(
            read_tree(folder / "harness") == expected
            and (folder / "changes.diff").read_text() == diff(files, expected),
            "candidate diff mismatch",
        )
    replay = files
    for edit in record["adopted"]:
        replay = apply(replay, Edit.model_validate(edit), schemas)
    require(replay == after, "adopted file edits do not reproduce checkpoint")
    return files


def verify_skills(requests, record, checkpoint):
    """The skill index is public to the Explorer. The body is available after selection."""
    loaded = {}
    loads = []
    for index, request in enumerate(requests):
        require(payload(request).get("loaded_skills") == loaded, "wrong loaded skill contents")
        if index == len(record["plans"]):
            break
        for name in dict.fromkeys(record["plans"][index]["skills"]):
            require(name in checkpoint["skills"], "unknown skill")
            loaded[name] = checkpoint["skills"][name]["body"]
            loads.append((f"skills/{name}/SKILL.md", loaded[name]))
    logged = [
        (a["path"], a["instructions"])
        for a in record["actions"].values()
        if a["action"] == "load_skill"
    ]
    require(logged == loads, "missing or altered skill invocation")


def verify_reflection_input(inputs, key, expected):
    """Reassemble the original contents when the Reflector read them in pages."""
    actual = inputs[-1][key]
    if actual == expected:
        return
    pages = [p for p in inputs[:-1] if p.get("field") == key]
    require(
        pages and isinstance(actual, dict)
        and len(actual.get("page_notes", [])) == len(pages),
        f"missing Reflector input: {key}",
    )
    combined = [] if isinstance(expected, list) else {}
    fragment = ""
    for number, page in enumerate(pages, 1):
        require(page["page"] == number, f"missing {key} page")
        part = page["content"]
        if isinstance(part, str):
            fragment += part
            try:
                part = json.loads(fragment)
            except ValueError:
                continue
            fragment = ""
        require(not fragment and type(part) is type(combined), f"invalid {key} page")
        if isinstance(part, list):
            combined.extend(part)
            continue
        for name, data in part.items():
            if name not in combined:
                combined[name] = data.copy() if isinstance(data, (list, dict)) else data
            elif key == "graph" and isinstance(data, list):
                combined[name].extend(data)
            else:
                require(key == "graph" and isinstance(data, dict)
                        and not combined[name].keys() & data.keys(), f"duplicate {key} item")
                combined[name].update(data)
    require(not fragment and combined == expected, f"incomplete Reflector input: {key}")


def audit(directory):
    def read(name):
        return json.loads((directory / name).read_text())

    events = [json.loads(line) for line in (directory / "events.jsonl").read_text().splitlines()]
    names = [e["event"] for e in events]
    require(names[0] == "start" and names.count("report_frozen") == 1, "one frozen report required")
    start = events[0]
    require(
        "feedback_expected" in start,
        "legacy trace lacks per-action reviews, run a new investigation",
    )
    frozen = names.index("report_frozen")
    report = read("report.json")
    require(report == events[frozen]["report"], "report changed after freeze")
    prior = read("experience.json")
    require(len(prior) == start["experience_count"], "experience count")
    file_mode = start.get("harness_format") == "files-v1"
    if file_mode:
        with AllTools() as registry:
            schemas = {t["name"]: t["input_schema"] for t in registry.list_tools()}
    current = start.get("workflow") == "single-reflector"
    if current:
        allowed = {"explorer", "executor", "agent", "bio", "chair"}
        require(
            all(e.get("role") in allowed for e in events[:frozen] if "role" in e),
            "unexpected agent in Loop 1",
        )
        require(
            all(e.get("role") == "reflector" for e in events[frozen:] if "role" in e),
            "unexpected agent after report",
        )
    previous = {}
    rounds = []
    actions_by_id = {}
    history = []
    for t in range(1, start["rounds"] + 1):
        checkpoint = read(f"H{t}.json")
        following = read(f"H{t + 1}.json")
        graph = read(f"graph-{t}.json")
        built = read(f"explorer-graph-{t}.json")
        record = read(f"round-{t}.json")
        require(
            set(checkpoint)
            == set(following)
            == set(record["chair"]["composition"])
            == set(COMPONENTS),
            "missing harness component",
        )
        trace = [e for e in events[:frozen] if e["round"] == t]
        reviewer_harness = checkpoint
        if file_mode:
            reviewer_harness = verify_workspace(
                directory, t, checkpoint, following, record, prior, schemas, trace
            )
        actions = record["actions"]
        actions_by_id.update(actions)
        history.append({k: v for k, v in record.items() if k not in ("actions", "plans")})
        ledger = [(e["action_id"], e["record"]) for e in trace if e["event"] == "action"]
        require(
            list(actions.items()) == ledger
            and list(actions) == [f"R{t}A{i + 1}" for i in range(len(actions))],
            "incomplete action ledger",
        )
        tools = [e for e in trace if e["event"] == "tool"]
        calls = [a for a in actions.values() if a["action"] == "tool"]
        require(
            [(a["tool"], a["ids"]) for a in calls] == [(e["tool"], e["ids"]) for e in tools],
            "missing tool action",
        )
        for a, e in zip(calls, tools):
            args = {k: ("@sequence" if k == "sequence" else v) for k, v in e["arguments"].items()}
            require(
                a["args"] == args and a.get("error") == e["result"].get("error"),
                "tool input or error changed",
            )
        require(set(LAYERS) <= {a["layer"] for a in calls}, "unattempted layer")
        edges = graph["edges"]
        require(
            previous.keys() | {eid for a in calls for eid in a["ids"]} == edges.keys(),
            "tool provenance",
        )
        require(
            all(built["edges"][k] == v for k, v in previous.items()),
            "graph not carried forward",
        )
        require(
            built["edges"].keys() == edges.keys() and graph["layers"] == built["layers"],
            "changed observations",
        )
        require(
            all(graph["nodes"].get(node) == value for node, value in built["nodes"].items()),
            "original facts changed",
        )
        for layer in LAYERS:
            require(
                built["layers"][layer] == [eid for eid, v in edges.items() if v["layer"] == layer],
                "layer mismatch",
            )
        if current:
            require(graph == built, "Explorer graph changed during review")
            require(
                "reflector" not in record and len(graph["builds"]) == t
                and all(l.get("author", "explorer") == "explorer" for l in graph["links"]),
                "unexpected graph author or round",
            )
            require(
                ("report" in record["chair"]) == ("accepted" in record) == (t == start["rounds"]),
                "Chair report outside final round",
            )
            if t > 1:
                require(
                    graph["builds"][:-1] == prior_graph["builds"]
                    and graph["links"][:len(prior_graph["links"])] == prior_graph["links"]
                    and all(graph["nodes"].get(k) == v for k, v in prior_graph["nodes"].items()),
                    "previous graph lost",
                )
            prior_graph = graph
        else:
            # Archived traces used a different graph ownership model.
            require(
                all(e["review"] in {"reviewed", "flagged"} for e in edges.values()), "pending edges"
            )
            require(
                graph["reviews"][-1]["update"] == record["reflector"] and len(graph["reviews"]) == t,
                "missing archived graph update",
            )
            require(
                all(
                    edges[i]["review"] == "flagged"
                    for i in record["chair"]["flag"] + record["reflector"]["flag"]
                ),
                "flagged evidence retained",
            )
        g = Graph(Target.model_validate(read("input.json")))
        for attr in ("edges", "nodes", "builds", "links", "layers"):
            setattr(g, attr, built[attr])
        descriptions = {tool.__name__: tool(g) for tool in DESCRIBERS}
        require(
            {a["action"]: a["text"] for a in actions.values() if a["action"] in descriptions}
            == descriptions,
            "missing graph description",
        )
        require(
            [a["output"] for a in actions.values() if a["action"] == "deliver"]
            == [record["executor"]],
            "missing Executor deliverable",
        )
        graph_actions = [a for a in actions.values() if a["action"] == "graph"]
        require(
            len(graph_actions) == 1
            and all(graph_actions[0].get(k) == v for k, v in g.builds[-1].items()),
            "missing Explorer graph",
        )
        require(
            [a["action"] for a in actions.values()].count("plan") == len(record["plans"])
            and 1 <= len(record["plans"]) <= start["steps"],
            "plan count",
        )
        requests = [e for e in trace if e["event"] == "request" and not e["attempt"]]
        if current:
            for request in requests:
                if request["role"] in ("explorer", "executor"):
                    ctx = payload(request)
                    require(
                        {"experience", "experience_file"}.isdisjoint(ctx)
                        and ctx.get("field") != "experience",
                        "prior experience sent outside the reviewers",
                    )
        main = [e for e in requests if "page" not in payload(e)]
        roles = [e["role"] for e in main]
        n = len(record["plans"]) + 1
        if not current:
            require(roles.pop() == "graph_reflector", "archived agent order")
            response = next(e for e in reversed(trace) if e["event"] == "response")
            require(json.loads(response["output"]) == record["reflector"], "archived graph update")
        require(
            roles[:n] == ["explorer"] * n
            and roles[n] == "executor"
            and set(roles[n + 1 : roles.index("chair")]) == {"agent", "bio"}
            and set(roles[roles.index("chair") :]) == {"chair"},
            "agent order",
        )
        if file_mode:
            verify_skills(main[:n], record, checkpoint)
        verified_pages = set()
        for e in main:
            ctx = payload(e)
            role = e["role"]
            require(
                {"ground_truth", "studies", "references", "functions"}.isdisjoint(ctx),
                "early feedback",
            )
            if role in ("agent", "bio", "chair", "explorer"):
                if (role != "explorer" or not current) and ctx.get("experience") != prior:
                    require("page_notes" in ctx.get("experience", {}), "prior experience not supplied")
                    if role not in verified_pages:
                        verify_experience_pages(requests, role, prior, file_mode)
                        verified_pages.add(role)
                if role == "explorer":
                    expected = explorer_view(checkpoint) if file_mode else checkpoint
                else:
                    expected = reviewer_harness
                    if file_mode:
                        require(
                            ctx.get("experience_file") == EXPERIENCE_FILE, "missing experience file"
                        )
                require(ctx["harness"] == expected, "wrong harness")
            if role == "executor":
                require(
                    ctx["graph_descriptions"] == descriptions and "harness" not in ctx,
                    "wrong Executor input",
                )
        verify_outputs(trace, record, built)
        verify_reviews(trace, requests, record, reviewer_harness)
        require(
            trace[-1]["event"] == ("harness_adopted" if current else "reviewed_graph")
            and trace[-1]["adopted"] == following,
            "wrong adopted checkpoint",
        )
        visible = {eid for layer in LAYERS for eid in built["builds"][-1][layer]}
        if current:
            visible.difference_update(record["chair"].get("flag", []))
        for h in record.get("accepted", {}).get("hypotheses", []):
            require(
                all(
                    i in visible and edges[i]["eligible"] and (current or edges[i]["review"] == "reviewed")
                    for i in h["evidence"] + h["conditions"]
                ),
                "unsupported citation",
            )
            require(
                all(edges[i]["direct_condition"] for i in h["conditions"]), "indirect condition"
            )
        rounds.append(
            {
                "round": t,
                "actions": len(actions),
                "reviews": 3 * len(actions),
                "errors": sum("error" in a for a in calls),
                "layers": {k: len(v) for k, v in g.layers.items()},
                "added": len(edges) - len(previous),
                "observations": len(edges),
                "changed": [key for key in COMPONENTS if checkpoint[key] != following[key]],
            }
        )
        previous = edges
    require(
        [h["function"] for h in record["accepted"]["hypotheses"]]
        == [h["function"] for h in report["hypotheses"]],
        "Chair report mismatch",
    )
    result = {
        "accession": report["target"]["accession"],
        "experience_count": len(prior),
        "rounds": rounds,
        "responses": dict(Counter(e["backend"] for e in events if e["event"] == "response")),
        "invalid_responses": names.count("invalid_response"),
        "functions": [h["function"] for h in report["hypotheses"]],
    }
    if start["feedback_expected"]:
        require(
            names.count("feedback_loaded") == 1
            and names.index("feedback_loaded") > frozen
            and names[-1] == "library_updated",
            "feedback timing",
        )
        calls = [
            i for i, e in enumerate(events) if e["event"] == "request" and e["role"] == "reflector"
        ]
        require(calls and min(calls) > names.index("feedback_loaded"), "Reflector timing")
        ctx = next(payload(events[i]) for i in reversed(calls) if not events[i]["attempt"])
        check = read("reflection.json")
        feedback = read("feedback.json")
        if current:
            require(names.count("library_updated") == 1, "expected one library update")
            inputs = [payload(events[i]) for i in calls if not events[i]["attempt"]]
            require(
                [item for item in inputs if "page" not in item] == [ctx],
                "expected one final Reflector assessment",
            )
            expected = {
                "actions": actions_by_id,
                "history": history,
                "graph": graph,
                "adopted_harness": following,
                "studies": studies_view(feedback),
                "final": report,
                "target": graph["nodes"]["target"],
            }
            for key, value in expected.items():
                verify_reflection_input(inputs, key, value)
            require(ctx["study_ids"] == list(expected["studies"]), "study IDs differ")
        require(ctx["ground_truth"] == feedback["functions"], "ground truth differs")
        require(
            set(check["function_checks"]) == {f["source_label"] for f in feedback["functions"]},
            "incomplete function comparison",
        )
        require(
            (not ctx["study_ids"] or check["studies_used"])
            and set(check["studies_used"]) <= set(ctx["study_ids"]),
            "missing or unknown study",
        )
        comparisons = checked_comparison(
            check["function_checks"], feedback["functions"], report["hypotheses"]
        )
        result.update(
            studies_used=check["studies_used"],
            function_checks=comparisons,
            corrected_labels=[
                k for k, v in comparisons.items() if v != check["function_checks"][k]
            ],
            reusable=events[-1]["reusable"],
        )
    else:
        require(names[-1] == "report_frozen", "incomplete reflection")
    return result


def audit_run(root):
    if (root / "complete.json").exists() or (root / "manifest.json").exists() or any(root.glob("moonprot-*/complete.json")):
        from .check_run import audit_current
        return audit_current(root)
    directories = [root] if (root / "events.jsonl").exists() else sorted(root.glob("moonprot-*"))
    require(directories, "no investigations found")
    reports = [audit(d) for d in directories]
    for directory, result in zip(directories, reports):
        write_record(directory, result)
    save(root / "audit.json", reports)
    return reports
