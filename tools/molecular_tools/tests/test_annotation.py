"""Offline contracts for the domain, disorder, structure-coverage and pocket tools."""

import json
from unittest.mock import Mock

import pytest
import requests

from tools._common import DATA
from tools.molecular_tools import MolecularTools
from tools.molecular_tools.pockets import parse_pockets


@pytest.fixture
def kit(tmp_path):
    with MolecularTools(tmp_path) as api:
        api.session.get = Mock(side_effect=AssertionError("Unexpected network access"))
        yield api


def reply(body, status=200):
    r = requests.Response()
    r.status_code = status
    r.url = "https://example.test/"
    r._content = b"" if body is None else json.dumps(body).encode()
    return r


def entry(accession, name, kind, fragments, signatures, length=400):
    return {
        "metadata": {
            "accession": accession,
            "name": name,
            "type": kind,
            "member_databases": signatures,
            "go_terms": [
                {"identifier": "GO:0016491", "name": "oxidoreductase activity"}
            ],
        },
        "proteins": [
            {
                "protein_length": length,
                "entry_protein_locations": [
                    {"fragments": [{"start": s, "end": e} for s, e in fragments]}
                ],
            }
        ],
    }


def test_interpro_returns_regions_and_uncovered_stretches_without_names_or_go_terms(
    kit,
):
    body = {
        "results": [
            entry(
                "IPR000002",
                "Test family",
                "family",
                [(5, 300)],
                {"panther": {"PTHR1": "x"}},
            ),
            entry(
                "IPR000001",
                "Test domain",
                "domain",
                [(10, 50), (60, 80)],
                {"pfam": {"PF1": "y"}},
            ),
        ]
    }
    kit.session.get = Mock(return_value=reply(body))
    rows = kit.call("interpro_domains", {"accession": "P30041"})["result"]
    assert [(r["kind"], r["start"], r["end"]) for r in rows] == [
        ("family", 5, 300),
        ("domain", 10, 80),
        ("not_covered", 301, 400),
    ]
    assert rows[1]["segments"] == ["10-50", "60-80"] and rows[1]["signatures"] == [
        "pfam:PF1"
    ]
    dumped = json.dumps(rows)
    assert "GO:" not in dumped and "oxidoreductase" not in dumped
    assert "Test family" not in dumped and "Test domain" not in dumped, (
        "A family name states the function"
    )
    assert all("name" not in row for row in rows)
    assert kit.session.get.call_args.args[0].endswith("/P30041")


@pytest.mark.parametrize("response", [reply(None, 204), reply({}, 404)])
def test_interpro_without_entries_is_an_empty_result(kit, response):
    kit.session.get = Mock(return_value=response)
    assert kit.call("interpro_domains", {"accession": "Q0QER9"}) == {
        "ok": True,
        "tool": "interpro_domains",
        "result": [],
    }


def test_mobidb_keeps_predictions_and_drops_curated_fields(kit):
    body = {
        "localization": ["Lysosome"],
        "processing": {"names": ["Required and sufficient for targeting to lysosome"]},
        "curated-disorder-disprot": {"regions": [[1, 134]]},
        "curated-lip-dibs": {"regions": [[101, 134]]},
        "prediction-disorder-th_50": {"regions": [[1, 3], [20, 40]]},
        "prediction-lip-anchor": {"regions": [[60, 70]]},
        "prediction-low_complexity-seg": {"regions": [[100, 120]]},
        "prediction-plddt-alphafold": {"scores": [0.9] * 140 + [0.3] * 10 + [0.9] * 10},
    }
    kit.session.get = Mock(return_value=reply(body))
    rows = kit.call("disorder_regions", {"accession": "P03069"})["result"]
    assert [(r["kind"], r["start"], r["end"]) for r in rows] == [
        ("disordered", 20, 40),
        ("linear_interaction_peptide", 60, 70),
        ("low_complexity", 100, 120),
        ("low_confidence_structure", 141, 150),
    ], "A region under 5 residues is noise, and curated regions are never returned"
    assert "Lysosome" not in json.dumps(rows) and "targeting" not in json.dumps(rows)


def test_mobidb_prefers_the_priority_prediction(kit):
    body = {
        "prediction-disorder-priority": {"regions": [[10, 30]]},
        "prediction-disorder-th_50": {"regions": [[50, 90]]},
    }
    kit.session.get = Mock(return_value=reply(body))
    rows = kit.call("disorder_regions", {"accession": "P03069"})["result"]
    assert [(r["start"], r["predictor"]) for r in rows] == [(10, "disorder-priority")]


def test_pdb_structures_groups_chains_and_treats_404_as_empty(kit):
    row = {
        "experimental_method": "X-ray diffraction",
        "resolution": 2.0,
        "unp_start": 1,
        "unp_end": 224,
        "coverage": 1.0,
    }
    body = {
        "P1": [
            {**row, "pdb_id": "1prx", "chain_id": "A"},
            {**row, "pdb_id": "1prx", "chain_id": "B"},
            {**row, "pdb_id": "5b6m", "chain_id": "A", "resolution": None},
        ]
    }
    kit.session.get = Mock(return_value=reply(body))
    rows = kit.call("pdb_structures", {"accession": "P30041"})["result"]
    assert [(r["pdb_id"], r["chains"]) for r in rows] == [
        ("1PRX", ["A", "B"]),
        ("5B6M", ["A"]),
    ]
    assert rows[1]["resolution_angstrom"] is None
    kit.session.get = Mock(return_value=reply({}, 404))
    assert kit.call("pdb_structures", {"accession": "Q9FJD0"})["result"] == []


POCKETS = """name     ,  rank,   score, probability, sas_points, surf_atoms,   center_x,   center_y,   center_z, residue_ids, surf_atom_ids
pocket1  ,     1,   20.98,       0.802,        105,         49,     6.7374,    -1.5429,    -0.5368, A_100 A_12 A_122 A_9, 80 83 86
pocket2  ,     2,    2.87,       0.073,         40,         26,     7.0997,    -3.4598,    14.5910, B_5 A_34, 62 63
"""


def test_p2rank_predictions_are_parsed_with_residues_in_order(tmp_path):
    path = tmp_path / "x_predictions.csv"
    path.write_text(POCKETS)
    first, second = parse_pockets(path, "alphafold")
    assert first["rank"] == 1 and first["probability"] == 0.802
    assert (
        first["residues"] == ["A:9", "A:12", "A:100", "A:122"]
        and first["residue_count"] == 4
    )
    assert first["center_angstrom"] == [6.7374, -1.5429, -0.5368]
    assert second["residues"] == ["A:34", "B:5"] and second["profile"] == "alphafold"


def test_pocket_prediction_reports_a_missing_install_and_bad_paths(kit, tmp_path):
    (tmp_path / "structures").mkdir()
    (tmp_path / "structures" / "x.cif").write_text("data_x\n")
    reply_ = kit.call("pocket_prediction", {"file": "x.cif"})
    assert (
        reply_["error"]["code"] == "not_found"
        and "setup_pockets" in reply_["error"]["message"]
    )
    assert (
        kit.call("pocket_prediction", {"file": "../x.cif"})["error"]["code"]
        == "invalid_input"
    )
    assert (
        kit.call("pocket_prediction", {"file": "missing.cif"})["error"]["code"]
        == "not_found"
    )


@pytest.mark.skipif(
    not (DATA / "p2rank" / "p2rank" / "prank").is_file()
    or not (DATA / "structures" / "AF-P04406-F1-model_v6.cif").is_file(),
    reason="Needs the P2Rank install and the GAPDH AlphaFold model",
)
def test_p2rank_finds_the_nad_site_of_gapdh():
    with MolecularTools(DATA) as api:
        top = api.call(
            "pocket_prediction", {"file": "AF-P04406-F1-model_v6.cif", "limit": 1}
        )["result"][0]
    assert top["probability"] > 0.5 and {"A:12", "A:13", "A:14"} <= set(top["residues"])


def test_interpro_retries_its_own_timeout(kit, monkeypatch):
    monkeypatch.setattr("tools.molecular_tools.annotation.time.sleep", lambda s: None)
    body = {
        "results": [
            entry("IPR1", "x", "domain", [(1, 100)], {"pfam": {"PF1": "x"}}, length=100)
        ]
    }
    kit.session.get = Mock(side_effect=[reply({}, 408), reply({}, 408), reply(body)])
    rows = kit.call("interpro_domains", {"accession": "P68104"})["result"]
    assert [(r["kind"], r["start"], r["end"]) for r in rows] == [("domain", 1, 100)]
    assert kit.session.get.call_count == 3
    kit.session.get = Mock(return_value=reply({}, 408))
    assert (
        kit.call("interpro_domains", {"accession": "P68104"})["error"]["code"]
        == "network_error"
    )
    assert kit.session.get.call_count == 3, (
        "A persistent timeout is reported after three tries"
    )


def test_interpro_reads_every_page_of_a_protein_with_many_entries(kit):
    first = {
        "next": "https://example.test/next",
        "results": [
            entry("IPR1", "a", "domain", [(1, 50)], {"pfam": {"PF1": "a"}}, length=300)
        ],
    }
    second = {
        "next": None,
        "results": [
            entry(
                "IPR2", "b", "repeat", [(60, 120)], {"smart": {"SM1": "b"}}, length=300
            )
        ],
    }
    kit.session.get = Mock(side_effect=[reply(first), reply(second)])
    rows = kit.call("interpro_domains", {"accession": "P68104"})["result"]
    assert [(r["kind"], r["start"], r["end"]) for r in rows] == [
        ("domain", 1, 50),
        ("repeat", 60, 120),
        ("not_covered", 121, 300),
    ]
    first_call, second_call = kit.session.get.call_args_list
    assert first_call.kwargs["params"] == {"page_size": 50}
    assert second_call.args[0] == "https://example.test/next"
