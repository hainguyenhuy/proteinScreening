"""Small deterministic checks of the two loops, with no cluster or API dependencies."""

import json
import re
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from screening.audit import audit_run
from screening.graph import Graph
from screening.harness import TEMPLATE, Toolbox, apply, compile_tree, read_tree
from screening.harness.toolbox import EXCLUDED
from screening.identity import load_target
from screening.llm import Chat, schema_for
from screening.models import (
    COMPONENTS,
    Call,
    ChairChecks,
    Compose,
    Edit,
    GraphPlan,
    Notes,
    PageChecks,
    Plan,
    Prediction,
    Proposal,
    Reflection,
)
from screening.legacy_pipeline import investigate, prior_entries
from screening.storage import Target, compact, feedback_for, target_for
from screening.studies import identifiers, index_row
from tools.catalog import AllTools

SOURCE = read_tree(TEMPLATE)


def sample():
    return Target(
        sequence="ACDEF", accession="P00001", taxon=9606, species="Homo sapiens", gene="DEMO"
    )


def fixture_call(name, args):
    rows = {
        "sequence_properties": {"length": len(args.get("sequence", ""))},
        "string_partners": [{"partner_symbol": "partner", "score": 0.9}],
        "goa_components": {
            "rows": [{"label": "nucleus", "evidence": "direct", "references": ["PMID:12"]}]
        },
        "uniprot_conditions": {
            "rows": [{"value": "cell A", "evidence": "direct", "references": ["PubMed:12"]}]
        },
        "rnainter_interactions": {"interactions": [{"rna_id": "R", "rna": "partner"}]},
    }
    return {"ok": True, "tool": name, "result": rows[name]}


class FixtureChat:
    """Respond to the actual role, using the same JSON contracts as the live adapters."""

    def ask(self, role, mission, context, kind, choices, log, budget):
        log("request", role=role, attempt=0, messages=[{"content": compact(context)}])
        prediction = {
            "hypotheses": [
                {
                    "function": "role in an annotated pathway",
                    "evidence": ["E2"],
                    "conditions": ["E3"],
                    "limitation": "unknown activity link",
                }
            ],
            "gaps": "unknown cell",
        }
        if role in ("explorer", "executor"):
            assert {"experience", "experience_file"}.isdisjoint(context)
            assert context.get("field") != "experience"
        if role in ("agent", "bio", "chair") and kind is not Notes:
            assert context["experience_file"] == "context/library/experience.json"
            if isinstance(context["experience"], list):
                assert context["experience"] == json.loads(
                    (
                        log.path.parent / f"round-{log.round}" / context["experience_file"]
                    ).read_text()
                )
            else:
                assert context["experience"]["page_notes"]
            assert context["harness"] == read_tree(log.path.parent / f"H{log.round}")
        if role != "reflector":
            assert "secret feedback" not in compact(context)
        if kind is Plan:
            assert "context-match" in choices["skills"]
            assert "body" not in context["harness"]["skills"]["context-match"]
            if log.round == 2:
                assert "Seek same-cell evidence" in mission
                assert "joint" in choices["tools"]
                assert "history" not in context
            response = {
                "goal": "obtain evidence",
                "skills": ["context-match"],
                "molecular": {"tool": "sequence_properties", "args": {}},
                "relational": {"tool": "string_partners", "args": {}},
                "conditional": {"tool": "goa_components", "args": {}},
                "calls": [{"tool": "joint", "args": {}}] if log.round == 2 else [],
                "new_script": "joint=rnainter_interactions(limit=2)+uniprot_conditions",
            }
        elif kind is GraphPlan:
            assert "When testing a context" in context["loaded_skills"]["context-match"]
            response = {
                "molecular": ["E1"],
                "relational": ["E2"],
                "conditional": ["E3"],
                "connections": [
                    {
                        "source": "E2",
                        "target": "E3",
                        "relation": "candidate_context",
                        "basis": "co-occurrence unverified",
                    }
                ],
                "gaps": "cell",
            }
        elif role == "executor":
            assert "harness" not in context and "experience" not in context
            assert (
                "candidate_context E3"
                in context["graph_descriptions"]["describe_interactional_graph"]
            )
            response = prediction
        elif kind is Notes:
            response = {"notes": "keep all distinctions"}
        elif role in ("agent", "bio"):
            assert "candidates" not in context
            changes = (
                [
                    ("prompt", "Seek same-cell evidence"),
                    ("tool_guidance", "Check action errors"),
                    ("plugins", "goa_components:limit=2"),
                ]
                if role == "agent"
                else [
                    ("guardrails", "Exclude wrong species"),
                    ("memory", "Context is uncertain"),
                    ("skills", "If localization only, check the relevant tissue"),
                ]
            )
            paths = {
                "prompt": "systemprompt.md",
                "tool_guidance": "tool_descriptions/tool_guidance.md",
                "plugins": "plugin/small-goa.ts",
                "guardrails": "guardrails.md",
                "memory": "LongTermMEMORY.md",
                "skills": "skills/check-tissue/SKILL.md",
            }
            response = {
                "finding": "inspect E3",
                "edits": [
                    {"component": c, "path": paths[c], "value": v, "operation": "add"}
                    for c, v in changes
                ],
            }
            if kind is not Proposal:
                response["checks"] = {
                    key: "ok, examined " + a["action"] for key, a in context["actions"].items()
                }
            if kind is PageChecks:
                response = {"checks": response["checks"]}
        elif role == "chair":
            response = {
                "assessment": "combine",
                "composition": {
                    k: v if log.round == 1 else [] for k, v in choices.get("candidates", {}).items()
                },
                "revisions": [],
            }
            if choices.get("final_round"):
                response.update(flag=[], report=prediction)
            if kind is not Compose:
                response["checks"] = {key: "accept" for key in context["actions"]}
            if kind is ChairChecks:
                response = {"checks": response["checks"]}
        else:
            assert role == "reflector" and kind is Reflection
            assert (log.path.parent / "report.json").exists()
            assert "secret feedback" in compact(context)
            response = {
                "function_checks": {
                    "Function 1": {"function": "partial", "context": "unclear", "basis": "limited"}
                },
                "comparison": "uncertain",
                "studies_used": ["123456"],
                "effect": "confounded",
                "cue": "When evidence is indirect",
                "insight": "Review context",
                "reusable": {"component": "skills", "value": "Verify the observed cell type."},
                "evidence": ["E2", "E3"],
            }
        log("response", role=role, backend="fixture", output=compact(response))
        return kind.model_validate(response)


def test_two_loop_protocol_and_audit(tmp_path):
    target = sample()
    directory = tmp_path / "moonprot-1"
    library = tmp_path / "R.jsonl"

    def feedback():
        assert (directory / "report.json").exists()
        assert not library.exists()
        return {
            "functions": [{"source_label": "Function 1", "description": "secret feedback"}],
            "studies": {
                "papers": [{"pmid": "123456", "source": "test", "title": "secret feedback"}]
            },
        }

    with AllTools() as kit:
        kit.call = fixture_call
        investigate(target, kit, FixtureChat(), directory, library, feedback=feedback)
        assert not prior_entries(library, target)
        assert not prior_entries(library, target.model_copy(update={"accession": "P00002"}))
        second = target.model_copy(update={"accession": "P00002", "sequence": "AAA"})
        investigate(second, kit, FixtureChat(), tmp_path / "moonprot-2", library)
    first, second = audit_run(tmp_path)
    assert first["rounds"][0]["changed"] == list(COMPONENTS)
    checkpoint = json.loads((directory / "H2.json").read_text())
    assert set(checkpoint) == set(COMPONENTS) and checkpoint["scripts"]["joint"][0]["args"] == {
        "limit": 2
    }
    records = json.loads((directory / "round-2.json").read_text())
    assert {"script", "plugin"} <= {a["action"] for a in records["actions"].values()}
    assert all(
        r["checks"].keys() == records["actions"].keys()
        for r in [*records["reviews"].values(), records["chair"]]
    )
    assert first["rounds"][1]["added"] == 2
    assert second["experience_count"] == 1
    assert len(library.read_text().splitlines()) == 1
    assert "Verify the observed cell type." in (tmp_path / "moonprot-2/experience.json").read_text()
    assert read_tree(tmp_path / "moonprot-2/H1") == SOURCE
    graph = json.loads((directory / "graph-2.json").read_text())
    assert len([link for link in graph["links"] if link["to"] == "reference:PMID:12"]) == 2
    assert graph == json.loads((directory / "explorer-graph-2.json").read_text())
    assert records["accepted"]["hypotheses"][0]["function"] == "role in an annotated pathway"
    events = list(map(json.loads, (directory / "events.jsonl").read_text().splitlines()))
    requests = [e for e in events if e["event"] == "request"]
    assert [e["role"] for e in requests if e["role"] == "reflector"] == ["reflector"]
    assert requests[-1]["role"] == "reflector"
    context = json.loads(requests[-1]["messages"][-1]["content"])
    assert context["final"] == json.loads((directory / "report.json").read_text())
    assert context["graph"] == graph
    assert context["adopted_harness"] == json.loads((directory / "H3.json").read_text())
    assert context["study_ids"] == ["123456"]
    assert len(context["history"]) == 2
    for t, item in enumerate(context["history"], 1):
        record = json.loads((directory / f"round-{t}.json").read_text())
        assert "reflector" not in record
        assert ("report" in record["chair"]) == (t == 2)
        assert record["reviews"] == item["reviews"]
        assert record["chair"] == item["chair"]
        assert record["adopted"] == item["adopted"]
        for key, action in record["actions"].items():
            assert context["actions"][key] == action
    unlabeled = (tmp_path / "moonprot-2/events.jsonl").read_text()
    assert "secret feedback" not in unlabeled
    assert all(event.get("role") != "reflector" for event in map(json.loads, unlabeled.splitlines()))
    (directory / "report.json").write_text("{}")
    with pytest.raises(ValueError, match="changed after freeze"):
        audit_run(tmp_path)


def test_conditions_polarity_dedup_and_chair_veto():
    graph = Graph(sample())
    data = {
        "rows": [
            {"label": "nucleus", "evidence": "direct"},
            {"label": "cytoplasm", "negated": True, "evidence": "direct"},
            {"label": "cell A", "evidence": "indirect"},
        ]
    }
    ids = graph.ingest("goa_components", "conditional", {"limit": 3}, data, 1)
    assert graph.ingest("goa_components", "conditional", {"limit": 4}, data, 2) == ids
    graph.ingest("goa_components", "conditional", {"accession": "P00002"}, data, 2)
    graph.ingest("reactome_events", "relational", {}, {"events": [{"name": "process"}]}, 2)
    assert graph.choices()["conditions"] == ["E1"]
    assert graph.choices()["evidence"] == ["E1", "E3", "E7"]
    item = {
        "function": "example",
        "evidence": ["E7"],
        "conditions": ["E1", "E2", "E3"],
        "limitation": "uncertain",
    }
    pred = Prediction(
        hypotheses=[item, {**item, "evidence": ["E99"]}, {**item, "evidence": ["E1"]}], gaps=""
    )
    checked = graph.grounded(pred, graph.view(), lambda *args, **kw: None)
    assert len(checked.hypotheses) == 1
    assert checked.hypotheses[0].conditions == ["E1"]
    visible = set(graph.view()).difference(["E7"])
    assert not graph.grounded(checked, visible, lambda *args, **kw: None).hypotheses
    assert "E7" in graph.choices()["evidence"]


def test_catalog_runtime_and_safe_edits():
    with AllTools() as kit:
        tb = Toolbox(kit, sample())
        assert set(tb.schemas) == {t["name"] for t in kit.list_tools()} - EXCLUDED
        assert (
            tb.arguments(Call(tool="sequence_properties", args={"sequence": "fake"}), [])[
                "sequence"
            ]
            == "ACDEF"
        )
        args = tb.arguments(
            Call(tool="goa_components", args={"limit": 500}), ["direct_only", "small_pages"]
        )
        assert args == {"limit": 2, "accession": "P00001", "evidence": "direct"}
        for script in (
            "bad=external+sequence_properties",
            "bad=pdb_download+sequence_properties",
            "string_partners=sequence_properties+goa_components",
        ):
            with pytest.raises(ValueError):
                apply(SOURCE, Edit(component="scripts", value=script), tb.schemas)
        for forced in ({"overwrite": True}, {"refresh": True}):
            with pytest.raises(ValueError, match="overwrites"):
                tb.arguments(Call(tool="uniprot_conditions", args=forced), [])
        with pytest.raises(ValueError, match="required hts_interactions argument accession"):
            apply(
                SOURCE,
                Edit(
                    component="prompt",
                    value="Use species instead of accession for hts_interactions.",
                ),
                tb.schemas,
            )
        assert SOURCE == read_tree(TEMPLATE)


GREEN = {
    "molecular": {"interpro_domains", "disorder_regions", "pdb_structures", "pocket_prediction"},
    "relational": {"partner_modules", "hts_interactions"},
    "conditional": {"hpa_localization"},
}
# Measured by tools/leakage_audit.py: their output restates the protein's function.
STATES_A_FUNCTION = {"swissprot_get", "uniprot_get", "reactome_events", "reactome_participants", "pdb_entry"}


def test_explorer_offers_the_green_tools_and_none_that_state_a_function():
    with AllTools() as kit:
        tb = Toolbox(kit, sample())
        for layer, names in GREEN.items():
            assert names <= {n for n in tb.schemas if tb.layers[n] == layer}
        assert STATES_A_FUNCTION <= EXCLUDED
        assert not STATES_A_FUNCTION & set(tb.schemas)


def test_new_tools_carry_an_honest_basis_into_the_evidence_records():
    from screening.evidence import records as evidence_records

    graph = Graph(sample())
    rows = {
        "interpro_domains": ("molecular", {"kind": "domain", "start": 4, "end": 152}),
        "disorder_regions": ("molecular", {"kind": "disordered", "start": 1, "end": 5}),
        "pocket_prediction": ("molecular", {"rank": 1, "probability": 0.8}),
        "partner_modules": ("relational", {"module": 1, "members": ["A", "B"]}),
        "hts_interactions": ("relational", {"partner_symbol": "A", "cell_line": "HEK293T"}),
    }
    for tool, (layer, row) in rows.items():
        graph.ingest(tool, layer, {}, [row], 1)
    assert [e["basis"] for e in evidence_records(graph)["edges"]] == [
        "computed from sequence",
        "predicted from sequence",
        "predicted from structure",
        "computed from association scores",
        "affinity purification screen",
    ]


def test_excluded_tools_are_neither_offered_nor_runnable(tmp_path):
    from screening.llm import Trace

    with AllTools() as kit:
        registered = {t["name"] for t in kit.list_tools()}
        assert EXCLUDED <= registered, "A name here no longer exists in the catalog"
        tb = Toolbox(kit, sample())
        layers = ("molecular", "relational", "conditional")
        harness = {"scripts": {}, "plugins": []}
        menu, choices = tb.menu(harness, None), tb.choices(harness, None)
        offered = {label.split("(")[0] for layer in layers for label in menu[layer]}
        assert not offered & EXCLUDED
        assert not set(choices["tools"]) & EXCLUDED
        for layer in layers:
            assert not set(choices[layer]) & EXCLUDED
        # Each layer still has the tools the first batch must choose from.
        assert {"sequence_properties", "string_partners", "uniprot_conditions"} <= offered
        # A script that names a dropped tool is refused when the harness is compiled.
        for name in sorted(EXCLUDED):
            with pytest.raises(ValueError):
                apply(SOURCE, Edit(component="scripts", value=f"bad={name}"), tb.schemas)
        # A direct call fails before it reaches the registry.
        reached = []
        kit.call = lambda name, args: reached.append(name) or {"ok": True, "result": {}}
        log = Trace(tmp_path / "events")
        call = Call(tool="uniprot_get", args={})
        assert tb.invoke(call, harness, Graph(sample()), log, "plan") == []
        assert not reached
        assert tb.actions[-1]["error"]["message"] == "Unknown tool"


def test_collection_separation_and_fasta(tmp_path):
    path = tmp_path / "protein.fa"
    path.write_text(">secret feedback\nacdef\n")
    assert load_target(path) == Target(sequence="ACDEF")
    with pytest.raises(ValidationError):
        Target(sequence="ACD", functions=["secret"])

    def mapping(query, projection):
        assert "functions" not in projection and "references" not in projection
        return {"protein_id": "P00001", "mapping": {"source_taxonomy_id": 9606}}

    db = SimpleNamespace(
        moonprot=SimpleNamespace(find_one=mapping),
        proteins=SimpleNamespace(
            find_one=lambda q, p: {
                "sequence": "ACDEF",
                "sequence_length": 5,
                "gene_name": "DEMO",
                "organism": {"taxonomy_id": 9606, "species": "Homo sapiens"},
            }
        ),
    )
    assert target_for(db, 1) == sample()
    db.moonprot.find_one = lambda q, p: None
    with pytest.raises(ValueError, match="resolved mapping"):
        target_for(db, 1)
    db.moonprot.find_one = lambda q, p: {"functions": ["secret feedback"]}
    (tmp_path / "1.json").write_text('{"moonprot_id":1,"protein_id":"other"}')
    with pytest.raises(ValueError, match="stale"):
        feedback_for(db, 1, "P00001", tmp_path)


def test_publication_identifiers_and_schema():
    assert identifiers({"pmids": None, "text": "12345678, 9876543\nPMID: 12345678\n1.11.1.15"}) == [
        "12345678",
        "9876543",
    ]
    row = {
        "moonprot_id": 1,
        "mapping": {},
        "mapping_status": "unresolved",
        "references": [{"text": "doi:10.3390/ijms222313109"}],
    }
    assert index_row(row, None)["papers"][0]["pmid"] == "34884915"
    schema = schema_for(
        Reflection, {"labels": ["Function 1"], "studies_used": ["123456"], "evidence": ["E1"]}
    )
    assert schema["properties"]["function_checks"]["required"] == ["Function 1"]
    assert schema["properties"]["studies_used"]["items"]["enum"] == ["123456"]
    assert schema_for(Prediction, {"evidence": []})["properties"]["hypotheses"]["maxItems"] == 0


def test_model_validation_retry(monkeypatch, tmp_path):
    from screening.llm import Trace

    chat = Chat("mixed")
    replies = iter(["truncated", '{"hypotheses":[],"gaps":"none"}'])

    def post(url, json, timeout):
        data = {"choices": [{"message": {"content": next(replies)}, "finish_reason": "stop"}]}
        return SimpleNamespace(ok=True, json=lambda: data)

    monkeypatch.setattr(chat.http, "post", post)
    path = tmp_path / "requests"
    assert (
        chat.ask("executor", "test", {}, Prediction, {"evidence": []}, Trace(path)).gaps == "none"
    )
    assert '"event":"invalid_response"' in path.read_text()


def test_no_hidden_calls_on_repeated_plan(tmp_path):
    from screening.llm import Trace

    target = sample()
    graph = Graph(target)
    log = Trace(tmp_path / "events")
    plan = Plan(
        goal="independent evidence",
        new_script="",
        calls=[],
        molecular=Call(tool="sequence_properties", args={}),
        relational=Call(tool="string_partners", args={}),
        conditional=Call(tool="goa_components", args={}),
    )
    with AllTools() as registry:
        registry.call = fixture_call
        toolbox = Toolbox(registry, target)
        log.round = 1
        toolbox.run(plan, compile_tree(SOURCE, toolbox.schemas), graph, log)
        assert len(graph.edges) == 3
        log.round = 2
        toolbox.run(plan, compile_tree(SOURCE, toolbox.schemas), graph, log)
        assert len(graph.edges) == 3
        assert sum(bool(a.get("cached")) for a in toolbox.actions) == 3
        assert len(toolbox.actions) == 6


def test_incomplete_review_blocks_commit_and_feedback(tmp_path):
    class OmitsAction(FixtureChat):
        def ask(self, *args):
            result = super().ask(*args)
            if args[0] == "bio":
                result.checks.pop(next(iter(result.checks)))
            return result

    with AllTools() as kit:
        kit.call = fixture_call
        with pytest.raises(ValueError, match="Incomplete per-action"):
            investigate(
                sample(),
                kit,
                OmitsAction(),
                tmp_path / "task",
                tmp_path / "library",
                1,
                feedback=lambda: pytest.fail("called feedback prematurely"),
            )
    assert not (tmp_path / "task" / "H2.json").exists()
    assert not (tmp_path / "task" / "report.json").exists()


def test_prior_beyond_four_and_paged_review(tmp_path):
    class Paged(FixtureChat):
        def fits(self, role, mission, data, budget):
            if data.get("field") == "experience":
                return len(compact(data["content"])) <= 440
            if role in ("agent", "bio", "chair") and isinstance(data.get("experience"), list):
                return False
            return len(data.get("actions", {})) <= 3

    entries = [
        {
            "accession": f"P{i}",
            "sequence": f"other{i}",
            "cue": f"situation{i}",
            "reusable": {"component": "keep", "value": ""},
            "insight": "remember outcome" * (35 if i == 3 else 1),
        }
        for i in range(7)
    ]
    library = tmp_path / "library"
    library.write_text("".join(compact(e) + "\n" for e in entries))
    directory = tmp_path / "task"
    with AllTools() as kit:
        kit.call = fixture_call
        investigate(sample(), kit, Paged(), directory, library, 1)
    result = audit_run(directory)[0]
    assert result["experience_count"] == 7
    log = directory / "events.jsonl"
    original = log.read_text()
    rows = list(map(json.loads, original.splitlines()))
    readers = set()
    for event in rows:
        if event["event"] != "request":
            continue
        page = json.loads(event["messages"][-1]["content"])
        if page.get("field") == "experience":
            assert page["experience_file"] == "context/library/experience.json"
            readers.add(event["role"])
            if event["role"] == "chair" and page["page"] == 1:
                page["content"] = [{"cue": "altered"}]
                event["messages"][-1]["content"] = compact(page)
    assert readers == {"agent", "bio", "chair"}
    log.write_text("".join(compact(e) + "\n" for e in rows))
    with pytest.raises(ValueError, match="altered experience page"):
        audit_run(directory)
    log.write_text(original)
    record = json.loads((directory / "round-1.json").read_text())
    del record["reviews"]["agent"]["checks"]["R1A2"]
    (directory / "round-1.json").write_text(compact(record))
    with pytest.raises(ValueError, match="per-action"):
        audit_run(directory)


def test_cell_type_conflict_blocks_context_and_cross_link():
    graph = Graph(sample())
    graph.ingest(
        "rnainter_interactions", "relational", {}, {"rows": [{"cell_type": "B", "rna": "R"}]}, 1
    )
    graph.ingest(
        "goa_components", "conditional", {}, {"rows": [{"cell_type": "A", "evidence": "direct"}]}, 1
    )
    link = {
        "source": "E1",
        "target": "E2",
        "relation": "candidate_context",
        "basis": "wrong context",
    }
    plan = GraphPlan(
        molecular=[], relational=["E1"], conditional=["E2"], connections=[link], gaps="missing"
    )
    assert graph.build(1, plan)["rejected"] == [link]
    pred = Prediction(
        hypotheses=[
            {
                "function": "association",
                "evidence": ["E1"],
                "conditions": ["E2"],
                "limitation": "no bridge",
            }
        ],
        gaps="",
    )
    checked = graph.grounded(pred, graph.view(), lambda *a, **kw: None)
    assert not checked.hypotheses[0].conditions
    with pytest.raises(ValueError, match="selection"):
        graph.build(2, plan.model_copy(update={"molecular": ["E1"]}))


def test_edit_replacement_removal_and_script_boundaries():
    with AllTools() as kit:
        tb = Toolbox(kit, sample())
        for value in (
            "bad=__import__('os')",
            "bad=goa_components(limit=eval('5'))",
            "bad=goa_components(accession='P12345')",
            "bad=goa_components(unknown=1)",
        ):
            with pytest.raises(ValueError):
                apply(SOURCE, Edit(component="scripts", value=value), tb.schemas)
        h = apply(
            SOURCE,
            Edit(component="prompt", operation="replace", value="Focus on discrepancies"),
            tb.schemas,
        )
        assert h["systemprompt.md"] == "Focus on discrepancies\n" and h != SOURCE
        h = apply(h, Edit(component="plugins", operation="remove", value="deduplicate"), tb.schemas)
        assert "plugin/deduplicate.ts" not in h and "plugin/deduplicate.ts" in SOURCE
        with pytest.raises(ValueError):
            apply(h, Edit(component="plugins", value="conditional:overwrite=true"), tb.schemas)


def test_learned_tool_can_consume_a_prior_step_and_stop_if_missing(tmp_path):
    from screening.llm import Trace
    from screening.models import Batch

    trace = Trace(tmp_path / "events")
    with AllTools() as kit:
        toolbox = Toolbox(kit, sample())
        graph = Graph(sample())
        invoked = []

        def call(name, args):
            invoked.append((name, args))
            if name == "pdb_structures":
                return {"ok": True, "result": [{"pdb_id": "1ABC", "chains": ["A"]}]}
            return {"ok": True, "result": {"files": []}}

        kit.call = call
        harness = apply(
            SOURCE,
            Edit(
                component="scripts",
                value='follow=pdb_structures+pdb_download(pdb_id="$prev.pdb_id")',
            ),
            toolbox.schemas,
        )
        batch = Batch(goal="trace pathway", calls=[Call(tool="follow", args={})], new_script="")
        compiled = compile_tree(harness, toolbox.schemas)
        toolbox.run(batch, compiled, graph, trace)
        assert invoked[1][1]["pdb_id"] == "1ABC"
        step = compiled["scripts"]["follow"][1]
        assert step["args"]["pdb_id"] == "$prev.pdb_id"
        empty = apply(
            harness,
            Edit(
                component="scripts",
                operation="replace",
                value='follow=pdb_structures+pdb_download(pdb_id="$prev.absent")',
            ),
            toolbox.schemas,
        )
        toolbox.run(batch, compile_tree(empty, toolbox.schemas), graph, trace)
        assert len(invoked) == 2
        assert list(trace.actions.values())[-1]["action"] == "script_stopped"


def test_plan_schema_matches_catalog_arguments():
    with AllTools() as kit:
        toolbox = Toolbox(kit, sample())
        schema = schema_for(Plan, toolbox.choices(compile_tree(SOURCE, toolbox.schemas)))

        def mapping(spec):
            return {
                c["properties"]["tool"]["const"]: c["properties"]["args"] for c in spec["anyOf"]
            }

        choices = mapping(schema["$defs"]["Call"])
        assert set(choices) == set(toolbox.schemas) | {"context_check"}
        assert "sequence" not in choices["sequence_properties"]["properties"]
        assert not choices["sequence_properties"]["required"]
        assert choices["string_partners"]["properties"]["network"]["enum"] == ["functional", "physical"]
        assert "pdb_id" in choices["pdb_download"]["required"]
        assert "goa_components" in mapping(schema["properties"]["conditional"])
        assert "goa_components" not in mapping(schema["properties"]["relational"])


def test_reviewer_schema_binds_the_component_to_its_file():
    variants = schema_for(Proposal, {})["$defs"]["Edit"]["anyOf"]
    paths = {}
    for variant in variants:
        fields = variant["properties"]
        assert set(variant["required"]) == {"component", "path", "operation", "value"}
        paths[fields["component"]["const"]] = fields["path"]
    assert set(paths) == set(COMPONENTS) | {"keep"}
    assert paths["tool_guidance"]["const"] == "tool_descriptions/tool_guidance.md"
    assert re.fullmatch(paths["skills"]["pattern"], "skills/context-match/SKILL.md")
    assert re.fullmatch(paths["scripts"]["pattern"], "scripts/context_check.py")
    assert re.fullmatch(paths["plugins"]["pattern"], "plugin/deduplicate.ts")
    assert not re.fullmatch(paths["skills"]["pattern"], "context-match/SKILL.md")
    assert not re.fullmatch(paths["scripts"]["pattern"], "scripts/../other.py")


def test_frozen_report_cannot_get_credit_for_omitted_context():
    from screening.models import checked_comparison

    checks = {"A": {"function": "matched", "context": "matched", "basis": "in graph"}}
    labels = [{"source_label": "A", "localization": "cell A"}]
    scoring = checked_comparison(checks, labels, [{"conditions": []}])
    assert scoring["A"]["context"] == "missed"
    assert checks["A"]["context"] == "matched"
    assert checked_comparison(checks, labels, [])["A"]["function"] == "missed"
    assert checked_comparison(checks, labels, [{"conditions": ["E1"]}]) == checks


def test_related_requires_observed_partner_and_cannot_support_target_context(tmp_path):
    from screening.llm import Trace

    with AllTools() as kit:
        graph = Graph(sample())
        toolbox = Toolbox(kit, sample())
        log = Trace(tmp_path / "log")

        def args_schema():
            calls = schema_for(Plan, toolbox.choices(compile_tree(SOURCE, toolbox.schemas), graph))[
                "properties"
            ]["conditional"]["anyOf"]
            return next(
                c["properties"]["args"]["properties"]
                for c in calls
                if c["properties"]["tool"]["const"] == "goa_components"
            )

        assert "related" not in args_schema()
        graph.ingest(
            "intact_interactions",
            "relational",
            {},
            {
                "records": [
                    {
                        "a": {"identifier": "uniprotkb:P00001"},
                        "b": {"identifier": "uniprotkb:P00002"},
                        "interaction_id": "example",
                        "negative": False,
                    }
                ]
            },
            1,
        )
        assert args_schema()["related"]["enum"] == ["E1"]

        def observe(name, args):
            assert args["related"]["accession"] == "P00002"
            return {
                "ok": True,
                "result": {
                    "subject": {"observed_accession": "P00002", "related": True},
                    "rows": [{"cell_type": "B", "evidence": "direct"}],
                },
            }

        kit.call = observe
        ids = toolbox.invoke(
            Call(tool="goa_components", args={"related": "E1"}),
            compile_tree(SOURCE, toolbox.schemas),
            graph,
            log,
            "plan",
        )
        assert ids == ["E2"] and not graph.choices()["conditions"]
        graph.edges["E1"]["review"] = "flagged"
        assert "related" not in args_schema()


def test_only_explorer_extends_graph_and_only_final_chair_reports(tmp_path):
    task = tmp_path / "task"
    with AllTools() as kit:
        kit.call = fixture_call
        investigate(sample(), kit, FixtureChat(), task, tmp_path / "library", rounds=2)
    events = list(map(json.loads, (task / "events.jsonl").read_text().splitlines()))
    assert {e["role"] for e in events if e["event"] == "request"} == {
        "explorer", "executor", "agent", "bio", "chair"
    }
    for t in (1, 2):
        graph = json.loads((task / f"graph-{t}.json").read_text())
        assert graph == json.loads((task / f"explorer-graph-{t}.json").read_text())
        assert len(graph["builds"]) == t
        assert all(link.get("author", "explorer") == "explorer" for link in graph["links"])
        record = json.loads((task / f"round-{t}.json").read_text())
        assert ("report" in record["chair"]) == (t == 2)
        assert ("accepted" in record) == (t == 2)
    assert not (task / "reflection.json").exists()
    assert not (tmp_path / "library").exists()


def test_screen_transfer_on_write_and_legacy_read(tmp_path):
    from screening.legacy_pipeline import screen_lesson

    entry = {
        "accession": "P23396",
        "sequence": "OTHER",
        "cue": "For multiple roles, seek evidence.",
        "insight": "Check direct support for each role.",
        "reusable": {
            "component": "tool_guidance",
            "value": "search for evidence of NF-kappaB-mediated transcription roles in ribosomal proteins",
        },
    }
    library = tmp_path / "library"
    library.write_text(compact(entry) + "\n")
    prior = prior_entries(library, sample())
    assert prior[0]["edit"]["component"] == "keep"
    assert prior[0]["insight"] == entry["insight"]
    entry["reusable"]["value"] = "Search for a distinct regulatory function in the pathway."
    feedback = [{"description": "A distinct regulatory function in the pathway"}]
    assert screen_lesson(entry, feedback)["reusable"]["component"] == "keep"
    assert screen_lesson(entry, []) == entry


def test_reviewers_edit_isolated_files_with_same_experience(tmp_path):
    from screening.harness import write_tree

    template = tmp_path / "custom"
    custom = {**SOURCE, "LongTermMEMORY.md": "From a custom template."}
    write_tree(template, custom)
    task = tmp_path / "task"
    library = tmp_path / "R.jsonl"
    general = {
        "accession": "P12345",
        "sequence": "OTHER",
        "cue": "When localizations differ",
        "insight": "Keep contexts separate",
        "effect": "confounded",
        "reusable": {
            "component": "guardrails",
            "path": "guardrails.md",
            "value": "Check the cell type.",
        },
    }
    library.write_text(compact(general) + "\n")
    with AllTools() as kit:
        kit.call = fixture_call
        investigate(sample(), kit, FixtureChat(), task, library, harness_dir=template)
    first = read_tree(task / "H1")
    second = read_tree(task / "H2")
    assert first == custom
    assert read_tree(template) == custom
    context = task / "round-1" / "context"
    assert read_tree(context / "harness") == first
    assert read_tree(task / "round-2" / "context" / "harness") == second
    for role, file in (
        ("agent1", "systemprompt.md"),
        ("bio1", "guardrails.md"),
        ("explorer1", "scripts/joint.py"),
    ):
        proposal = context / "pool" / role
        proposed = read_tree(proposal / "harness")
        assert {k for k in proposed if proposed[k] != first.get(k)} == {file}
        assert file in (proposal / "changes.diff").read_text()
    assert "def run(tools)" in second["scripts/joint.py"]
    assert "goa_components:limit=2" in second["plugin/small-goa.ts"]
    assert "If localization only" in second["skills/check-tissue/SKILL.md"]
    adopted = (task / "round-1" / "adopted.diff").read_text()
    assert "systemprompt.md" in adopted
    assert "-From a custom template.\n\\ No newline at end of file\n+" in adopted
    assert (context / "library" / "INDEX.md").read_text().count(general["cue"]) == 1
    assert audit_run(task)[0]["experience_count"] == 1
    report = (task / "review.md").read_text()
    assert "round-1/context/pool/agent1/changes.diff" in report
    assert "round-1/context/library/experience.json" in report
    log = task / "events.jsonl"
    original = log.read_text()
    rows = list(map(json.loads, original.splitlines()))
    for event in rows:
        if event["event"] == "request" and event["role"] == "explorer":
            for private in (general["cue"], general["insight"], general["reusable"]["value"]):
                assert private not in compact(event["messages"])
    first_request = next(e for e in rows if e["event"] == "request" and e["role"] == "explorer")
    message = first_request["messages"][-1]
    data = json.loads(message["content"])
    data["experience"] = [general]
    message["content"] = compact(data)
    log.write_text("".join(compact(e) + "\n" for e in rows))
    with pytest.raises(ValueError, match="prior experience sent outside the reviewers"):
        audit_run(task)
    rows = list(map(json.loads, original.splitlines()))
    for event in rows:
        if event["round"] == 2 and event["event"] == "request" and event["role"] == "explorer":
            message = event["messages"][-1]
            data = json.loads(message["content"])
            if data.get("loaded_skills"):
                data["loaded_skills"]["context-match"] = "Changed instructions"
                message["content"] = compact(data)
    log.write_text("".join(compact(e) + "\n" for e in rows))
    with pytest.raises(ValueError, match="wrong loaded skill contents"):
        audit_run(task)
    log.write_text(original)
    assert (task / "round-1" / "context" / "library" / "experience.json").read_bytes() == (
        task / "experience.json"
    ).read_bytes()
    (context / "library" / "experience.json").write_text("[]")
    with pytest.raises(ValueError, match="review experience"):
        audit_run(task)


@pytest.mark.parametrize(
    ("component", "path", "value"),
    [
        ("memory", "systemprompt.md", "Change agent"),
        ("memory", "../library/experience.json", "Override"),
        ("prompt", "/tmp/other.md", "Bypass"),
        ("skills", "skills/../SKILL.md", "Escape"),
        (
            "skills",
            "skills/wrong/SKILL.md",
            "---\nname: other\ndescription: Bad name\n---\nMismatch",
        ),
        ("scripts", "scripts/unsafe.py", "def run(tools):\n    import os"),
        ("plugins", "plugin/run.ts", "export default {}; process.exit()"),
    ],
)
def test_unsafe_or_mismatched_file_edits_are_rejected(component, path, value):
    with AllTools() as kit, pytest.raises(ValueError):
        apply(
            SOURCE,
            Edit(component=component, path=path, value=value),
            Toolbox(kit, sample()).schemas,
        )


def test_harness_directory_validates_and_does_not_overwrite(tmp_path):
    from screening.harness import write_tree

    folder = tmp_path / "harness"
    write_tree(folder, SOURCE)
    with pytest.raises(FileExistsError):
        write_tree(folder, SOURCE)
    (folder / "systemprompt.md").unlink()
    with pytest.raises(ValueError, match="Missing required"):
        read_tree(folder)
    (folder / "systemprompt.md").symlink_to(folder / "guardrails.md")
    with pytest.raises(ValueError, match="symlink"):
        read_tree(folder)


def test_chair_can_update_one_skill_without_touching_other_skills():
    with AllTools() as kit:
        catalog = Toolbox(kit, sample()).schemas
        path = "skills/check-sources/SKILL.md"
        with pytest.raises(ValueError, match="No matching file"):
            apply(
                SOURCE,
                Edit(component="skills", path=path, operation="replace", value="Check"),
                catalog,
            )
        added = apply(SOURCE, Edit(component="skills", path=path, value="Verify source."), catalog)
        updated = apply(
            added,
            Edit(
                component="skills",
                path=path,
                operation="replace",
                value="Check independent sources.",
            ),
            catalog,
        )
        assert (
            compile_tree(updated, catalog)["skills"]["check-sources"]["body"]
            == "Check independent sources."
        )
        assert (
            apply(
                updated, Edit(component="skills", path=path, operation="remove", value=""), catalog
            )
            == SOURCE
        )
