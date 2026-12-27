"""Offline contracts for STRING partner modules and the BioPlex screen."""

import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest
import requests

from tools.interactional_tools import InteractionalTools
from tools.interactional_tools.setup_data import build_bioplex, check_bioplex
from tools.interactional_tools.sources import BIOPLEX_COLUMNS


@pytest.fixture
def kit(tmp_path):
    with InteractionalTools(tmp_path) as obj:
        obj.session.get = Mock(side_effect=AssertionError("unexpected GET"))
        obj.session.post = Mock(side_effect=AssertionError("unexpected POST"))
        yield obj


def response(body):
    r = requests.Response()
    r.url = "https://example.test/"
    r.status_code = 200
    r._content = json.dumps(body).encode()
    return r


def edge(a, b, escore=0.0, dscore=0.0, tscore=0.0):
    return {
        "stringId_A": "9606." + a,
        "stringId_B": "9606." + b,
        "preferredName_A": a,
        "preferredName_B": b,
        "ncbiTaxonId": "9606",
        "nscore": 0,
        "fscore": 0,
        "pscore": 0,
        "ascore": 0,
        "escore": escore,
        "dscore": dscore,
        "tscore": tscore,
        "score": 0.99,
    }


def test_partner_modules_split_partners_by_how_they_link_to_each_other(kit):
    network = [
        *(edge("T", name, escore=0.9) for name in "ABCDE"),
        edge("A", "B", escore=0.9),
        edge("C", "D", escore=0.9),
        # F reaches the target only through text mining and curated databases.
        edge("T", "F", dscore=0.95, tscore=0.95),
        edge("E", "F", escore=0.9),
    ]
    kit.session.post = Mock(return_value=response(network))
    rows = kit.call("partner_modules", {"identifier": "9606.T", "limit": 8})["result"]
    assert [(r["module"], sorted(r["members"])) for r in rows] == [
        (1, ["A", "B"]),
        (2, ["C", "D"]),
        (0, ["E"]),
    ]
    assert all(r["strength_to_target"] >= 0.6 for r in rows)
    assert rows[0]["density"] == 1.0 and rows[2]["internal_links"] == 0
    assert "F" not in json.dumps(rows), (
        "A partner without a retained link to the target is not a partner"
    )
    data = kit.session.post.call_args.kwargs["data"]
    assert kit.session.post.call_args.args[0].endswith("/network")
    assert (
        data["identifiers"] == "9606.T"
        and data["add_nodes"] == 30
        and data["required_score"] == 600
    )


def test_partner_modules_without_a_string_record_is_empty(kit):
    kit.session.post = Mock(return_value=response([]))
    assert (
        kit.call("partner_modules", {"identifier": "Q0QER9", "taxon": 10090})["result"]
        == []
    )


TABLE = '"' + '"\t"'.join(BIOPLEX_COLUMNS) + '"\n'


def write_table(path, rows):
    lines = [
        '"{}"\t"{}"\t"{}"\t"{}"\t"{}"\t"{}"\t{}\t{}\t{}\n'.format(*r) for r in rows
    ]
    path.write_text(TABLE + "".join(lines))


@pytest.fixture
def bioplex(tmp_path):
    folder = tmp_path / "bioplex"
    folder.mkdir()
    a, b = folder / "a.tsv", folder / "b.tsv"
    write_table(
        a,
        [
            (1, 2, "P11111", "Q22222-2", "AAA", "BBB", 0, 0, 0.99),
            (1, 3, "P11111", "P33333", "AAA", "CCC", 0, 0, 0.60),
            (4, 4, "P44444", "P44444", "DDD", "DDD", 0, 0, 0.95),
        ],
    )
    write_table(b, [(1, 2, "P11111", "Q22222-2", "AAA", "BBB", 0, 0, 0.97)])
    for path in (a, b):
        check_bioplex(path)
    build_bioplex({"HEK293T": a, "HCT116": b}, folder / "bioplex.sqlite")
    return folder


def test_bioplex_index_stores_each_pair_in_both_directions(bioplex):
    with closing(sqlite3.connect(bioplex / "bioplex.sqlite")) as db:
        rows = db.execute(
            "SELECT accession, partner_accession FROM edges ORDER BY 1, 2"
        ).fetchall()
    assert ("Q22222", "P11111") in rows, (
        "The isoform suffix is removed from the queried side only"
    )
    assert rows.count(("P44444", "P44444")) == 1, "A self interaction is stored once"


def test_bioplex_rejects_a_table_with_other_columns(tmp_path):
    path = tmp_path / "x.tsv"
    path.write_text('"a"\t"b"\n"1"\t"2"\n')
    with pytest.raises(ValueError, match="Unexpected BioPlex table"):
        check_bioplex(path)


def test_hts_interactions_report_cell_line_and_probability(bioplex):
    with InteractionalTools(bioplex.parent) as api:
        rows = api.call("hts_interactions", {"accession": "P11111"})["result"]
        assert [
            (r["partner_symbol"], r["cell_line"], r["probability"]) for r in rows
        ] == [
            ("BBB", "HEK293T", 0.99),
            ("BBB", "HCT116", 0.97),
            ("CCC", "HEK293T", 0.6),
        ]
        assert rows[0]["partner_accession"] == "Q22222-2", (
            "The partner keeps its isoform"
        )
        only = api.call(
            "hts_interactions", {"accession": "p11111", "cell_line": "HCT116"}
        )
        assert [r["partner_symbol"] for r in only["result"]] == ["BBB"]
        strong = api.call(
            "hts_interactions", {"accession": "P11111", "min_probability": 0.98}
        )
        assert [r["probability"] for r in strong["result"]] == [0.99]
        assert api.call("hts_interactions", {"accession": "P03069"})["result"] == []
        assert (
            api.call("hts_interactions", {"accession": "P11111", "cell_line": "HeLa"})[
                "error"
            ]["code"]
            == "invalid_input"
        )


def test_hts_interactions_ask_for_the_setup_when_the_index_is_missing(kit):
    reply = kit.call("hts_interactions", {"accession": "P11111"})
    assert (
        reply["error"]["code"] == "not_found"
        and "--only bioplex" in reply["error"]["message"]
    )
