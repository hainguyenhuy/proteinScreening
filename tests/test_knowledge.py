import gzip
from types import SimpleNamespace

import pytest

from screening import prepare
from screening.knowledge import GlobalGraph
from screening.moon_sequences import parse


class Collection(dict):
    def find_one(self, query):
        return self.get(query["_id"])


class KG:
    def terms(self, ac):
        return (
            [
                ("GO:0000001", "CC", "compartment"),
                ("GO:0000002", "BP", "process"),
                ("GO:0000003", "MF", "activity"),
            ]
            if ac in ("A", "B")
            else []
        )


def test_induced_graph_projection_and_documents(tmp_path, monkeypatch):
    paths = [tmp_path / f"{n}.gz" for n in range(3)]
    a, b, c, d, e = nodes = ["1." + s for s in "ABCDE"]
    with gzip.open(paths[0], "wt") as f:
        for i, sid in enumerate(nodes):
            f.write(f">{sid} forbidden annotation\n{'M' * (i + 1)}AA\n")
    with gzip.open(paths[1], "wt") as f:
        for sid in nodes:
            f.write(
                f"{sid}\t{sid[-1]}\tUniProt_AC\n{sid}\tforbidden annotation\tUniProt_DE_RecName_Full\n"
            )
    with gzip.open(paths[2], "wt") as f:
        f.write("protein1 protein2 combined_score\n")
        for left, right in ((a, b), (b, c), (b, d), (c, d), (d, e)):
            f.write(f"{left} {right} 650\n{right} {left} 650\n")
    db = SimpleNamespace(knowledge_graph=Collection(), protein_documents=Collection())

    def write(collection, rows):
        for row in rows:
            collection[row["_id"]] = row

    monkeypatch.setattr(prepare, "write", write)
    monkeypatch.setattr(prepare, "files", lambda _: paths)
    cases = [
        {
            "mid": i + 1,
            "accession": sid[-1],
            "taxon": 1,
            "sequence": "M" * (i + 1) + "AA",
            "ids": [sid],
            "origin": "fixture",
            "mapping": "resolved",
            "pdb": [],
            "af": None,
        }
        for i, sid in enumerate([a, b])
    ]
    prepare.species(db, KG(), "1", cases)
    g = GlobalGraph(db, db.knowledge_graph["moonprot:1"])
    other = GlobalGraph(db, db.knowledge_graph["moonprot:2"])
    assert g.members == {a, b, c, d} and e in other.members
    assert g.summary()["counts"]["string_edges"] == 4
    assert {edge["target"] for edge in g.neighbors(d)} == {b, c}
    assert g.neighbors(a, kind="STRING") == [
        {"source": a, "target": b, "type": "STRING", "score": 650}
    ]
    assert {edge["aspect"] for edge in g.neighbors(a, kind="ProteinKG25")} == {
        "GO-Component",
        "GO-Process",
    }
    assert [edge["source"] for edge in g.neighbors("GO:0000003")] == [b]
    assert [edge["source"] for edge in other.neighbors("GO:0000003")] == [a]
    assert g.neighbors(b, offset=1, limit=1) == g.neighbors(b)[1:2]
    assert g.document(a)["spatial_context"] == ["GO:0000001"]
    assert g.document("GO:0000003") == {"id": "GO:0000003", "type": "GO-Function"}
    assert not any(
        s in str(db.protein_documents) for s in ("forbidden", "activity", "process")
    )
    with pytest.raises(KeyError):
        g.document(e)


def test_sequence_extraction_strips_headers():
    page = "<td>MoonProt ID</td><td>3</td><td>FASTA sequence</td><td>>sp|P00000|hidden OS=some OX=11 SV=1 MAAAAAAACCCCCCCC</td>"
    assert parse(page, 3) == {
        "sequence": "MAAAAAAACCCCCCCC",
        "taxon": "11",
        "accession": "P00000",
        "pdb": None,
    }
    with pytest.raises(ValueError):
        parse(page, 4)


def test_verified_fasta_id_replaces_discordant_accession():
    source = {"mapping": {"requested_accessions": ["old"]}, "protein_id": None}
    fasta = {"sequence": "MQASQ", "accession": "new"}
    references = {
        "old": {"Sequence": "MRC", "Organism (ID)": "2"},
        "new": {"Sequence": "MQASQ", "Organism (ID)": "1"},
    }
    identity = prepare.select_identity(source, fasta, {}, references, KG())
    assert identity == ("new", "MQASQ", "MoonProt", "1", "fasta_exact")
    source["protein_id"] = "old"
    primary = {"old": {"sequence": "MRC"}}
    assert prepare.select_identity(source, fasta, primary, references, KG())[:2] == (
        "old",
        "MRC",
    )


def test_supplement_cannot_overwrite_sequence_or_use_wrong_taxon():
    source = {"mapping": {"requested_accessions": None}, "protein_id": None}
    refs = {"ref": {"Sequence": "MWQ", "Organism (ID)": "42"}}
    result = prepare.select_identity(
        source, {}, {}, refs, KG(), ("ref", 42, "species_reference")
    )
    assert result == ("ref", "MWQ", "UniProt_reference", "42", "species_reference")
    with pytest.raises(ValueError, match="supplemental reference"):
        prepare.select_identity(
            source, {}, {}, refs, KG(), ("ref", 41, "species_reference")
        )
    assert (
        prepare.select_identity(
            source,
            {"sequence": "MWL"},
            {},
            refs,
            KG(),
            ("ref", 42, "species_reference"),
        )[1]
        == "MWL"
    )


def test_resume_detects_new_sequences_and_corrected_accessions():
    t = {
        "sequence": None,
        "accession": None,
        "taxon": 42,
        "origin": None,
        "species": None,
    }
    row = {
        "accession": None,
        "taxon": 42,
        "sequence_source": None,
        "string_version": prepare.VERSION,
        "status": "unresolved",
    }
    assert prepare.current(t, row)
    assert not prepare.current({**t, "sequence": "MWQ"}, row)
    assert not prepare.current({**t, "accession": "P11111"}, row)


@pytest.mark.parametrize(
    "section, value",
    [
        ("structure", {"title": "enzyme function"}),
        ("structure", {"ca_geometry": {"pathway": "secret"}}),
        ("cellular_context", {"hpa": {"main_locations": ["a pathway"]}}),
        ("cellular_context", {"hpa": {"activity": "binding"}}),
    ],
)
def test_nested_descriptions_rejected(section, value):
    from screening.knowledge import validate_document

    doc = prepare.document("protein", "MLW", 42, [], [], {})
    validate_document(doc)
    doc[section].update(value)
    with pytest.raises(ValueError):
        validate_document(doc)


def test_count_excludes_neighbors_outside_the_union():
    import numpy as np

    from screening.verify_dataset import edge_count

    nodes = ["a", "b", "c", "d", "outside"]
    adjacency = {s: np.array(v) for s, v in zip(nodes, [[1], [0, 2], [1, 3, 4], [2]])}
    assert edge_count(adjacency, nodes, {"a", "b", "c"}) == 2
    assert edge_count(adjacency, nodes, {"b", "c"}) == 1
    assert edge_count(adjacency, nodes, {"a", "b", "c", "d"}) == 3
