"""Contract checks for prompt_sample.md. No live model or database required."""

import hashlib
from types import SimpleNamespace

import pytest

from screening.audit import audit_run
from screening.cohort import read
from screening.harness import TEMPLATE, read_tree
from screening.harness.keyed import collections, render, revise
from screening.llm import Chat
from screening.standalone_pipeline import investigate, publish_experience, update_experience
from screening.prompts import PROMPTS
from screening.replay import Replay
from screening.score import extract, match_distinct, score, summary
from screening.storage import Target, save
from tools.catalog import AllTools


def test_standalone_system_prompts_match_source():
    expected = {
        "explorer": "e3aaf5e493378b3b5aa6ee8840c126a638869d4cb967742c3c3f4176dc3d6495",
        "executor": "c7afa27335edc0cef46b80a5d6ff4812f11e534a2a1ac810ceacc1de44adcc12",
        "agent": "6eb19fb48b91d3e282eb98de46ff7eb66ab1924b36af1c0d4f57eb2fca9c77fe",
        "bio": "1ef2c22d665e3783625638bd0ccacc4f082a6b72db363de6bfec813f3983a151",
        "chair": "ffb371b734c6774f386011e5e284acfd9aed90342c8b5b86fbc7c70432ea7c20",
        "reflector": "bb33b6da9bd710571c024f47a8681eb6078fe3926fc727ca683796b53eafcadc",
    }
    assert {
        role: hashlib.sha256(text.encode()).hexdigest()
        for role, text in PROMPTS.items()
    } == expected


def test_keyed_harness_is_atomic():
    files = read_tree(TEMPLATE)
    h = collections(files)
    assert render(h) == files
    edit = {
        "component": "prompt",
        "key": "p1",
        "op": "replace",
        "before": h["prompt"]["p1"],
        "after": "Check observations.",
    }
    update = {"decision": "ADOPT", "base_version": 1, "adopted_edits": [edit]}
    updated = revise(
        h,
        update,
        {
            "goa_components": {"properties": {"limit": {}}},
            "uniprot_conditions": {"properties": {}},
        },
    )
    assert updated["version"] == 2 and updated["prompt"]["p1"] == edit["after"]
    for bad in (
        dict(update, base_version=3),
        dict(update, adopted_edits=[edit, edit]),
        dict(update, adopted_edits=[dict(edit, before="stale")]),
    ):
        with pytest.raises(ValueError):
            revise(h, bad, {})
    assert render(h) == files
    unchanged = dict(edit, after=edit["before"])
    assert (
        revise(
            h,
            dict(update, adopted_edits=[unchanged]),
            {
                "goa_components": {"properties": {"limit": {}}},
                "uniprot_conditions": {"properties": {}},
            },
        )
        == h
    )


def test_reported_setting_is_a_shared_cross_layer_context():
    from screening.graph import Graph
    from screening.evidence import records

    target = Target(
        sequence="ACDEF", accession="P00001", taxon=9606, species="Homo sapiens", gene="DEMO"
    )
    graph = Graph(target)
    graph.ingest("sequence_properties", "molecular", {}, {"length": 5, "cell_type": "A"}, 1)
    graph.ingest("string_partners", "relational", {}, [{"partner_symbol": "P2", "cell_type": "A"}], 1)
    graph.ingest(
        "goa_components", "conditional", {}, {"rows": [{"label": "nucleus", "cell_type": "B"}]}, 1
    )
    r = records(graph)
    by_edge = {e["id"]: e for e in r["edges"]}
    node_ids = {n["id"] for n in r["nodes"]}
    for context in r["contexts"]:
        assert set(context["node_ids"]) <= node_ids
    # A reported setting reaches every layer, and observations in the same cell type share it.
    assert by_edge["E1"]["layer"] == "molecular" and by_edge["E1"]["context_id"]
    assert by_edge["E1"]["context_id"] == by_edge["E2"]["context_id"]
    assert by_edge["E3"]["context_id"] not in (None, by_edge["E1"]["context_id"])


def test_standalone_handoffs_and_offline_audit(tmp_path, monkeypatch):
    folder = tmp_path / "task-001"
    model = Chat("granite")
    model.windows["granite"] = 131072
    uri = tmp_path / "experience.json"
    prior = {
        "version": 1,
        "entries": [{"id": "L001", "domain": "agent", "lesson": "Earlier lesson"}],
    }
    save(uri, prior)
    target = Target(sequence="ACDEF", accession="P00001", taxon=9606)
    released = False
    count = []

    def release():
        nonlocal released
        assert (folder / "report.json").exists() and not released
        released = True
        return {
            "studies": {
                "papers": [],
                "citations": [{"text": "held out citation"}],
                "moonprot_id": 99,
                "protein_id": "P00001",
            },
            "functions": [{"description": "held out answer"}],
        }

    def reply(url, json, timeout):
        import json as codec

        context = codec.loads(json["messages"][1]["content"])
        system = json["messages"][0]["content"]
        role = next(k for k, v in PROMPTS.items() if v == system)
        contract = json["response_format"]["json_schema"]["name"]
        count.append(role)
        assert released == (role == "reflector")
        if not released:
            assert "held out" not in str(context)
        if role in ("explorer", "executor"):
            assert "Earlier lesson" not in str(context)
        else:
            assert context["experience"] == prior
        if contract == "ToolCalls":
            result = {
                "goal": "Check all three views.",
                "skills": [],
                "calls": [],
                "molecular": {"tool": "sequence_properties", "args": {}},
                "relational": {"tool": "string_partners", "args": {}},
                "conditional": {"tool": "goa_components", "args": {}},
            }
        elif contract == "Graph":
            result = {k: "@" + k for k in ("query", "nodes", "contexts", "sources")}
            result.update(
                edges={k: "as_recorded" for k in ("E1", "E2", "E3")}, limitations=[]
            )
        elif role == "executor":
            assert set(context) == {"graph"} and len(context["graph"]["edges"]) == 3
            result = {
                "functions": [],
                "pairs": [],
                "conclusion": "Insufficient evidence.",
            }
        elif role in ("agent", "bio"):
            assert "agent_proposal" not in context
            result = {
                "base_version": 1,
                "decision": "KEEP_BASE",
                "experience_used": [],
                "reason": "No change.",
                "edits": [],
            }
        elif role == "chair" and contract == "FinalReport":
            assert set(context) == {"graph", "prediction", "experience"}
            result = {
                "assessment": "Grounded, nothing to qualify.",
                "functions": {},
                "conclusion": "Insufficient evidence.",
            }
        elif role == "chair":
            result = {
                "base_version": 1,
                "decision": "KEEP_BASE",
                "experience_used": [],
                "adopted_edits": [],
                "decisions": [
                    {
                        "proposal": r,
                        "disposition": "keep",
                        "reason": "Sufficient.",
                        "evidence": [],
                    }
                    for r in ("agent", "bio")
                ],
            }
        else:
            assert len(context["investigation"]) == 3 and "held out" in str(
                context["ground_truth"]
            )
            result = {"version": 1, "entries": []}
        return SimpleNamespace(
            ok=True,
            json=lambda: {
                "choices": [
                    {
                        "message": {"content": codec.dumps(result)},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    monkeypatch.setattr(model.http, "post", reply)
    with AllTools() as registry:
        monkeypatch.setattr(
            registry,
            "call",
            lambda name, args: {"ok": True, "result": {"rows": [{"value": name}]}},
        )
        investigate(target, registry, model, folder, uri, 2, release)
    assert count == [
        "explorer",
        "explorer",
        "executor",
        "agent",
        "bio",
        "chair",
    ] * 2 + ["explorer", "explorer", "executor", "chair", "reflector"]
    report = read(folder / "report.json")
    assert report["functions"] == [] and report["chair_assessment"]
    assert report["conclusion"] == "Insufficient evidence."
    assert read(uri) == prior
    assert audit_run(folder)[0]["passes"] == 3
    row = extract(tmp_path, {"task": 1, "accession": "P00001", "moonprot_id": 99})
    assert row["prediction"] == "" and row["reference"] == "held out answer"
    with AllTools() as registry:
        recovered = tmp_path / "recovered"
        replay = Replay(folder / "events.jsonl", model, registry)

        def unexpected(*args, **kwargs):
            pytest.fail("An exact replay must not issue another remote request")

        monkeypatch.setattr(model.http, "post", unexpected)
        monkeypatch.setattr(registry, "call", unexpected)
        feedback = read(folder / "feedback.json")
        investigate(
            target,
            replay,
            replay,
            recovered,
            uri,
            2,
            lambda: feedback,
            reference=folder.name,
        )
        assert not replay.queue
        assert read(folder / "investigation.json") == read(
            recovered / "investigation.json"
        )
        assert audit_run(recovered)[0]["passes"] == 3
    save(folder / "report.json", {})
    with pytest.raises(ValueError, match="freeze boundary"):
        audit_run(folder)


def test_scoring_every_task_including_empty():
    rows = [
        {
            "task": i,
            "moonprot_id": i,
            "accession": "TEST",
            "gene": "demo",
            "_inputs": (
                [{"description": "a"}],
                [{"activity": "b", "id": "F1"}],
                [{"activity": p, "id": "F1"}] if p else [],
            ),
            "prediction": p,
            "initial_prediction": "b",
            "reference": "a",
            "graph_layers": 2,
            "adoptions": 0,
            "harness_changes": 0,
            "tool_events": 0,
            "tool_failures": 0,
            "activity_limit": 0,
            "rationale_limit": 0,
            "conclusion_limit": 0,
            "supported_pair": False,
            "function_count": int(bool(p)),
        }
        for i, p in enumerate(("a", ""), 1)
    ]

    def compare(candidates, references, batch_size):
        assert candidates == ["b", "a"] and references == ["a"] * 2
        return [[0.4, 1.0]] * 3

    functions, pairs = score(SimpleNamespace(score=compare), rows)
    assert len(pairs) == 4
    metrics = summary(rows, 2, functions)
    assert metrics["macro_f1"] == 0.5 and metrics["empty_predictions"] == 1
    assert metrics["improved"] == metrics["declined"] == 1


def test_reflector_preserves_unrelated_lessons():
    old = {
        "version": 2,
        "entries": [{"id": "L001", "domain": "biology", "evidence_refs": ["task-001"]}],
    }
    entry = {
        "id": "L002",
        "domain": "agent",
        "status": "active",
        "confidence": "tentative",
        "trigger": "repeated entries",
        "lesson": "Keep sources linked",
        "check": "compare IDs",
        "exception": "new studies",
        "evidence_refs": ["task-002"],
    }
    target = Target(sequence="ACDEF", accession="P00001")
    feedback = {
        "studies": {"papers": []},
        "functions": [{"description": "private reference text for the test"}],
    }
    updated = update_experience(old, {"entries": [entry]}, target, feedback, "task-002")
    assert updated["version"] == 3 and updated["entries"] == [*old["entries"], entry]
    with pytest.raises(ValueError):
        update_experience(
            old,
            {"entries": [dict(entry, lesson="applies to P00001")]},
            target,
            feedback,
            "task-002",
        )

    mixed = {"entries": [entry, dict(entry, id="L003", lesson="Use E1 of P00001")]}
    assert publish_experience(old, mixed, target, feedback, "task-002") == updated
    assert (
        publish_experience(
            old, {"entries": mixed["entries"][1:]}, target, feedback, "task-002"
        )
        == old
    )


def test_each_reference_is_scored_against_every_prediction():
    refs = [
        {"description": "a", "source_label": "first"},
        {"description": "b", "source_label": "second"},
    ]
    candidates = [{"activity": "x", "id": "F1"}, {"activity": "y", "id": "F2"}]
    rows = [
        {
            "task": 5,
            "moonprot_id": 7,
            "accession": "TEST",
            "gene": "demo",
            "prediction": "x y",
            "initial_prediction": "x",
            "reference": "a b",
            "_inputs": (refs, candidates[:1], candidates),
        }
    ]

    def compare(left, right, batch_size):
        sims = {
            ("x", "a"): 0.8,
            ("x", "b"): 0.9,
            ("y", "a"): 0.75,
            ("y", "b"): 0.4,
            ("x y", "a b"): 0.6,
            ("x", "a b"): 0.5,
        }
        return [[sims[p] for p in zip(left, right)]] * 3

    results, pairs = score(SimpleNamespace(score=compare), rows)
    assert len(results) == 2 and len(pairs) == 6
    assert [d["f1"] for d in results] == [0.8, 0.9]
    assert rows[0]["f1"] == pytest.approx(0.85)
    assert rows[0]["distinct_f1"] == pytest.approx(0.825)
    assert rows[0]["initial_distinct_f1"] == pytest.approx(0.45)
    assert rows[0]["joined_f1"] == 0.6
    assert [d["distinct_id"] for d in results] == ["F2", "F1"]
    assert match_distinct([[], []]) == (None, None)
