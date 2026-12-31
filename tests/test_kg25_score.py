"""Offline checks for the joint graph cohort, reports and post-freeze scoring."""

import csv
import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from screening import cohort, experiment, kg25_score, proteinkg
from screening.cohort import read
from screening.kg25_score import Vocabulary, compare, summarize
from screening.pipeline import audit_rsi
from screening.storage import Target, save

TERMS = {
    "GO:0000001": "First activity",
    "GO:0000002": "Second activity",
    "GO:0000003": "Other activity",
    "GO:0000004": "Ambiguous label",
    "GO:0000005": "ambiguous label",
}
REF = dict(list(TERMS.items())[:2])


def test_strict_set_overlap():
    vocab = Vocabulary(TERMS)
    assert vocab.resolve("second activity (GO:0000002)") == "GO:0000002"
    assert vocab.resolve("first activity (GO:0000002)") is None
    assert vocab.resolve("ambiguous label") is None
    assert vocab.resolve("No evidence of GO:0000001") is None
    assert vocab.resolve("GO:9999999") is None
    assert vocab.resolve("first") is None
    row = compare(
        [" FIRST_activity. ", "GO:0000001", "other activity", "new", "New"],
        REF,
        vocab,
    )
    assert row["matched_go_ids"] == ["GO:0000001"]
    assert row["prediction_count"] == 3
    assert row["unmapped_count"] == 1
    assert row["kg25_accuracy"] == 1 / 4
    assert row["relaxed_kg25_accuracy"] == 1 / 2
    assert row["precision"] == 1 / 3 and row["recall"] == 1 / 2
    full = compare(list(REF), REF, vocab)
    missing = compare(["first activity"], {}, vocab)
    abstention = compare([], REF, vocab)
    assert missing["kg25_accuracy"] is None and abstention["kg25_accuracy"] == 0
    assert summarize([missing], 1)["kg25_accuracy"] is None
    summary = summarize([row, full, missing, abstention], 5)
    assert summary["relaxed_kg25_accuracy"] == summary["recall"] == 0.5
    assert missing["relaxed_kg25_accuracy"] is None
    assert summary["scored"] == 3
    assert summary["abstentions"] == 1
    assert summary["any_match_rate"] == 2 / 3
    assert summary["exact_match_rate"] == 1 / 3
    assert summary["kg25_accuracy"] == pytest.approx(1.25 / 3)


class Graph:
    target = "T"

    def __init__(self, mid):
        self.row = {
            "status": "isolated" if mid == 1 else "mapped",
            "source_mapping": "resolved",
            "counts": {
                "first_hop": 1,
                "string_edges": 1,
                "protein_go_edges": int(mid != 2),
            },
        }
        self.mid = mid

    def neighbors(self, key, offset=0, limit=1, kind=None):
        if self.mid == 3 or kind != "STRING":
            return []
        return [{"source": key, "target": "B", "type": kind, "score": 900}]

    def node(self, key):
        return {"id": key, "type": "protein"}

    def summary(self):
        return self.row

    def document(self, key):
        return {**self.node(key), "sequence": "MMA"}


class Cursor(list):
    def sort(self, key, direction):
        return sorted(self, key=lambda r: r[key])


class Chat:
    mode = "granite"

    def __init__(self):
        self.calls = []
        self.editing_domain = None

    def structured(self, role, name, context, schema, log, budget, validate=None):
        self.calls.append(name)
        # No KG25 gold label or metric is ever used in a prompt, including reflection.
        assert "Second activity" not in json.dumps(context)
        assert "kg25_accuracy" not in json.dumps(context)
        if name == "Reflection":
            assert len(context["ground_truth"]) == 2
            return {"changes": []}
        assert "held out" not in json.dumps(context)
        if name in ("Proposal", "ChairDecision"):
            if name == "Proposal":
                version = context["base"]["harness"]["version"]
                edit = {"component": "skills", "instruction": "Trace each activity to a record."}
                change = version == 1 and role == f"{self.editing_domain}_rsi"
                result = {
                    "base_version": version,
                    "assessment": "Improve tracing." if change else "No change needed.",
                    "experience_used": [],
                    "edits": [edit] if change else [],
                }
            else:
                assert set(context["proposals"]) == {"bio", "graph"}
                trials = context["trials"]
                result = {"prediction": {"functions": [], "pairs": [], "conclusion": "Abstain."}}
                if context["final_only"]:
                    assert list(trials) == ["base"]
                    assert context["remaining_inspections"] == 0
                    assert schema["required"] == ["prediction"]
                else:
                    assert list(trials) == ["base", self.editing_domain]
                    result["next_harness"] = trials[self.editing_domain]["harness"]
            Draft202012Validator(schema).validate(result)
            validate(result)
            return result
        if name == "Select":
            return {
                "goal": "inspect",
                "edges": ["E1"],
                "nodes": [{"node_id": "T", "offset": 0}],
                "expand": [],
            }
        assert name == "Construct"
        return {
            "functions": [
                {
                    "id": "F1",
                    "activity": "First activity",
                    "context": "unknown",
                    "support": "tentative",
                    "evidence": ["D1"],
                    "against": [],
                    "rationale": "trial",
                }
            ],
            "pairs": [],
            "conclusion": "test",
            "new_nodes": [],
            "new_edges": [],
        }


@pytest.fixture
def cohort_run(tmp_path, monkeypatch):
    # 1 isolated, 2 no GO edges, 3 no STRING neighbor, 4 sequence mismatch,
    # 5 no reference MF, 6 eligible, 7 duplicates 6, 8 eligible.
    targets = {
        i: Target(sequence="MA" + letter, accession=f"AC{i}")
        for i, letter in enumerate("ACDEFGGH", 1)
    }
    kg = SimpleNamespace(
        sequence=lambda ac: "AAA" if ac == "AC4" else targets[int(ac[2:])].sequence,
        molecular_functions=lambda ac: {} if ac == "AC5" else REF,
        function_vocabulary=lambda: TERMS,
    )
    cursor = Cursor(
        {
            "moonprot_id": i,
            "protein_id": t.accession,
            "mapping": {},
            "mapping_status": "resolved",
            "references": [{"text": "reference"}],
            "functions": [
                {"description": "held out <A>"},
                {"description": "second, long\nrecord"},
            ],
        }
        for i, t in targets.items()
    )
    db = SimpleNamespace(moonprot=SimpleNamespace(find=lambda *_: cursor))
    chat = Chat()
    monkeypatch.setattr(experiment, "database", lambda: nullcontext(db))
    monkeypatch.setattr(experiment, "INDEX", tmp_path / "index.sqlite")
    experiment.INDEX.touch()
    monkeypatch.setattr(experiment, "Chat", lambda _: chat)
    for module in (experiment, kg25_score):
        monkeypatch.setattr(module, "ProteinKG", lambda: nullcontext(kg))
    monkeypatch.setattr(cohort, "ROOT", tmp_path / "absent")
    monkeypatch.setattr(cohort, "target_for", lambda db, mid: targets[mid])
    for module in (experiment, cohort):
        monkeypatch.setattr(module, "lookup", lambda db, target, mid: Graph(mid))
    return chat


@pytest.mark.parametrize("editing_domain", [None, "bio", "graph"])
def test_empty_reviews_finalize_and_advance_to_next_protein(tmp_path, cohort_run, editing_domain):
    root = tmp_path / "run"
    root.mkdir()
    cohort_run.editing_domain = editing_domain
    experiment.run(None, root, 3, proteins=2)
    baseline = ["Select", "Construct"]
    reviews = ["Proposal", "Proposal"]
    finish = baseline + reviews + ["ChairDecision", "Reflection"]
    first = baseline + reviews + baseline + ["ChairDecision"] if editing_domain else []
    assert cohort_run.calls == first + finish * 2
    assert read(root / "kg25_metrics.json")["scored"] == 2
    assert read(root / "kg25_metrics.json")["abstentions"] == 2
    reports = audit_rsi(root)
    assert [r["constructor_runs"] for r in reports] == [3 if editing_domain else 1, 1]
    for index in (1, 2):
        folder = root / f"task-{index:03d}"
        last = 2 if editing_domain and index == 1 else 1
        complete = read(folder / "complete.json")
        assert complete["round_limit"] == 3 and complete["stop_reason"] == "no_edits"
        assert complete["passes"] == last and complete["revisions"] == last - 1
        assert not (folder / f"round-{last + 1}").exists()
        assert not (folder / f"H{last + 1}.json").exists()
        for domain in ("bio", "graph"):
            branch = folder / f"round-{last}" / domain
            assert read(branch / "proposal.json")["edits"] == []
            assert not (branch / "trajectory.json").exists()
        harness = read(folder / f"H{last}.json")
        assert harness["version"] == (2 if editing_domain else 1)
        assert read(folder / "chair.json")["next_harness"] == harness
        assert read(folder / "experience_after.json")["harness"] == harness
        assert read(folder / "report.json")["conclusion"] == "Abstain."
    assert (
        read(root / "task-002" / "H1.json")
        == read(root / "task-001" / "chair.json")["next_harness"]
    )
    cohort_run.calls.clear()
    experiment.run(None, root, 3, proteins=2)
    assert not cohort_run.calls


def test_command_resume_and_rescore(tmp_path, monkeypatch, cohort_run):
    root = tmp_path / "run"
    monkeypatch.setattr(
        sys,
        "argv",
        ["experiment", "--proteins", "2", "--rounds", "0", "--out", str(root)],
    )
    experiment.main()
    assert [t["moonprot_id"] for t in read(root / "manifest.json")] == [6, 8]
    assert cohort_run.calls == ["Select", "Construct", "Reflection"] * 2
    summary = read(root / "kg25_metrics.json")
    assert summary["scored"] == 2 and summary["kg25_accuracy"] == 0.5
    assert len(read(root / "experience.json")["observations"]) == 2
    assert "Second activity" not in (root / "experience.json").read_text()
    with (root / "function_comparison.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert rows[0]["relaxed_kg25_accuracy"] == rows[0]["recall"] == "0.5"
    assert (
        "Relaxed KG25 Accuracy 50.00%"
        in (root / "function_comparison.html").read_text()
    )
    assert rows[0]["moonprot_functions"] == "held out <A>\nsecond, long\nrecord"
    assert rows[0]["predicted_functions"] == "First activity"
    assert "Second activity" in rows[0]["kg25_functions"]
    assert "held out &lt;A&gt;" in (root / "function_comparison.html").read_text()
    experiment.main()
    assert len(cohort_run.calls) == 6
    assert read(root / "kg25_metrics.json") == summary
    with pytest.raises(ValueError, match="Protein count changed"):
        experiment.run(None, root, 0, proteins=1)
    (root / "task-002" / "complete.json").unlink()
    assert kg25_score.score_run(root)["completed"] == 1
    save(root / "task-001" / "target.json", {"accession": "AC6", "sequence": "A"})
    assert kg25_score.score_run(root)["scored"] == 0
    save(root / "task-001" / "target.json", {"accession": "wrong", "sequence": "A"})
    with pytest.raises(ValueError, match="disagree"):
        kg25_score.score_run(root)


def test_shortfall_stops_before_llm(tmp_path, cohort_run):
    with pytest.raises(ValueError, match="found only 2"):
        experiment.run(None, tmp_path, 0, proteins=3)
    assert not cohort_run.calls
    assert not (tmp_path / "cohort" / "manifest.json").exists()


def test_kg25_only_positive_molecular_functions():
    index = object.__new__(proteinkg.ProteinKG)
    index.relations = lambda ac: [
        ("GO:0000001", "MF", "First activity", "enables"),
        ("GO:0000001", "MF", "First activity", "enables"),
        ("GO:0000002", "MF", "Second activity", "NOT|enables"),
        ("GO:0000003", "CC", "compartment", "located_in"),
        ("GO:0000004", "BP", "process", "involved_in"),
    ]
    assert index.molecular_functions("AC6") == {"GO:0000001": "First activity"}
