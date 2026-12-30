"""Offline, synthetic release covering the three overlapping ProteinKG25 files."""

from hashlib import sha256
from zipfile import ZipFile

import pytest

from screening import proteinkg as kg


def release(root, monkeypatch, **overrides):
    files = {
        "protein2id": "P1 0\nP2 1\nP3 2",
        "protein_seq": "MAT\nMAT\nCCC",
        "go2id": "GO:0000001 0\nGO:0000002 1\nGO:0000003 2",
        "go_type": "Function\nComponent\nProcess",
        "go_def": "name: avoid: definition\nsite: avoid\nprocess: avoid",
        "relation2id": "enables 0\npart_of 1\ninvolved_in 2\nNOT|enables 3\nlocated_in 4",
        "protein_go_train_triplet": "0 0 0\n0 1 1",
        "protein_go_valid_triplet": "3\n0 0 0\n0 2 2\n1 3 0",
        "protein_go_test_triplet": "0 4 1\n0 2 2",
    }
    path = root / kg.ARCHIVE
    with ZipFile(path, "w") as z:
        for name, content in (files | overrides).items():
            z.writestr(f"ProteinKG25/{name}.txt", content)
    monkeypatch.setattr(kg, "SHA256", sha256(path.read_bytes()).hexdigest())


def test_union_and_identity(tmp_path, monkeypatch):
    release(tmp_path, monkeypatch)
    assert kg.build(tmp_path) == {"protein": 3, "term": 3, "edge": 5}
    with kg.ProteinKG(tmp_path / kg.INDEX.name) as index:
        assert index.accessions("MAT") == ["P1", "P2"]
        assert index.accessions("MA") == []
        assert index.sequence("P1") == "MAT"
        assert index.sequence("unknown") is None
        assert index.terms("P1") == [
            ("GO:0000001", "MF", "name"),
            ("GO:0000002", "CC", "site"),
            ("GO:0000003", "BP", "process"),
        ]
        assert len(index.relations("P1")) == 4
        assert index.relations("P2") == [("GO:0000001", "MF", "name", "NOT|enables")]
        assert not index.terms("P2")
        assert not index.terms("P3")


@pytest.mark.parametrize("overrides", [
    {"protein2id": "P1 1\nP2 0\nP3 2"},
    {"protein_go_valid_triplet": "2\n0 0 0"},
    {"protein_go_test_triplet": "1 1 5"},
    {"go_type": "Function\nComponent\nother"},
    {"protein_seq": "MAT\nMAT"},
])
def test_malformed_source_keeps_previous_index(tmp_path, monkeypatch, overrides):
    release(tmp_path, monkeypatch, **overrides)
    index = tmp_path / kg.INDEX.name
    index.write_bytes(b"previous")
    with pytest.raises(ValueError):
        kg.build(tmp_path)
    assert index.read_bytes() == b"previous"


def test_unexpected_archive(tmp_path):
    (tmp_path / kg.ARCHIVE).write_bytes(b"invalid")
    with pytest.raises(ValueError, match="SHA-256"):
        kg.build(tmp_path)
