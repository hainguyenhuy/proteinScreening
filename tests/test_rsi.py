"""Deterministic end-to-end Constructor RSI and reviewer memory checks."""

import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from screening import __main__ as cli
from screening.adjudication import pool_observations, validate_report
from screening.experience import publish, reviewer_view
from screening.kg25_score import Vocabulary, evaluate
from screening.llm import Chat
from screening.pipeline import audit_rsi, initial_state, investigate
from screening.prompts import RSI_PROMPTS
from screening.reviewers import revise, validate_decision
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
        assert "max_tokens" not in json
        assert "maxLength" not in codec.dumps(json["response_format"])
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
                    "assessment": "A" * 507,
                    "edits": [
                        {
                            "component": "skills" if role == "bio_rsi" else "prompt",
                            "instruction": (
                                f"Audit evidence coverage in cycle {len(calls)}. "
                                + "Check context. " * 50
                            ),
                        }
                    ],
                }
        elif name == "ChairDecision":
            assert not context["activities"]
            assert list(context["trials"]) == ["base", "bio", "graph"]
            for trial in context["trials"].values():
                assert {"harness", "trajectory", "local_graph", "prediction"} <= trial.keys()
            base, bio, graph = harnesses[-3:]
            result = {
                "next_harness": {
                    **base,
                    "version": context["next_version"],
                    "prompt": graph["prompt"],
                    "skills": bio["skills"],
                },
                "prediction": {"functions": [], "pairs": [], "conclusion": "Insufficient."},
            }
        else:
            assert name == "Reflection" and "held out answer" in str(context["ground_truth"])
            assert len(context["runs"]) == 6
            assert len(context["decisions"]) == len(context["evidence_maps"]) == 2
            result = {"changes": [LESSON]}
        return SimpleNamespace(
            ok=True,
            json=lambda: {
                "choices": [{"message": {"content": codec.dumps(result)}, "finish_reason": "stop"}]
            },
        )

    monkeypatch.setattr(chat.http, "post", reply)
    report = investigate(TARGET, ExampleGraph(), chat, folder, library, rounds=2, feedback=release)
    assert report["functions"] == [] and len(harnesses) == 6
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
            "ChairDecision",
        ]
        * 2
        + ["Reflection"]
    )
    for start in [0, 3]:
        base, bio, graph = harnesses[start : start + 3]
        adopted = read(folder / f"H{start // 3 + 2}.json")
        assert bio["prompt"] == base["prompt"] and graph["skills"] == base["skills"]
        assert adopted["skills"] == bio["skills"] and adopted["prompt"] == graph["prompt"]
    proposal = read(folder / "round-1" / "bio" / "proposal.json")
    assert proposal["assessment"] == "A" * 507
    assert harnesses[3] == read(folder / "H2.json")
    assert len(adopted["skills"]) > 650
    state = read(library)
    assert state["harness"] == adopted == read(folder / "chair.json")["next_harness"]
    assert state["entries"][0]["lesson"] == LESSON["lesson"]
    assert "held out" not in str(state) and "Private rationale" not in str(state)
    assert audit_rsi(folder)[0]["constructor_runs"] == 6

    released = False
    second = tmp_path / "task-002"
    investigate(TARGET, ExampleGraph(), chat, second, library, rounds=1)
    assert harnesses[6] == adopted and read(library) == state
    assert not audit_rsi(second)[0]["feedback"]
    save(folder / "round-1" / "graph" / "local_graph.json", {})
    with pytest.raises(ValueError, match="Changed local_graph"):
        audit_rsi(folder)


def test_chair_merges_one_component_and_freezes_cross_trial_functions(tmp_path, monkeypatch):
    folder, library = tmp_path / "task-001", tmp_path / "experience.json"
    chat = Chat("granite")
    chat.windows["granite"] = 131072
    labels = iter(["weak activity", "first activity", "second activity"])
    merged = "Check chain attribution and trace each claim to an observation."
    feedback = {**FEEDBACK, "studies": {"protein_id": TARGET.accession, "moonprot_id": 7}}

    def reply(url, json, timeout):
        import json as codec

        name = json["response_format"]["json_schema"]["name"]
        context = codec.loads(json["messages"][1]["content"])
        if name == "Select":
            result = {
                "goal": "Inspect target",
                "nodes": [{"node_id": "T", "offset": 0}],
                "edges": ["E1"],
                "expand": [],
            }
        elif name == "Construct":
            label = next(labels)
            assert context["harness"]["skills"] != merged
            function = {
                "id": "F1",
                "activity": label,
                "context": "unknown",
                "support": "indirect",
                "evidence": ["E1"],
                "against": ["D1"],
                "rationale": "Trial rationale",
            }
            result = {
                "functions": [function],
                "pairs": [],
                "conclusion": "Trial conclusion",
                "new_nodes": [],
                "new_edges": [],
            }
        elif name == "Proposal":
            bio = json["messages"][0]["content"] == RSI_PROMPTS["bio_rsi"]
            result = {
                "base_version": 1,
                "experience_used": [],
                "assessment": "Improve evidence checks.",
                "edits": [
                    {
                        "component": "skills",
                        "instruction": "Check chain attribution." if bio else "Trace claims.",
                    }
                ],
            }
        elif name == "ChairDecision":
            result = {
                "next_harness": {**initial_state()["harness"], "version": 2, "skills": merged},
                "prediction": {
                    "functions": [
                        {
                            "id": fid,
                            "activity": label,
                            "support": support,
                            "context": "unknown",
                            "evidence": ["E1"],
                            "against": ["D1"],
                            "rationale": "Limited evidence.",
                        }
                        for fid, label, support in (
                            ("F1", "first activity", "indirect"),
                            ("F2", "second activity", "tentative"),
                        )
                    ],
                    "pairs": [
                        {
                            "function_ids": ["F2", "F1"],
                            "status": "candidate",
                            "reason": "Distinct claims.",
                        }
                    ],
                    "conclusion": "Combined conclusion",
                },
            }
        else:
            assert name == "Reflection"
            assert "Combined conclusion" in str(context["final_prediction"])
            assert "weak activity" not in str(context["final_prediction"])
            result = {"changes": []}
        return SimpleNamespace(
            ok=True,
            json=lambda: {
                "choices": [{"message": {"content": codec.dumps(result)}, "finish_reason": "stop"}]
            },
        )

    monkeypatch.setattr(chat.http, "post", reply)
    report = investigate(
        TARGET, ExampleGraph(), chat, folder, library, rounds=1, feedback=lambda: feedback
    )
    decision = read(folder / "chair.json")
    assert set(decision) == {"next_harness", "prediction"}
    assert decision == read(folder / "round-1" / "chair.json")
    assert decision["next_harness"] == read(folder / "H2.json") == read(library)["harness"]
    assert decision["next_harness"]["skills"] == merged
    assert decision["prediction"] == report == read(folder / "report.json")
    first, second = report["functions"]
    assert all("source" not in f and "disposition" not in f for f in report["functions"])
    assert [first["support"], second["support"]] == ["indirect", "tentative"]
    assert first["evidence"] == ["E1"] and second["against"] == ["D1"]
    assert report["pairs"][0]["function_ids"] == ["F2", "F1"]
    graph = read(folder / "local_graph.json")
    assert {e["id"] for e in graph["edges"]} == {"E1", "P1", "P2"}
    assert read(folder / "round-1" / "evidence_map.json") == {
        name: {"E1": "E1", "D1": "D1"} for name in ("base", "bio", "graph")
    }
    assert "weak activity" not in str(graph)
    assert audit_rsi(folder)[0]["functions"] == 2
    task = {"task": 1, "accession": TARGET.accession, "moonprot_id": 7}
    assert extract(tmp_path, task)["prediction"] == "first activity second activity"
    terms = {"GO:0000001": "first activity", "GO:0000002": "second activity"}
    kg = SimpleNamespace(sequence=lambda _: TARGET.sequence, molecular_functions=lambda _: terms)
    assert evaluate(folder, task, kg, Vocabulary(terms))["kg25_accuracy"] == 1
    decision["prediction"]["functions"][0]["evidence"] = ["E99"]
    save(folder / "chair.json", decision)
    with pytest.raises(ValueError, match="Final Chair decision mismatch"):
        audit_rsi(folder)


def test_chair_rejects_private_text_and_source_shortcuts():
    base = initial_state()["harness"]
    for text in ("bio", "graph", "base", TARGET.accession, LESSON["lesson"], " "):
        decision = {
            "next_harness": {**base, "version": 2, "skills": text},
            "prediction": {"functions": [], "pairs": [], "conclusion": "Insufficient."},
        }
        with pytest.raises(ValueError):
            validate_decision(base, {}, decision, TARGET, {"entries": [LESSON]})


def test_chair_can_combine_evidence_across_trials_without_attribution():
    def trial(source, target, label):
        edge = {
            "id": "E1",
            "source": source,
            "target": target,
            "type": "STRING",
            "origin": "global",
        }
        function = {"activity": label, "evidence": ["E1"], "against": ["D1"], "support": "indirect"}
        return {
            "local_graph": {"target": "T", "nodes": [], "edges": [edge]},
            "trajectory": [{"action": "read_document", "id": "D1", "node_id": "T", "offset": 0}],
            "prediction": {"functions": [function]},
        }

    pool = pool_observations(
        {
            "base": trial("T", "A", "one activity"),
            "bio": trial("A", "T", "One activity"),
            "graph": trial("T", "B", "one activity"),
        }
    )
    assert pool["activities"] == {
        "one activity": {"evidence": ["E1", "E2"], "against": ["D1"], "indirect": ["E1", "E2"]}
    }
    assert pool["evidence_map"]["graph"]["E1"] == "E2"
    validate_report(
        pool,
        {
            "functions": [
                {
                    "id": "F1",
                    "activity": "one activity",
                    "support": "indirect",
                    "evidence": ["E1", "E2"],
                    "against": ["D1"],
                }
            ],
            "pairs": [],
            "conclusion": "Combined.",
        },
    )


def test_chair_can_propose_functions_when_constructor_abstains(tmp_path, monkeypatch):
    folder = tmp_path / "task-001"
    chat = Chat("granite")
    chat.windows["granite"] = 131072
    calls = []

    def reply(url, json, timeout):
        import json as codec

        name = json["response_format"]["json_schema"]["name"]
        calls.append(name)
        context = codec.loads(json["messages"][1]["content"])
        if name == "Select":
            result = {
                "goal": "Check target",
                "nodes": [{"node_id": "T", "offset": 0}],
                "edges": ["E1"],
                "expand": [],
            }
        elif name == "Construct":
            result = {
                "functions": [],
                "pairs": [],
                "conclusion": "No proposals.",
                "new_nodes": [],
                "new_edges": [],
            }
        elif name == "Proposal":
            result = {
                "base_version": 1,
                "assessment": "No edits.",
                "experience_used": [],
                "edits": [],
            }
        else:
            assert name == "ChairDecision"
            assert context["final_only"] and not context["activities"]
            function = {
                "id": "F1",
                "activity": "new hypothesis",
                "context": "unknown",
                "support": "tentative",
                "rationale": "Based on prior knowledge.",
            }
            result = {
                "prediction": {
                    "functions": [
                        function,
                        dict(
                            function, id="F2", activity="another activity", evidence=["E18", "E19"]
                        ),
                    ],
                    "pairs": [
                        {"function_ids": ["F1", "F2"], "status": "candidate", "reason": "Distinct."}
                    ],
                    "conclusion": "Two hypotheses.",
                }
            }
        return SimpleNamespace(
            ok=True,
            json=lambda: {
                "choices": [{"message": {"content": codec.dumps(result)}, "finish_reason": "stop"}]
            },
        )

    monkeypatch.setattr(chat.http, "post", reply)
    report = investigate(TARGET, ExampleGraph(), chat, folder, tmp_path / "library.json", rounds=3)
    assert calls == ["Select", "Construct", "Proposal", "Proposal", "ChairDecision"]
    assert report == read(folder / "report.json") == read(folder / "chair.json")["prediction"]
    assert report["functions"][0]["evidence"] == report["functions"][0]["against"] == []
    assert report["functions"][1]["evidence"] == ["E18", "E19"]
    assert audit_rsi(folder)[0]["functions"] == 2


def test_chair_checks_structure_without_requiring_evidence_or_prior_proposals():
    pool = {
        "activities": {
            "activity": {"evidence": ["E1", "D2"], "against": ["D1"], "indirect": ["E1"]},
            "other": {"evidence": ["E2"], "against": [], "indirect": []},
        }
    }
    claim = {
        "id": "F1",
        "activity": "activity",
        "support": "indirect",
        "evidence": ["E1", "D2"],
        "against": ["D1"],
    }
    prediction = {"functions": [claim], "pairs": [], "conclusion": "Reviewed."}
    validate_report(pool, prediction)
    for changes in (
        {"activity": "independent hypothesis"},
        {"evidence": []},
        {"evidence": ["E2"]},
        {"evidence": ["D2"]},
        {"evidence": ["E1", "E1"]},
        {"against": ["D2"]},
    ):
        validate_report(pool, dict(prediction, functions=[{**claim, **changes}]))
    with pytest.raises(ValueError, match="at most once"):
        validate_report(pool, dict(prediction, functions=[claim, dict(claim, id="F2")]))
    with pytest.raises(ValueError, match="Pair must cite"):
        validate_report(pool, dict(prediction, pairs=[{"function_ids": ["F1", "F2"]}]))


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
