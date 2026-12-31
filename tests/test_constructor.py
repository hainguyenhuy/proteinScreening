"""Small offline two-hop graph. No model, database or external records."""

import json
from copy import deepcopy

import pytest
from jsonschema import Draft202012Validator, ValidationError

from screening.constructor import construct, graph_overview, graph_page, validate_run
from screening.llm import Trace


class Graph:
    target = "T"

    def __init__(self):
        self.links = [("T", f"P{i}") for i in range(1, 13)] + [("P1", "B")]
        self.go = [("T", "C"), ("T", "P"), ("P1", "F")]
        self.reads = []

    def summary(self):
        return {"associations": len(self.links), "annotations": len(self.go)}

    def node(self, key):
        aspect = {"C": "GO-Component", "P": "GO-Process", "F": "GO-Function"}
        return {"id": key, "type": aspect[key[3:]] if key.startswith("GO:") else "protein"}

    def neighbors(self, key, offset, limit, kind):
        if kind == "STRING":
            rows = [
                {"source": key, "target": b if a == key else a, "type": kind, "score": 900}
                for a, b in self.links
                if key in (a, b)
            ]
        else:
            rows = [
                {
                    "source": a,
                    "target": "GO:" + b,
                    "type": kind,
                    "label": "term",
                    "aspect": self.node("GO:" + b)["type"],
                }
                for a, b in self.go
                if key in (a, "GO:" + b)
            ]
        return rows[offset : offset + limit]

    def document(self, key):
        self.reads.append(key)
        return {
            **self.node(key),
            "sequence": "Q" * 650,
            "length": 650,
            "function": "hidden answer",
            "pathway": "hidden pathway",
        }


class Chat:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.contexts = []

    def structured(self, role, name, context, schema, log, budget, validate):
        assert role == "constructor"
        assert "hidden" not in json.dumps(context)
        self.contexts.append((name, deepcopy(context)))
        response = next(self.responses)
        Draft202012Validator(schema).validate(response)
        validate(response)
        return response


FIRST = {
    "goal": "Inspect target, partner and GO context.",
    "nodes": [{"node_id": "T", "offset": 0}, {"node_id": "P1", "offset": 0}],
    "edges": ["E1", "E11", "E12"],
    "expand": [{"node_id": "P1", "kind": k, "offset": 0} for k in ("STRING", "ProteinKG25")],
}
SECOND = {
    "goal": "Read the second-hop record and end of the target sequence.",
    "nodes": [{"node_id": "B", "offset": 0}, {"node_id": "T", "offset": 600}],
    "edges": ["E13", "E14"],
    "expand": [],
}
RESULT = {
    "new_nodes": [{"id": "N1", "label": "hypothetical setting", "evidence": ["D1"]}],
    "new_edges": [
        {
            "source": "F1",
            "target": "N1",
            "relation": "possible under",
            "rationale": "Candidate context",
            "evidence": ["E11"],
        }
    ],
    "functions": [
        {
            "id": "F1",
            "activity": "possible role",
            "context": "unknown",
            "support": "tentative",
            "evidence": ["E14", "D4"],
            "against": [],
            "rationale": "Indirect association only",
        }
    ],
    "pairs": [],
    "conclusion": "Further evidence needed.",
}


def test_paginated_constructor_and_trajectory(tmp_path):
    graph = Graph()
    page, terms = graph_overview(graph)["pages"]
    assert page["next_offset"] == 10
    assert len(graph_page(graph, "T", "STRING", 10)["edges"]) == 2
    assert [e["aspect"] for e in terms["edges"]] == ["GO-Component", "GO-Process"]
    chat = Chat(FIRST, SECOND, RESULT)
    log = Trace(tmp_path / "events.jsonl")
    run = construct(chat, graph, {"prompt": "inspect"}, log, steps=2)
    validate_run(run)
    assert graph.reads == ["T", "P1", "B", "T"]
    assert [name for name, _ in chat.contexts] == ["Select", "Select", "Construct"]
    assert chat.contexts[0][1]["documents"] == []
    assert chat.contexts[1][1]["pages"][0]["edges"][0]["id"] == "E1"
    documents = chat.contexts[-1][1]["documents"]
    assert documents[0]["document"]["next_offset"] == 600
    assert len(documents[-1]["document"]["sequence"]) == 50
    local = run["local_graph"]
    edges = {e["id"]: e for e in local["edges"]}
    assert edges["E1"]["score"] == 900 and edges["E1"]["origin"] == "global"
    assert edges["E13"]["target"] == "B"
    assert edges["E14"]["aspect"] == "GO-Function" and edges["E14"]["source"] == "P1"
    assert edges["I1"]["origin"] == edges["P1"]["origin"] == "constructed"
    assert edges["P1"]["source"] == "T" and edges["P1"]["target"] == "F1"
    assert "P2" not in {n["id"] for n in local["nodes"]}
    assert [{"actor": "constructor", **row} for row in run["trajectory"]] == list(
        log.actions.values()
    )
    changed = deepcopy(run)
    changed["local_graph"]["edges"][0]["score"] = 999
    with pytest.raises(ValueError, match="differs"):
        validate_run(changed)
    run["trajectory"].pop(2)
    with pytest.raises(ValueError, match="selection"):
        validate_run(run)


def test_leakage_and_selection_boundaries(tmp_path):
    graph = Graph()
    graph.go.append(("T", "F"))
    with pytest.raises(ValueError, match="molecular function"):
        graph_overview(graph)
    with pytest.raises(ValueError, match="molecular function"):
        graph_page(graph, "GO:F", "ProteinKG25")
    log = Trace(tmp_path / "events.jsonl")
    with pytest.raises(ValueError, match="harness fields"):
        construct(Chat(), Graph(), {"experience": "hidden"}, log)
    for plans in [(dict(FIRST, edges=["E11"]),), (FIRST, dict(SECOND, edges=["E14"]))]:
        with pytest.raises(ValueError, match="Connect"):
            construct(Chat(*plans), Graph(), {}, log)


def test_isolated_target_allows_abstention(tmp_path):
    graph = Graph()
    graph.links, graph.go = [], []
    plan = dict(FIRST, nodes=FIRST["nodes"][:1], edges=[], expand=[])
    answer = dict(RESULT, new_nodes=[], new_edges=[], functions=[])
    run = construct(Chat(plan, answer), graph, {}, Trace(tmp_path / "trace"), steps=1)
    assert run["local_graph"]["edges"] == [] and run["prediction"]["functions"] == []
    validate_run(run)
    answer["functions"] = [dict(RESULT["functions"][0], evidence=["D1"])]
    run = construct(Chat(plan, answer), graph, {}, Trace(tmp_path / "other"), steps=1)
    assert run["local_graph"]["edges"][0]["evidence"] == ["D1"]
    validate_run(run)


def test_constructor_accepts_hypotheses_without_recorded_evidence(tmp_path):
    answer = deepcopy(RESULT)
    for key in ("new_nodes", "new_edges", "functions"):
        del answer[key][0]["evidence"]
    del answer["functions"][0]["against"]
    run = construct(Chat(FIRST, SECOND, answer), Graph(), {}, Trace(tmp_path / "trace"))
    validate_run(run)
    function = run["prediction"]["functions"][0]
    assert function["evidence"] == function["against"] == []
    local = run["local_graph"]
    assert {n["id"] for n in local["nodes"] if n["origin"] == "constructed"} == {"F1", "N1"}
    assert {e["id"] for e in local["edges"] if e["origin"] == "constructed"} == {"P1", "I1"}


def test_constructor_preserves_unverified_references(tmp_path):
    answer = deepcopy(RESULT)
    answer["functions"][0].update(evidence=["E18", "agent knowledge"], against=["E18"])
    answer["new_edges"][0]["evidence"] = ["I1"]
    answer["new_nodes"][0]["evidence"] = ["E2"]
    run = construct(Chat(FIRST, SECOND, answer), Graph(), {}, Trace(tmp_path / "trace"))
    validate_run(run)
    assert run["prediction"]["functions"] == answer["functions"]
    assert run["trajectory"][-2]["new_edges"] == answer["new_edges"]
    assert run["trajectory"][-2]["new_nodes"] == answer["new_nodes"]


@pytest.mark.parametrize(
    "bad",
    [
        {"new_edges": []},
        {"functions": []},
        {"pairs": [{"function_ids": ["F1", "F2"], "status": "supported", "reason": "unsupported"}]},
    ],
)
def test_rejects_disconnected_graphs_and_invalid_pairs(bad, tmp_path):
    with pytest.raises((ValueError, ValidationError)):
        construct(Chat(FIRST, SECOND, dict(RESULT, **bad)), Graph(), {}, Trace(tmp_path / "trace"))


def test_three_selections_reverse_go_and_next_string_page(tmp_path):
    graph = Graph()
    graph.go.append(("P2", "F"))
    expand = [
        {"node_id": "GO:F", "kind": "ProteinKG25", "offset": 0},
        {"node_id": "T", "kind": "STRING", "offset": 10},
    ]
    third = {
        "goal": "Compare a shared term with a distinct STRING neighbor.",
        "nodes": [{"node_id": "P2", "offset": 0}, {"node_id": "P11", "offset": 0}],
        "edges": ["E15", "E16"],
        "expand": [],
    }
    chat = Chat(FIRST, dict(SECOND, expand=expand), third, RESULT)
    run = construct(chat, graph, {}, Trace(tmp_path / "trace"), steps=3)
    validate_run(run)
    selections = [ctx for name, ctx in chat.contexts if name == "Select"]
    assert [s["remaining"] for s in selections] == [2, 1, 0]
    assert [len(s["documents"]) for s in selections] == [0, 2, 4]
    reverse, more = selections[2]["pages"]
    assert [e["id"] for e in reverse["edges"]] == ["E14", "E15"]
    assert reverse["edges"][1]["source"] == "P2"
    assert more["offset"] == 10 and more["edges"][0]["target"] == "P11"
    assert graph.reads == ["T", "P1", "B", "T", "P2", "P11"]
    assert len(run["local_graph"]["edges"]) == 9


def test_repeated_document_page_cannot_get_another_evidence_id(tmp_path):
    graph = Graph()
    repeated = dict(SECOND, nodes=[{"node_id": "T", "offset": 0}])
    with pytest.raises(ValueError, match="Repeated document page"):
        construct(Chat(FIRST, repeated), graph, {}, Trace(tmp_path / "trace"), steps=2)
    assert graph.reads == ["T", "P1"]
