"""Opt-in end-to-end checks with the source services and the local data."""

import json
import os

import pytest

from tools.molecular_tools import MolecularTools
from tools.molecular_tools.common import DATA


def call(kit, tool_name, **args):
    response = kit.call(tool_name, args)
    assert response["ok"], response
    json.dumps(response, allow_nan=False)
    return response["result"]


@pytest.mark.skipif(
    not (DATA / "swissprot" / "swissprot.sqlite").exists(), reason="Run setup_data first"
)
def test_downloaded_data():
    manifest = json.loads((DATA / "manifest.json").read_text())
    with MolecularTools() as kit:
        record = call(kit, "swissprot_get", identifier="HBA_HUMAN")
        assert record == call(kit, "swissprot_get", identifier="p69905")
        assert record["reviewed"] and record["release"] == manifest["swissprot"]["release"]
        assert record["length"] == len(record["sequence"]) == 142
        assert "4HHB" in record["pdb_ids"]
        assert record["domains_and_motifs"][0]["start"] == 2
        assert record["domains_and_motifs"][0]["end"] == 142
        scales = call(kit, "aaindex_search", limit=1000)
        assert scales["total"] == manifest["aaindex1"]["records"] == len(scales["matches"])
        for item in scales["matches"]:
            scale = call(kit, "aaindex_get", index_id=item["index_id"])
            assert len(scale["values"]) == 20
        scores = call(kit, "aaindex_profile", sequence="AL", index_id="KYTJ820101")
        assert scores["scores"] == [1.8, 3.8]


@pytest.mark.skipif(
    os.getenv("MOLECULAR_LIVE") != "1", reason="Set MOLECULAR_LIVE=1 for live services and DSSP"
)
def test_hemoglobin_end_to_end(tmp_path):
    # Use an empty cache to actually exercise downloads.
    with MolecularTools(tmp_path) as kit, MolecularTools(DATA) as local:
        results = call(
            kit, "uniprot_search", query="gene_exact:HBA1 AND organism_id:9606 AND reviewed:true"
        )
        assert "P69905" in {r["accession"] for r in results["matches"]}
        live = call(kit, "uniprot_get", accession="P69905")
        reviewed = call(local, "swissprot_get", identifier="P69905")
        assert live["sequence"] == reviewed["sequence"]
        assert live["domains_and_motifs"][0]["start"] == 2
        entry = call(kit, "pdb_entry", pdb_id="4hhb")
        assert "HEM" in entry["bound_components"] and "1" in entry["assembly_ids"]
        file = call(kit, "pdb_download", pdb_id="4HHB")["file"]
        summary = call(kit, "structure_summary", file=file)
        assert summary["nonwater_hetero_groups"]["HEM"] == 4
        assert sum(summary["amino_acids_by_chain"].values()) == 574
        assert call(kit, "dssp_assign", file=file)["total"] == 574
        assembly = call(kit, "pdb_download", pdb_id="4HHB", assembly_id=1)
        assert len(call(kit, "structure_summary", file=assembly["file"])["amino_acids_by_chain"]) == 4
        rows = call(kit, "sifts_map", pdb_id="4HHB", chain="A", pdb_residue="1")
        row = rows["mappings"][0]
        assert (row["accession"], row["uniprot_position"], row["observed"]) == ("P69905", 2, True)
        model = call(kit, "alphafold_download", accession="P69905")
        assert len(model["plddt"]) == len(model["residue_numbers"]) == live["length"]
        assert call(kit, "structure_summary", file=model["file"])["amino_acids_by_chain"]["A"] == 142
