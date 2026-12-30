"""Deterministic end-to-end Constructor RSI and reviewer memory checks."""

import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from screening import __main__ as cli
from screening.experience import publish, reviewer_view
from screening.llm import Chat
from screening.pipeline import audit_rsi, initial_state, investigate
from screening.prompts import RSI_PROMPTS
from screening.reviewers import COMPONENTS, revise
from screening.score import extract
from screening.storage import Target, save

TARGET = Target(sequence="ACDEFGHIK", accession="P12345", gene="DEMO")
FEEDBACK = {
    "functions": [{"description": "held out answer"}],
    "studies": {"papers": [{"abstractText": "private study describing a hidden activity"}]},
}
LESSON = {
    "action": "add",
    "run": "1/base",
    "domain": "biology",
    "trigger": "Indirect context",
    "lesson": "Check the setting of each measured feature.",
    "check": "Inspect linked records",
    "exception": "No reported setting",
    "justification": "Private rationale",
}


def read(path):
    return json.loads(path.read_text())


class ExampleGraph:
    target = "T"

    def summary(self):
        return {"proteins": 2}

    def neighbors(self, key, offset, limit, kind):
        if kind == "STRING":
            return [{"source": key, "target": "B", "score": 900, "type": kind}]
        return [
            {
                "source": node,
                "target": "GO:1234567",
                "aspect": "GO-Component",
                "type": kind,
                "label": "compartment",
            }
            for node in ("T", "C")
            if key in (node, "GO:1234567")
        ]

    def node(self, key):
        return {"id": key, "type": "protein"}

    def document(self, key):
        return {**self.node(key), "sequence": TARGET.sequence}


def test_complete_comparison_feedback_and_next_observation(tmp_path, monkeypatch):
    folder = tmp_path / "task-001"
    library = tmp_path / "experience.json"
    chat = Chat("granite")
    chat.windows["granite"] = 131072
    released = False
    calls = []
    harnesses = []

    def release():
        nonlocal released
        assert not released and (folder / "report.json").exists()
        assert (folder / "local_graph.json").exists()
        released = True
        return FEEDBACK

    def reply(url, json, timeout):
        import json as codec

        role = next(k for k, p in RSI_PROMPTS.items() if p == json["messages"][0]["content"])
        name = json["response_format"]["json_schema"]["name"]
        context = codec.loads(json["messages"][1]["content"])
        calls.append((role, name))
        assert released == (role == "reflector_rsi")
        if not released:
            assert "held out answer" not in str(context)
        if role == "constructor":
            assert "experience" not in context and LESSON["lesson"] not in str(context)
        else:
            assert "experience" in context
        if name == "Select":
            harnesses.append(context["harness"])
            result = {
                "goal": "Inspect target",
                "nodes": [{"node_id": "T", "offset": 0}],
                "edges": ["E1"],
                "expand": [],
            }
        elif name == "Construct":
            result = {
                "functions": [],
                "pairs": [],
                "conclusion": "Insufficient.",
                "new_nodes": [],
                "new_edges": [],
            }
        elif name == "Proposal":
            assert "candidates" not in context["base"]
            if role == "bio_rsi" and context["remaining_inspections"]:
                # C is only visible after traversing the GO term back to proteins.
                via_go = not context["inspections"]
                result = {
                    "inspect": {
                        "node_id": "GO:1234567" if via_go else "C",
                        "kind": "ProteinKG25" if via_go else "STRING",
                        "offset": 0,
                        "reason": "Check terms",
                    }
                }
            else:
                assert len(context["inspections"]) == (2 if role == "bio_rsi" else 0)
                result = {
                    "base_version": context["base"]["harness"]["version"],
                    "experience_used": [],
                    "assessment": "Check coverage.",
                    "edits": [
                        {
                            "component": "skills" if role == "bio_rsi" else "prompt",
                            "instruction": f"Audit {role} coverage in cycle {len(calls)}.",
                        }
                    ],
                }
        elif name == "Composition":
            assert list(context["trials"]) == ["base", "bio", "graph"]
            for trial in context["trials"].values():
                assert {"harness", "trajectory", "local_graph", "prediction"} <= trial.keys()
            result = {
                "assessment": {key: "Checked." for key in context["trials"]},
                "experience_used": [],
                "reason": "Combine.",
                "composition": {
                    **dict.fromkeys(COMPONENTS, "base"),
                    "prompt": "graph",
                    "skills": "bio",
                },
            }
        else:
            assert name == "Reflection" and "held out answer" in str(context["ground_truth"])
            assert len(context["runs"]) == 7
            result = {"changes": [LESSON]}
        return SimpleNamespace(
            ok=True,
            json=lambda: {
                "choices": [{"message": {"content": codec.dumps(result)}, "finish_reason": "stop"}]
            },
        )

    monkeypatch.setattr(chat.http, "post", reply)
    report = investigate(TARGET, ExampleGraph(), chat, folder, library, rounds=2, feedback=release)
    assert report["functions"] == [] and len(harnesses) == 7
    assert [name for _, name in calls] == (
        [
            "Select",
            "Construct",
            "Proposal",
            "Proposal",
            "Proposal",
            "Proposal",
            "Select",
            "Construct",
            "Select",
            "Construct",
            "Composition",
        ]
        * 2
        + ["Select", "Construct", "Reflection"]
    )
    for start in [0, 3]:
        base, bio, graph, adopted = harnesses[start : start + 4]
        assert bio["prompt"] == base["prompt"] and graph["skills"] == base["skills"]
        assert adopted["skills"] == bio["skills"] and adopted["prompt"] == graph["prompt"]
    state = read(library)
    assert state["harness"] == harnesses[-1]
    assert state["entries"][0]["lesson"] == LESSON["lesson"]
    assert "held out" not in str(state) and "Private rationale" not in str(state)
    assert audit_rsi(folder)[0]["constructor_runs"] == 7

    released = False
    second = tmp_path / "task-002"
    investigate(TARGET, ExampleGraph(), chat, second, library, rounds=1)
    assert harnesses[7] == harnesses[6] and read(library) == state
    assert not audit_rsi(second)[0]["feedback"]
    save(folder / "round-1" / "graph" / "local_graph.json", {})
    with pytest.raises(ValueError, match="Changed local_graph"):
        audit_rsi(folder)


def test_independent_observations_leakage_and_retirement():
    def apply(state, changes, target=TARGET):
        return publish(state, changes, target, FEEDBACK, "ref", lambda *args, **kw: None)

    bad = [
        "P12345",
        "DEMO",
        TARGET.sequence,
        "GO:0001234",
        "held out answer",
        "private study describing a hidden",
    ]
    state = apply(initial_state(), [dict(LESSON, lesson=s) for s in bad])
    assert not state["entries"]
    prior = apply(state, [LESSON])
    change = {"id": "L0001", "run": "1/base", "action": "support"}
    repeated = apply(prior, [change])
    assert repeated["entries"][0]["support"] == 1
    independent = apply(repeated, [change], Target(sequence="GHIKL"))
    assert independent["entries"][0]["confidence"] == "moderate"
    challenged = apply(independent, [dict(change, action="challenge")])
    assert challenged["entries"][0]["challenges"] == 1
    retired = apply(challenged, [dict(change, action="retire")])
    assert not reviewer_view(retired)["entries"]
    assert len(retired["entries"][0]["evidence_refs"]) == 5
    assert prior["entries"][0]["status"] == "active"
    for text in ("L0001", "P12345", LESSON["lesson"]):
        with pytest.raises(ValueError):
            revise(
                prior["harness"],
                {
                    "base_version": 1,
                    "edits": [{"component": "memory", "instruction": text}],
                },
                TARGET,
                reviewer_view(prior),
            )


def test_backtest_uses_resolved_identity_and_checks_graph_before_feedback(tmp_path, monkeypatch):
    db = object()
    graph = SimpleNamespace(row={"source_mapping": "resolved"})
    calls = []

    def get_graph(connection, target, mid):
        assert connection is db and target == TARGET and mid == 7
        calls.append("lookup")
        return graph

    def investigate_stub(target, selected, *args, **kwargs):
        assert target.gene == "DEMO" and selected is graph
        calls.append("run")
        return {"functions": []}

    monkeypatch.setattr(cli, "ROOT", tmp_path)
    save(tmp_path / "7.json", {})
    monkeypatch.setattr(cli, "database", lambda: nullcontext(db))
    monkeypatch.setattr(cli, "target_for", lambda _db, _mid: TARGET)
    monkeypatch.setattr(cli, "lookup", get_graph)
    monkeypatch.setattr(cli, "investigate", investigate_stub)
    monkeypatch.setattr(cli, "feedback_for", lambda *args: pytest.fail("Early feedback"))
    monkeypatch.setattr(sys, "argv", ["screening", "backtest", "--ids", "7"])
    cli.main()
    assert calls == ["lookup", "run"]


def test_score_excludes_unchanged_revisions_and_uses_constructor_limits(tmp_path):
    folder = tmp_path / "task-001"
    activity = {"id": "F1", "activity": "test activity", "rationale": "x" * 240}
    prediction = {"functions": [activity], "pairs": [], "conclusion": "y" * 300}
    records = [
        {
            "prediction": prediction,
            "harness": {"version": i + 1},
            "chair_decision": {"decision": action},
        }
        for i, action in enumerate(("KEEP_BASE", "ADOPT"))
    ]
    records.append(
        {
            "prediction": prediction,
            "harness": {"version": 3},
            "local_graph": {"nodes": [{"id": "T", "type": "protein"}], "edges": []},
        }
    )
    save(folder / "complete.json", {"passes": 3})
    save(folder / "target.json", TARGET.model_dump())
    save(folder / "investigation.json", records)
    save(folder / "report.json", prediction)
    save(
        folder / "feedback.json",
        {**FEEDBACK, "studies": {"protein_id": TARGET.accession, "moonprot_id": 7}},
    )
    (folder / "events.jsonl").touch()
    row = extract(tmp_path, {"task": 1, "accession": TARGET.accession, "moonprot_id": 7})
    assert row["harness_changes"] == row["adoptions"] == 1
    assert row["rationale_limit"] == row["conclusion_limit"] == 1
