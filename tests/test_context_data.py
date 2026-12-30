"""Synthetic structures and a fake publication sink. These tests never call external services."""

import gzip
import json
from copy import deepcopy
from math import isclose
from types import SimpleNamespace

import pytest
from Bio.SeqUtils import seq3

from screening import context_data as ctx

QUERY = "ACDEFGHIKLMNPQRSTVWYACDEFGHIKLMNPQRSTVWY"


def atoms(seq, chain="A", start=0):
    for i, aa in enumerate(seq):
        yield (
            f"ATOM  {i + 1:5}  CA  {seq3(aa).upper()} {chain}{i + 1:4}    "
            f"{i + start:8.3f}{0:8.3f}{0:8.3f}"
        )


def test_geometry_excludes_fusion_residues_and_later_models():
    lines = [*atoms("W" * 300 + QUERY + "M" * 30), "ENDMDL", *atoms(QUERY, "B")]
    assert ctx.geometry(lines, QUERY) == ctx.geometry(list(atoms(QUERY)), QUERY)
    shape = ctx.geometry(lines, QUERY)
    assert shape["ca_atoms"] == len(QUERY)
    assert shape["target_coverage"] == 1.0
    assert isclose(shape["ca_radius_gyration_angstrom"], 11.54, abs_tol=0.01)
    assert ctx.geometry(atoms("W" * 60), QUERY) is None


def test_geometry_best_exact_coverage_and_anchor():
    lines = [*atoms("W" * 200 + QUERY[:30]), *atoms(QUERY[:35], "B")]
    shape = ctx.geometry(lines, QUERY)
    assert (shape["chain"], shape["ca_atoms"], shape["target_coverage"]) == (
        "B",
        35,
        0.875,
    )
    assert ctx.geometry(atoms(QUERY[:29]), QUERY) is None
    assert ctx.geometry(atoms(QUERY[:25]), QUERY[:25])["target_coverage"] == 1.0


def test_geometry_mismatch_and_unresolved_positions():
    seq = QUERY + "CLMWMNPLGSAFTQWR"
    shape = ctx.geometry(atoms(QUERY + "XXX" + seq[-10:]), seq)
    assert shape["ca_atoms"] == 50
    assert shape["target_coverage"] == round(50 / len(seq), 6)


@pytest.mark.parametrize(
    "invalid",
    [
        {"pdb": "name"},
        {"chain": "activity"},
        {"ca_atoms": len(QUERY) + 1},
        {"pathway": "forbidden"},
        {"target_coverage": 0.4},
        {"ca_principal_rms_angstrom": [1, 2, float("nan")]},
    ],
)
def test_cache_rejects_unsafe_or_inconsistent_data(tmp_path, monkeypatch, invalid):
    monkeypatch.setattr(ctx, "ROOT", tmp_path)
    shape = dict(pdb="4PL7", **ctx.geometry(atoms(QUERY), QUERY))
    assert ctx.valid_geometry(shape, QUERY)
    path = ctx._path(QUERY)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({**shape, **invalid}))
    assert ctx._cached(QUERY) is None


def test_collect_rebuilds_legacy_cache_once_per_sequence(tmp_path, monkeypatch):
    monkeypatch.setattr(ctx, "ROOT", tmp_path)
    old = tmp_path / "geometry" / f"{ctx.digest(QUERY)}.json"
    old.parent.mkdir(parents=True)
    old.write_text('{"ca_atoms": 377}')
    calls = []

    def fetch(url, timeout):
        calls.append(url)
        content = gzip.compress("\n".join(atoms(QUERY)).encode())
        return SimpleNamespace(content=content, raise_for_status=lambda: None)

    monkeypatch.setattr(ctx.requests, "get", fetch)
    target = {"pdb": ["4PL7"], "sequence": QUERY}
    ctx.collect([target, target])
    ctx.collect([target])
    assert len(calls) == 1
    assert ctx._cached(QUERY)["ca_atoms"] == len(QUERY)
    assert old.exists()


def test_enrichment_only_changes_current_matching_documents(tmp_path, monkeypatch):
    monkeypatch.setattr(ctx, "ROOT", tmp_path)
    monkeypatch.setattr(ctx, "hpa", dict)
    records = []
    docs = {}
    old = {"ca_atoms": 377}
    shape = dict(pdb="4PL7", **ctx.geometry(atoms(QUERY), QUERY))
    ctx.save(ctx._path(QUERY), shape)
    for i, seq in enumerate([QUERY, QUERY + "T", QUERY + "V"]):
        key, sid = f"moonprot:{i}", f"9606.{i}"
        records.append(
            {"target_document": key, "target": sid, "sequence_hash": ctx.digest(seq)}
        )
        for k in (key, sid):
            docs[k] = {
                "_id": k,
                "sequence": seq,
                "structure": {"ca_geometry": deepcopy(old)},
            }
    docs["9606.1"]["sequence"] = "DIFFERENT"
    for k in ("moonprot:2", "9606.2"):
        docs[k]["structure"]["ca_geometry"] = {
            **shape,
            "target_coverage": round(40 / 41, 6),
        }
    written = {}

    def bulk_write(operations, ordered):
        for op in operations:
            where = op._filter
            assert where["type"] == "protein" and where["format"] == ctx.FORMAT
            assert where["sequence"] == docs[where["_id"]]["sequence"]
            if "$unset" in op._doc:
                assert where["structure.ca_geometry"] == old
            written[where["_id"]] = op._doc
        return SimpleNamespace(matched_count=len(operations))

    fake = SimpleNamespace(
        knowledge_graph=SimpleNamespace(find=lambda query, projection: records),
        protein_documents=SimpleNamespace(
            find=lambda query, projection: docs.values(), bulk_write=bulk_write
        ),
    )
    ctx.enrich(fake)
    assert written == {
        "moonprot:0": {"$set": {"structure.ca_geometry": shape}},
        "9606.0": {"$set": {"structure.ca_geometry": shape}},
        "moonprot:1": {"$unset": {"structure.ca_geometry": ""}},
    }
