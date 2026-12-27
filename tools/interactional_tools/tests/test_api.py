"""Offline contracts for the live clients."""

import gzip
import json
from unittest.mock import Mock

import pytest
import requests

from tools.interactional_tools import InteractionalTools
from tools.interactional_tools.encode import bed_rows
from tools.interactional_tools.networks import combine, parse_mitab


@pytest.fixture
def kit(tmp_path):
    with InteractionalTools(tmp_path) as obj:
        obj.session.get = Mock(side_effect=AssertionError("unexpected GET"))
        obj.session.post = Mock(side_effect=AssertionError("unexpected POST"))
        yield obj


def response(body, status=200):
    r = requests.Response()
    r.url = "https://example.test/"
    r.status_code = status
    r.headers["Content-Type"] = "application/json"
    r._content = json.dumps(body).encode()
    return r


def test_catalog(kit):
    tools = kit.list_tools()
    json.dumps(tools)
    assert len({x["name"] for x in tools}) == len(tools) == 14
    for spec in tools:
        assert spec["description"] and spec["output_schema"]
        assert not spec["input_schema"]["additionalProperties"]
        kit._tools[spec["name"]].inputs.model_validate(spec["example"])


@pytest.mark.parametrize(
    "tool,args",
    [
        ("encode_peaks", {"file_id": "../../file"}),
        ("encode_experiments", {"symbol": "FUS", "assay": "RNA-seq"}),
        ("reactome_participants", {"event_id": "../any"}),
        ("intact_interactions", {"accession": "*:*"}),
        ("string_partners", {"identifier": "FUS", "min_score": 400}),
        ("trrust_regulation", {"symbol": "FUS", "direction": "left"}),
        ("rnainter_interactions", {"symbol": "FUS", "evidence": "x"}),
        ("gencode_overlap", {"chrom": "chr1", "start": 0, "end": 5, "assembly": "GRCh38"}),
        ("gencode_lookup", {"query": "FUS", "species": "other"}),
    ],
)
def test_rejects_invalid_input(kit, tool, args):
    assert kit.call(tool, args)["error"]["code"] == "invalid_input"


PARTNER = {
    "stringId_A": "9606.A",
    "stringId_B": "9606.B",
    "preferredName_A": "a",
    "preferredName_B": "b",
    "score": 0.88,
    "ncbiTaxonId": 9606,
    "escore": 0.5,
    "ascore": 0,
}


def string_hit(string_id, name, taxon):
    return {"stringId": string_id, "preferredName": name, "ncbiTaxonId": taxon}


def posted(kit):
    return [call.kwargs["data"] for call in kit.session.post.call_args_list]


def test_string_channels_exclude_text_mining_and_databases(kit):
    row = {**PARTNER, "score": 0.999, "escore": 0.9, "ascore": 0.5, "dscore": 0.95, "tscore": 0.9}
    kit.session.post = Mock(return_value=response([row]))
    hit = kit.call("string_partners", {"identifier": "9606.A", "min_score": 0.8})["result"][0]
    assert set(hit["evidence"]) == {
        "neighborhood",
        "gene_fusion",
        "cooccurrence",
        "coexpression",
        "experiments",
    }
    assert hit["evidence"]["experiments"] == 0.9 and hit["evidence"]["coexpression"] == 0.5
    assert hit["score"] == combine([None, None, None, 0.5, 0.9]) < 0.999
    assert posted(kit)[0]["required_score"] == 800
    assert posted(kit)[0]["limit"] == 30, "Extra rows fill the page after rescoring"
    assert len(posted(kit)) == 1, "A STRING ID needs no lookup"


def test_string_rows_that_rest_on_literature_are_dropped(kit):
    literature = {
        **PARTNER,
        "stringId_B": "9606.C",
        "score": 0.95,
        "escore": 0,
        "dscore": 0.9,
        "tscore": 0.9,
    }
    kit.session.post = Mock(return_value=response([literature, PARTNER]))
    rows = kit.call("string_partners", {"identifier": "9606.A", "min_score": 0.4})["result"]
    assert [r["partner_id"] for r in rows] == ["9606.B"]


def test_combine_reproduces_published_string_scores():
    """Values for PRDX6 with GSTP1 and GPX4 as STRING published them."""
    assert combine([0, 0, 0, 0.352, 0.806, 0.9, 0.451]) == 0.992
    assert combine([0, 0, 0, 0.202, 0.544, 0.9, 0.545]) == 0.981
    assert combine([None, 0, 0, 0, 0]) == 0.041, "Without evidence only the prior remains"


def test_string_accession_is_resolved_before_partners(kit):
    kit.session.post = Mock(
        side_effect=[
            response([string_hit("9606.ENSP1", "FUS", 9606)]),
            response([PARTNER]),
        ]
    )
    reply = kit.call("string_partners", {"identifier": "P35637", "taxon": 9606})
    lookup, partners = posted(kit)
    assert reply["ok"] and len(reply["result"]) == 1
    assert lookup["identifiers"] == "P35637" and lookup["species"] == 9606
    assert partners["identifiers"] == "9606.ENSP1" and partners["species"] == 9606


def test_string_strain_taxon_is_retried_for_an_accession(kit):
    # STRING knows S. cerevisiae as 4932 and rejects the strain taxon 559292 with HTTP 400.
    unknown = response({"Error": "unknown organism"}, 400)
    kit.session.post = Mock(
        side_effect=[
            unknown,
            response([string_hit("4932.YEL009C", "GCN4", 4932)]),
            response([{**PARTNER, "ncbiTaxonId": 4932}]),
        ]
    )
    reply = kit.call("string_partners", {"identifier": "P03069", "taxon": 559292})
    rejected, retry, partners = posted(kit)
    assert reply["ok"] and reply["result"][0]["taxon"] == 4932
    assert rejected["species"] == 559292 and "species" not in retry
    assert partners["identifiers"] == "4932.YEL009C" and partners["species"] == 4932


def test_string_resolve_uses_the_same_strain_retry(kit):
    kit.session.post = Mock(
        side_effect=[
            response({"Error": "unknown organism"}, 400),
            response([string_hit("4932.YEL009C", "GCN4", 4932)]),
        ]
    )
    reply = kit.call("string_resolve", {"identifier": "P03069", "taxon": 559292})
    assert reply["ok"] and reply["result"][0]["string_id"] == "4932.YEL009C"


def test_string_symbol_is_not_retried_without_a_species(kit):
    # A symbol exists in many species. Searching all of them could return the wrong protein.
    kit.session.post = Mock(side_effect=[response({"Error": "unknown organism"}, 400)])
    reply = kit.call("string_partners", {"identifier": "GCN4", "taxon": 559292})
    assert not reply["ok"] and len(posted(kit)) == 1


def test_string_without_a_record_is_an_empty_result(kit):
    kit.session.post = Mock(side_effect=[response([])])
    reply = kit.call("string_partners", {"identifier": "Q0QER9", "taxon": 10090})
    assert reply == {"tool": "string_partners", "ok": True, "result": []}
    assert len(posted(kit)) == 1, "No partner request for an unknown protein"


def test_string_symbol_needs_an_exact_name_match(kit):
    kit.session.post = Mock(side_effect=[response([string_hit("9606.ENSP2", "FUSL", 9606)])])
    reply = kit.call("string_partners", {"identifier": "FUS", "taxon": 9606})
    assert reply["ok"] and reply["result"] == []
    assert len(posted(kit)) == 1


def test_intact_preserves_negative_records():
    fields = ["-"] * 42
    fields[0:2] = ["uniprotkb:P35637", "intact:EBI-5"]
    fields[4] = "uniprotkb:FUS(gene name)"
    fields[8] = "pubmed:123|doi:abc"
    fields[21] = 'psi-mi:"MI:0320"(RNA)'
    fields[35] = "true"
    row = parse_mitab("\t".join(fields))
    assert row["negative"] and row["a"]["gene"] == "FUS"
    assert "RNA" in row["b"]["molecule_type"] and len(row["publications"]) == 2
    with pytest.raises(ValueError):
        parse_mitab("Bad response")


def test_encode_zero_hits_and_network_failure(kit):
    kit.session.get = Mock(side_effect=[response({"total": 0, "@graph": []}, 404), response({}, 403)])
    args = {"symbol": "FUS", "assay": "eCLIP"}
    assert kit.call("encode_experiments", args)["result"]["total"] == 0
    assert kit.call("encode_experiments", args)["error"]["code"] == "network_error"


def test_encode_pagination(kit):
    rows = [
        {"accession": ac, "assay_title": "eCLIP", "target": {"label": "FUS"}} for ac in ("one", "two")
    ]
    kit.session.get = Mock(return_value=response({"total": 2, "@graph": rows}))
    result = kit.call(
        "encode_experiments", {"symbol": "FUS", "assay": "eCLIP", "limit": 1, "offset": 1}
    )["result"]
    assert result["experiments"][0]["accession"] == "two"
    assert "from" not in kit.session.get.call_args.kwargs["params"]


def test_encode_bed_to_gtf(tmp_path):
    p = tmp_path / "input.bed.gz"
    p.write_bytes(gzip.compress(b"chr1\t0\t1\tfoo\t500\t+\n"))
    row = next(bed_rows(p))
    assert (row["start"], row["end"], row["strand"]) == (1, 1, "+")


def test_reactome_references(kit):
    data = [
        {
            "peDbId": 123,
            "displayName": "Protein complex",
            "schemaClass": "Complex",
            "refEntities": [
                {"stId": "uniprot:P35637", "displayName": "FUS", "schemaClass": "ReferenceGeneProduct"}
            ],
        }
    ]
    kit.session.get = Mock(return_value=response(data))
    result = kit.call("reactome_participants", {"event_id": "R-HSA-72103"})["result"]
    assert result["participants"][0]["references"][0]["identifier"] == "uniprot:P35637"
