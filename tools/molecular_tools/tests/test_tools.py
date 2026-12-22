"""Small offline fixtures exercise the agent contract without network access."""

import gzip
import json
from unittest.mock import Mock

import pytest
from requests import Timeout

from tools.molecular_tools import MolecularTools
from tools.molecular_tools.setup_data import build_index


@pytest.fixture
def kit(tmp_path):
    with MolecularTools(tmp_path) as api:
        api.session.get = Mock(side_effect=AssertionError("Unexpected network access"))
        yield api


def success(kit, tool_name, **args):
    response = kit.call(tool_name, args)
    assert response["ok"], response
    json.dumps(response, allow_nan=False)
    return response["result"]


def test_discovery(kit):
    specs = kit.list_tools()
    assert len({s["name"] for s in specs}) == len(specs) == 18
    json.dumps(specs)
    for s in specs:
        assert s["description"] and s["output_schema"]
        assert not s["input_schema"]["additionalProperties"]
        assert set(s["input_schema"].get("required", [])) <= s["example"].keys()
        assert kit._tools[s["name"]].inputs.model_validate(s["example"])


@pytest.mark.parametrize(
    "name,args,code",
    [
        ("close", {}, "not_found"),
        ("uniprot_get", {"accession": "../../bad"}, "invalid_input"),
        ("pdb_download", {"pdb_id": "4HHB", "url": "unused"}, "invalid_input"),
        ("structure_summary", {"file": "../outside.cif"}, "invalid_input"),
        ("faiss_search", {"name": "../outside", "query": [1]}, "invalid_input"),
        ("sequence_properties", {"sequence": "M", "ph": 15}, "invalid_input"),
        ("sequence_properties", {"sequence": "MX"}, "invalid_data"),
        ("swissprot_get", {"identifier": "P69905"}, "not_found"),
        ("faiss_create", {"name": "vec", "identifiers": ["a"], "embeddings": [[0, 0]]}, "invalid_data"),
        (
            "faiss_create",
            {"name": "vec", "identifiers": ["a", "b"], "embeddings": [[1], [2, 3]]},
            "invalid_data",
        ),
        (
            "faiss_create",
            {"name": "vec", "identifiers": ["a", "a"], "embeddings": [[1], [2]]},
            "invalid_data",
        ),
    ],
)
def test_invalid_calls(kit, name, args, code):
    response = kit.call(name, args)
    assert not response["ok"] and response["error"]["code"] == code


def test_network_error(kit):
    kit.session.get.side_effect = Timeout("Request timed out")
    response = kit.call("uniprot_get", {"accession": "P69905"})
    assert response["error"]["code"] == "network_error"


def test_sequence_and_missing_value(kit, tmp_path):
    values = success(kit, "sequence_properties", sequence=" a L\nA")
    assert values["length"] == 3 and sum(values["fractions"].values()) == pytest.approx(1)
    assert values["counts"]["A"] == 2
    path = tmp_path / "aaindex" / "aaindex1"
    path.parent.mkdir()
    path.write_text(
        "H TEST000001\nD sample\nI A/L R/K N/M D/F C/P Q/S E/T G/W H/Y I/V\n"
        "  1 2 3 4 5 6 7 8 9 10\n  NA 12 13 14 15 16 17 18 19 20\n//\n"
    )
    profile = success(kit, "aaindex_profile", index_id="TEST000001", sequence="ALV")
    assert profile["scores"] == [1, None, 20] and profile["mean"] == 10.5
    assert success(kit, "aaindex_profile", index_id="TEST000001", sequence="L")["mean"] is None


def test_bad_archive_does_not_replace_index(tmp_path):
    target = tmp_path / "index"
    target.write_bytes(b"previous")
    archive = tmp_path / "partial.gz"
    archive.write_bytes(gzip.compress(b"ID   incomplete"))
    with pytest.raises(ValueError, match="Incomplete"):
        build_index(archive, target, "test", "test")
    assert target.read_bytes() == b"previous"


def test_sifts_insertion_gap_and_reverse_lookup(kit, tmp_path):
    path = tmp_path / "sifts" / "1abc.xml.gz"
    path.parent.mkdir()
    path.write_bytes(
        gzip.compress(b"""<entry xmlns="urn:test">
      <residue>
        <crossRefDb dbSource="PDB" dbResNum="12A" dbResName="MET" dbChainId="B"/>
        <crossRefDb dbSource="UniProt" dbResNum="19" dbResName="M" dbAccessionId="P69905"/>
        <residueDetail>Not_Observed</residueDetail>
      </residue>
      <residue><crossRefDb dbSource="PDB" dbResNum="13" dbResName="GLY" dbChainId="B"/></residue>
    </entry>""")
    )
    forward = success(kit, "sifts_map", pdb_id="1ABC", chain="B", pdb_residue="12A")
    assert forward["mappings"][0]["observed"] is False
    reverse = success(kit, "sifts_map", pdb_id="1ABC", accession="P69905", uniprot_position=19)
    assert forward == reverse
    assert success(kit, "sifts_map", pdb_id="1ABC", pdb_residue="13")["total"] == 0


def test_structure_and_neighbors(kit, tmp_path):
    path = tmp_path / "structures" / "short.pdb"
    path.parent.mkdir()
    path.write_text(
        "ATOM      1  CA  GLY A   1       0.000   0.000   0.000  1.00 10.00           C  \n"
        "ATOM      2  CA  ALA B   2A      3.000   4.000   0.000  1.00 10.00           C  \n"
        "HETATM    3  O   HOH C   3       1.000   0.000   0.000  1.00 10.00           O  \nEND\n"
    )
    page = success(kit, "structure_atoms", file=path.name, offset=1, limit=1)
    assert page["total"] == 3 and page["atoms"][0]["residue"] == "2A"
    assert page["atoms"][0]["xyz_angstrom"] == [3, 4, 0]
    neighbors = success(kit, "residue_neighbors", file=path.name, chain="A", residue="1")
    assert len(neighbors) == 1 and neighbors[0]["distance_angstrom"] == 5
    assert neighbors[0]["chain"] == "B"


def test_persistent_faiss(kit, tmp_path):
    args = {"name": "vec", "identifiers": ["a", "b"], "embeddings": [[3, 4], [0, -1]]}
    assert success(kit, "faiss_create", **args)["count"] == 2
    assert not kit.call("faiss_create", args)["ok"]
    with MolecularTools(tmp_path) as other:
        hits = success(other, "faiss_search", name="vec", query=[6, 8], k=10)
        assert [h["identifier"] for h in hits] == ["a", "b"]
        assert [h["cosine_similarity"] for h in hits] == pytest.approx([1, -0.8])
        success(other, "faiss_create", **{**args, "identifiers": ["c", "d"]}, overwrite=True)
    assert success(kit, "faiss_search", name="vec", query=[0, -1], k=1)[0]["identifier"] == "d"
    assert not kit.call("faiss_search", {"name": "vec", "query": [1]})["ok"]
