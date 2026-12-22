"""Offline contracts for the live clients."""

import gzip
import json
from unittest.mock import Mock

import pytest
import requests

from tools.interactional_tools import InteractionalTools
from tools.interactional_tools.encode import bed_rows
from tools.interactional_tools.networks import parse_mitab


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
    assert len({x["name"] for x in tools}) == len(tools) == 12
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


def test_string_channels(kit):
    row = {
        "stringId_A": "A",
        "stringId_B": "B",
        "preferredName_A": "a",
        "preferredName_B": "b",
        "score": 0.88,
        "ncbiTaxonId": 9606,
        "escore": 0.5,
        "ascore": 0,
    }
    kit.session.post = Mock(return_value=response([row]))
    hit = kit.call("string_partners", {"identifier": "A", "min_score": 0.8})["result"][0]
    assert hit["evidence"]["experiments"] == 0.5 and hit["evidence"]["coexpression"] == 0
    assert hit["evidence"]["text_mining"] is None
    assert kit.session.post.call_args.kwargs["data"]["required_score"] == 800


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
