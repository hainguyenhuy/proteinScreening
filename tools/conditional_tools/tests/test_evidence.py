"""Small offline publisher-format fixtures for cross-source evidence rules."""

import gzip
import json
import zipfile

import pytest

from tools.conditional_tools import ConditionalTools
from tools.conditional_tools.indexes import (
    build_goa,
    build_index,
    build_pax,
    index_bgee,
)

AC = "P35637"
PARTNER = {
    "accession": "Q99873",
    "relationship": "physical association",
    "reference": "intact:EBI-731989",
}


def entry(ac, taxon=9606, organism="Homo sapiens"):
    exp = [{"evidenceCode": "ECO:0000269", "source": "PubMed", "id": "123"}]
    return {
        "primaryAccession": ac,
        "secondaryAccessions": ["Q9H4A8"] if ac == AC else [],
        "organism": {"taxonId": taxon, "scientificName": organism},
        "genes": [{"geneName": {"value": "FUS" if ac == AC else "PRMT1"}}],
        "entryAudit": {"entryVersion": 1},
        "uniProtKBCrossReferences": [
            {
                "database": "Ensembl",
                "properties": [{"key": "GeneId", "value": "ENSG1.3" if ac == AC else "ENSG2.1"}],
            }
        ],
        "comments": [
            {
                "commentType": "SUBCELLULAR LOCATION",
                "subcellularLocations": [
                    {"location": {"value": "Nucleus", "evidences": exp}},
                    {"location": {"value": "Membrane", "evidences": [{"evidenceCode": "ECO:0000250"}]}},
                ],
                "note": {"texts": [{"value": "Unverified."}]},
            },
            {
                "commentType": "TISSUE SPECIFICITY",
                "texts": [{"value": "Liver (at protein level).", "evidences": exp}],
            },
            {
                "commentType": "DEVELOPMENTAL STAGE",
                "texts": [{"value": "Embryonic mRNA.", "evidences": exp}],
            },
            {
                "commentType": "INDUCTION",
                "texts": [{"value": "mRNA and protein levels.", "evidences": exp}],
            },
        ],
    }


@pytest.fixture
def kit(tmp_path):
    for folder in ("uniprot", "goa", "paxdb", "bgee", "atlas"):
        (tmp_path / folder).mkdir()
    for ac in (AC, PARTNER["accession"]):
        (tmp_path / "uniprot" / (ac + ".json")).write_text(json.dumps(entry(ac)))
    with ConditionalTools(tmp_path) as registry:
        yield registry


def invoke(kit, name, **args):
    response = kit.call(name, {"accession": AC, **args})
    assert response["ok"], response
    return response["result"]


def test_schemas_and_identity(kit):
    specs = kit.list_tools()
    assert len(specs) == 8
    for spec in specs:
        assert spec["input_schema"]["additionalProperties"] is False
        assert spec["output_schema"]["properties"] and spec["example"] and spec["description"]
    for args in (
        {"accession": "P35637-1"},
        {"accession": "../bad"},
        {"accession": AC, "related": {"accession": "Q99873"}},
        {"accession": AC, "related": {**PARTNER, "reference": " "}},
        {"accession": AC, "related": {**PARTNER, "grade": "direct"}},
    ):
        assert kit.call("uniprot_conditions", args)["error"]["code"] == "invalid_input"
    assert (
        kit.call("goa_components", {"accession": AC, "related": {**PARTNER, "accession": AC}})["error"][
            "code"
        ]
        == "invalid_data"
    )
    assert kit.call("goa_components", {"accession": AC})["error"]["code"] == "not_found"


def test_item_level_evidence(kit):
    result = invoke(kit, "uniprot_conditions")
    assert result["subject"]["gene_ids"] == ["ENSG1"]
    assert [x["evidence"] for x in result["rows"]] == [
        "direct",
        "context",
        "context",
        "direct",
        "indirect",
        "context",
    ]
    other = invoke(kit, "uniprot_conditions", related=PARTNER)
    assert other["subject"]["target"] == AC and other["subject"]["related"] == PARTNER
    assert other["subject"]["gene_ids"] == ["ENSG2"]
    assert other["rows"][0]["evidence"] == "indirect"
    assert all(x["evidence"] != "direct" for x in other["rows"])


def test_goa_negation_taxon_and_evidence(kit, tmp_path):
    root = tmp_path / "goa"
    file = root / "calls.gaf.gz"
    with gzip.open(file, "wt") as out:
        out.write("!gaf-version: 2.2\n")
        for code, qualifier, aspect, taxon in [
            ("IDA", "located_in", "C", 9606),
            ("IEA", "located_in", "C", 9606),
            ("IDA", "NOT|located_in", "C", 9606),
            ("IDA", "located_in", "C", 10090),
            ("IDA", "enables", "F", 9606),
        ]:
            out.write(
                "\t".join(
                    [
                        "UniProtKB",
                        AC,
                        "FUS",
                        qualifier,
                        "GO:1",
                        "PMID:1",
                        code,
                        "",
                        aspect,
                        "",
                        "",
                        "protein",
                        f"taxon:{taxon}",
                        "20250101",
                        "GO",
                        "",
                        "",
                    ]
                )
                + "\n"
            )
    ontology = root / "go.obo"
    ontology.write_text("[Term]\nid: GO:1\nname: nucleus\n")
    build_index(root / "components.sqlite", build_goa, [file], ontology)
    page = invoke(kit, "goa_components")
    assert page["total"] == 3
    assert page["rows"][0]["label"] == "nucleus"
    assert [x["evidence"] for x in page["rows"]] == ["direct", "context", "context"]
    assert any(x["negated"] for x in page["rows"])
    assert invoke(kit, "goa_components", evidence="direct", offset=1)["rows"] == []


def test_pax_mapping_and_integration(kit, tmp_path):
    root = tmp_path / "paxdb"
    file = root / "9606.zip"
    links = root / "links"
    links.write_text(
        "P35637\t9606-A\nQ9H4A8\t9606-A\nP35637\t9606-B\nP12345\t9606-B\nQ9H4A8\t9606-C\nP12345\t9606-C\n"
    )
    with zipfile.ZipFile(file, "w") as z:
        for key in ["true", "false"]:
            z.writestr(
                key + ".txt",
                f"#id: {key}\n#name: cortex\n#organ: BRAIN\n#integrated: {key}\n#link: pubmed:1\n"
                "#gene_name\tstring_external_id\tabundance\nFUS\t9606.A\t12.5\nFUS\t9606.B\t20\nOTHER\t9606.C\t40\n",
            )
    build_index(root / "paxdb.sqlite", build_pax, [file], links)
    rows = invoke(kit, "paxdb_abundance", organ="brain")["rows"]
    assert [x["ppm"] for x in rows if x["evidence"] == "direct"] == [12.5]
    assert len(rows) == 4
    assert invoke(kit, "paxdb_abundance", integrated=False)["total"] == 2
    assert invoke(kit, "paxdb_abundance", study="missing")["total"] == 0


def test_bgee_query_and_missing_values(kit, tmp_path):
    root = tmp_path / "bgee"
    file = root / "calls.gz"
    with gzip.open(file, "wt") as out:
        out.write(
            'Gene ID\t"Gene name"\tAnatomical entity ID\t"Anatomical entity name"\tDevelopmental stage ID\t"Developmental stage name"\tSex\tStrain\tExpression\tCall quality\tpValue\tExpression score\n'
        )
        for gene in ("ENSG1", "ENSG2"):
            out.write(
                f'{gene}\t"FUS"\tUBERON:123\t"brain"\tT:1\t"adult"\tfemale\twild-type\tabsent\tgold quality\t0.9\tNA\n'
            )
    assert index_bgee(file, root / "Homo_sapiens.parquet") == 2
    r = invoke(kit, "bgee_expression", anatomy="brain", stage="T:1", sex="female", expression="absent")
    assert r["total"] == 1
    assert r["rows"][0]["score"] is None
    assert r["rows"][0]["evidence"] == "indirect"
    assert (
        invoke(kit, "bgee_expression", anatomy="UBERON:123", related=PARTNER)["rows"][0]["gene_id"]
        == "ENSG2"
    )
    assert invoke(kit, "bgee_expression", anatomy="x' OR 1=1 --")["total"] == 0


@pytest.fixture
def atlas(tmp_path):
    root = tmp_path / "atlas"
    data = []
    for i, assay in enumerate(
        ("RNASEQ_MRNA_DIFFERENTIAL", "RNASEQ_MRNA_BASELINE", "PROTEOMICS_BASELINE"), 1
    ):
        code = f"E-TEST-{i}"
        data.append(
            {
                "experimentAccession": code,
                "experimentDescription": "Exercise trial",
                "species": "Homo sapiens",
                "experimentType": "Differential" if i == 1 else "Baseline",
                "rawExperimentType": assay,
                "numberOfAssays": 4,
                "experimentalFactors": ["exercise"],
                "lastUpdate": "today",
            }
        )
        (root / f"{code}-configuration.xml").write_text("""<configuration><analytics><assay_groups>
        <assay_group id="g1" label="trained"/><assay_group id="g2" label="untrained"/></assay_groups>
        <contrasts><contrast id="g2_g1"><name>trained vs untrained</name>
        <reference_assay_group>g2</reference_assay_group><test_assay_group>g1</test_assay_group>
        </contrast></contrasts></analytics></configuration>""")
    (root / "experiments.json").write_text(json.dumps({"experiments": data}))
    (root / "E-TEST-1-analytics.tsv").write_text(
        "Gene ID\tGene Name\tg2_g1.p-value\tg2_g1.log2foldchange\nENSG1\tFUS\t0.002\t-1.5\nENSG2\tPRMT1\tNA\t0\n"
    )
    (root / "E-TEST-2-tpms.tsv").write_text("GeneID\tGene Name\tg1\tg2\nENSG1\tFUS\t0,1,2,4,6\tNA\n")
    (root / "E-TEST-3.tsv").write_text(
        "Gene ID\tGene Name\tg1.WithInSampleAbundance\tg2.WithInSampleAbundance\nENSG1\tFUS\t39\t51\n"
    )
    return root


def test_atlas_metadata_differential_and_statistics(kit, atlas):
    found = kit.call("atlas_studies", {"query": "exercise", "kind": "Differential"})["result"]
    assert found["total"] == 1 and found["rows"][0]["evidence"] == "context"
    args = {"study": "E-TEST-1"}
    r = invoke(kit, "atlas_differential", **args, max_p_value=0.05)["rows"][0]
    assert r["log2_fold_change"] == -1.5 and r["p_value"] == 0.002
    assert r["contrast"]["test"] == "trained" and r["contrast"]["reference"] == "untrained"
    assert r["evidence"] == "indirect"
    assert invoke(kit, "atlas_differential", **args, max_p_value=0.001)["total"] == 0
    other = invoke(kit, "atlas_differential", **args, related=PARTNER)["rows"][0]
    assert other["p_value"] is None and other["log2_fold_change"] == 0
    assert invoke(kit, "atlas_differential", **args, related=PARTNER, max_p_value=1.0)["total"] == 0


def test_atlas_baseline_and_protein_groups(kit, atlas):
    rows = invoke(kit, "atlas_baseline", study="E-TEST-2")["rows"]
    assert rows[0]["values"] == [0, 1, 2, 4, 6] and rows[1]["evidence"] == "context"
    protein = invoke(kit, "atlas_baseline", study="E-TEST-3", group="trained")["rows"][0]
    assert protein["values"] == [39] and protein["evidence"] == "indirect"


def test_atlas_wrong_species_and_unsupported_input(kit, atlas):
    (atlas.parent / "uniprot" / "P35637.json").write_text(json.dumps(entry(AC, 10090, "Mus musculus")))
    response = kit.call("atlas_differential", {"accession": AC, "study": "E-TEST-1"})
    assert response["error"]["code"] == "invalid_data" and "species" in response["error"]["message"]
    assert kit.call("atlas_design", {"study": "../x"})["error"]["code"] == "invalid_input"
    assert kit.call("atlas_design", {"study": "E-TEST-4"})["error"]["code"] == "not_found"
