"""Check target and related-protein observations against one read-only MongoDB FUS record."""

import json
from collections import Counter
from datetime import datetime, timezone

from .._common import DATA
from ..interactional_tools import InteractionalTools
from ..interactional_tools.backtest import fetch_protein, require
from . import ConditionalTools


def association(ac):
    """Check the FUS–PRMT1 association before using it to select an indirect observation."""
    path = DATA / "test_reports" / "P35637_interactions.json"
    if path.is_file():
        records = [json.loads(path.read_text())["IntAct"]["example"]]
    else:
        with InteractionalTools() as interactions:
            result = interactions.call("intact_interactions", {"accession": ac, "limit": 50})
            require(result["ok"], "IntAct lookup")
            records = result["result"]["records"]
    for row in records:
        ids = {row[k]["identifier"] for k in ("a", "b")}
        if (
            ids == {f"uniprotkb:{ac}", "uniprotkb:Q99873"}
            and row["negative"] is False
            and "MI:0915" in row["interaction_type"]
            and "pubmed:16169070" in row["publications"]
        ):
            return {
                "accession": "Q99873",
                "relationship": "physical association",
                "reference": row["interaction_id"] + "|pubmed:16169070",
            }
    raise ValueError("No matching positive IntAct record for FUS and PRMT1")


def evaluate(kit, protein):
    ac = protein["uniprot_accession"]
    called = set()

    def call(name, **args):
        if name not in ("atlas_studies", "atlas_design"):
            args["accession"] = ac
        result = kit.call(name, args)
        if not result["ok"]:
            raise RuntimeError(f"{name}: {result['error']}")
        called.add(name)
        data = result["result"]
        if "subject" in data:
            observed = args.get("related", {}).get("accession", ac)
            require(
                data["subject"]["target"] == ac and data["subject"]["observed_accession"] == observed,
                "query and observation identities",
            )
            if observed != ac:
                require(
                    all(x["evidence"] != "direct" for x in data["rows"]), "related evidence never direct"
                )
        return data

    info = call("uniprot_conditions", refresh=True)
    subject = info["subject"]
    require(
        subject["gene"] == protein["gene_name"]
        and subject["taxon"] == protein["organism"]["taxonomy_id"]
        and "ENSG00000089280" in subject["gene_ids"],
        "UniProt identity",
    )
    require(
        any(
            r["value"] == "Nucleus" and r["evidence"] == "direct" and r["references"]
            for r in info["rows"]
        ),
        "nuclear annotation",
    )
    go = call("goa_components", limit=1000)
    direct = [r for r in go["rows"] if r["evidence"] == "direct"]
    require(
        any(r["go_id"] == "GO:0005634" for r in direct)
        and all(not r["negated"] and r["code"] in ("IDA", "HDA") for r in direct),
        "GOA assay and polarity",
    )
    pax = call("paxdb_abundance", limit=1000)
    require(pax["total"] == len(pax["rows"]), "complete PaxDb result")
    require(all(ac in row["mapped_accessions"] for row in pax["rows"]), "primary PaxDb accession")
    measurements = [r for r in pax["rows"] if r["evidence"] == "direct"]
    require(
        measurements
        and all(
            r["ppm"] > 0 and not r["integrated"] and r["dataset_taxon"] == subject["taxon"]
            for r in measurements
        ),
        "PaxDb abundance",
    )
    bgee = call("bgee_expression", limit=1)
    brain = call("bgee_expression", anatomy="UBERON:0000955", sex="any", limit=2)
    require(
        brain["rows"]
        and all(
            r["gene_id"] == "ENSG00000089280" and r["anatomy"] == "brain" and r["evidence"] == "indirect"
            for r in brain["rows"]
        ),
        "Bgee gene call",
    )
    studies = call(
        "atlas_studies", query="exercise training", species=subject["organism"], kind="Differential"
    )
    study = "E-GEOD-60590"
    require(
        any(x["study"] == study and x["evidence"] == "context" for x in studies["rows"]),
        "Atlas metadata",
    )
    design = call("atlas_design", study=study)
    require(
        design["contrasts"][0]["test"] == "trained"
        and design["contrasts"][0]["reference"] == "untrained",
        "Atlas comparison direction",
    )
    change = call("atlas_differential", study=study, contrast="g2_g1")["rows"][0]
    require(
        change["evidence"] == "indirect"
        and change["gene_id"] == "ENSG00000089280"
        and change["log2_fold_change"] is not None
        and 0 <= change["p_value"] <= 1,
        "Atlas statistics",
    )
    baseline = call("atlas_baseline", study="E-GTEX-8", group="amygdala")["rows"][0]
    require(
        baseline["metric"] == "TPM" and baseline["values"] and baseline["evidence"] == "indirect",
        "GTEx baseline",
    )
    extra = {}
    for experiment, tool in (
        ("E-CURD-115", "atlas_differential"),
        ("E-PROT-29", "atlas_baseline"),
        ("E-PROT-39", "atlas_differential"),
    ):
        rows = call(tool, study=experiment, limit=100)["rows"]
        require(rows and all(r["evidence"] != "direct" for r in rows), "gene-mapped matrix")
        extra[experiment] = {"returned": len(rows), "example": rows[0]}
    relation = association(ac)
    other = call("goa_components", related=relation, evidence="indirect", limit=2)
    require(other["subject"]["gene"] == "PRMT1" and other["rows"], "indirect partner observations")
    other_gene = call("bgee_expression", related=relation, limit=1)
    require(
        other_gene["rows"] and other_gene["rows"][0]["gene_id"] not in subject["gene_ids"],
        "partner gene",
    )
    require(called == {item["name"] for item in kit.list_tools()}, "all tools tested")
    return {
        "source": "protein_function_discovery.proteins",
        "utc": datetime.now(timezone.utc).isoformat(),  # noqa: UP017 (Python 3.10)
        "protein": protein,
        "passed": sorted(called),
        "UniProtKB": info,
        "GOA": {"total": go["total"], "direct": direct},
        "PaxDb": {
            "total": pax["total"],
            "by_evidence": dict(Counter(r["evidence"] for r in pax["rows"])),
            "integrated": sum(r["integrated"] for r in pax["rows"]),
            "example": measurements[0],
        },
        "Bgee": {"total": bgee["total"], "brain_any_sex": brain},
        "Atlas": {"exercise_study": design, "change": change, "GTEx": baseline, **extra},
        "related": {"GOA": other, "Bgee": other_gene},
    }


def main():
    protein = fetch_protein(appname="proteinScreening-conditions")
    with ConditionalTools() as kit:
        report = evaluate(kit, protein)
    path = DATA / "test_reports" / "P35637_conditions.json"
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(report, indent=2, allow_nan=False, ensure_ascii=False) + "\n")
    print(
        f"Passed {len(report['passed'])} tools for {protein['gene_name']} ({protein['uniprot_accession']})"
    )
    print(path)


if __name__ == "__main__":
    main()
