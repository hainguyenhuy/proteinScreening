"""Read one human FUS record from MongoDB and verify all interaction tools."""

import getpass
import gzip
import json
import os
import time
from collections import Counter
from datetime import datetime, timezone

from pymongo import MongoClient
from pymongo.errors import PyMongoError

from .._common import DATA
from . import InteractionalTools


def fetch_protein(appname="proteinScreening-interactions"):
    uri = os.getenv("MONGODB_URI") or getpass.getpass("Read-only MongoDB URI: ")
    try:
        with MongoClient(
            uri,
            appname=appname,
            serverSelectionTimeoutMS=15000,
            connectTimeoutMS=8000,
            socketTimeoutMS=20000,
        ) as client:
            doc = client["protein_function_discovery"]["proteins"].find_one(
                {"uniprot_accession": "P35637", "organism.taxonomy_id": 9606},
                {
                    "_id": 0,
                    "uniprot_accession": 1,
                    "gene_name": 1,
                    "organism.taxonomy_id": 1,
                    "sequence_length": 1,
                    "uniprot_release": 1,
                },
                max_time_ms=15000,
            )
    except (PyMongoError, ValueError) as exc:
        raise SystemExit(
            f"MongoDB read failed ({type(exc).__name__}, code {getattr(exc, 'code', None)})"
        ) from None
    if not doc or doc["gene_name"] != "FUS":
        raise SystemExit("Expected a human FUS record with UniProt accession P35637")
    return doc


def require(condition, description):
    if not condition:
        raise ValueError(f"Check failed: {description}")


def evaluate(kit, protein):
    ac = protein["uniprot_accession"]
    symbol = protein["gene_name"]
    taxon = protein["organism"]["taxonomy_id"]
    report = {"protein": protein, "utc": datetime.now(timezone.utc).isoformat()}  # noqa: UP017 (Python 3.10)
    called = set()

    def call(name, **args):
        response = kit.call(name, args)
        if not response["ok"]:
            raise RuntimeError(f"{name}: {response['error']}")
        called.add(name)
        return response["result"]

    resolved = call("string_resolve", identifier=ac, taxon=taxon)
    matched = next(row for row in resolved if row["taxon"] == taxon and row["symbol"] == symbol)
    time.sleep(1)
    links = call(
        "string_partners", identifier=matched["string_id"], taxon=taxon, min_score=0.7, limit=10
    )
    require(
        links
        and all(
            x["query_id"] == matched["string_id"] and 0.7 <= x["score"] <= 1 and len(x["evidence"]) == 7
            for x in links
        ),
        "STRING query identity and scores",
    )
    report["STRING"] = {
        "id": matched["string_id"],
        "returned": len(links),
        "limit": 10,
        "example": links[0],
    }

    records = call("intact_interactions", accession=ac, limit=10)["records"]
    require(
        records
        and all(any(f"uniprotkb:{ac}" in r[k]["identifier"] for k in ("a", "b")) for r in records),
        "IntAct query protein",
    )
    example = next(
        v
        for v in records
        if v["a"]["identifier"] != v["b"]["identifier"]
        and v["method"] != "-"
        and v["publications"]
        and v["negative"] is False
    )
    report["IntAct"] = {"returned": len(records), "limit": 10, "example": example}

    events = {
        k: call("reactome_events", accession=ac, kind=k, limit=100) for k in ("pathways", "reactions")
    }
    require(events["pathways"]["total"] > 0, "Reactome pathway membership")
    reaction = next(v for v in events["reactions"]["events"] if v["stable_id"] == "R-HSA-72103")
    participants = call("reactome_participants", event_id=reaction["stable_id"])
    matches = [
        p["name"]
        for p in participants["participants"]
        if any(ref["identifier"] == "uniprot:" + ac for ref in p["references"])
    ]
    require(matches, "UniProt reference among Reactome participants")
    report["Reactome"] = {
        "pathways": events["pathways"]["total"],
        "reactions": events["reactions"]["total"],
        "example_reaction": reaction,
        "entities_with_reference": matches,
    }

    genes = call("gencode_lookup", query=symbol, feature="gene")
    gene = genes["features"][0]
    transcripts = call("gencode_lookup", query=gene["gene_id"], feature="transcript")
    require(
        gene["gene_name"] == symbol and transcripts["total"] > 0, "GENCODE gene and transcript links"
    )
    report["GENCODE"] = {"gene": gene, "transcripts": transcripts["total"], "release": genes["release"]}

    report["ENCODE"] = {}
    for assay, file_id in (("ChIP-seq", "ENCFF688ARM"), ("eCLIP", "ENCFF861KMV")):
        experiments = call("encode_experiments", symbol=symbol, biosample="K562", assay=assay)
        exp = next(
            e for e in experiments["experiments"] if e["target"] == symbol and assay in e["assay"]
        )
        files = call("encode_peak_files", experiment=exp["accession"], assembly=genes["assembly"])
        selected = next(f for f in files["files"] if f["accession"] == file_id)
        page = call("encode_peaks", file_id=selected["accession"], limit=5)
        peak = page["peaks"][0]
        with gzip.open(DATA / "encode" / (file_id + ".bed.gz"), "rt") as stream:
            raw = next(
                line
                for line in stream
                if line.strip() and not line.startswith(("#", "track ", "browser "))
            ).split("\t")
        require(
            peak["start"] == int(raw[1]) + 1 and peak["end"] == int(raw[2]), "BED coordinate conversion"
        )
        require(
            page["file"]["experiment"] == exp["accession"] and selected["assembly"] == genes["assembly"],
            "ENCODE experiment, file and assembly",
        )
        overlap = call(
            "gencode_overlap",
            assembly=selected["assembly"],
            chrom=peak["chrom"],
            start=peak["start"],
            end=peak["end"],
        )
        require(
            all(v["start"] <= peak["end"] and v["end"] >= peak["start"] for v in overlap["features"]),
            "peak overlap",
        )
        report["ENCODE"][assay] = {
            "experiment": exp,
            "file": selected,
            "peak_count": page["total"],
            "first_peak": peak,
            "overlapping_gene_spans": [v["gene_name"] for v in overlap["features"]],
        }
    require(
        any(e["overlapping_gene_spans"] for e in report["ENCODE"].values()),
        "at least one annotated peak",
    )

    tr = call("trrust_regulation", symbol=symbol)
    require(
        tr["relationships"]
        and all(
            symbol in (v["transcription_factor"], v["target_gene"]) and v["publication_ids"]
            for v in tr["relationships"]
        ),
        "TRRUST gene and publication references",
    )
    report["TRRUST"] = {
        "records": tr["total"],
        "modes": dict(Counter(v["mode"] for v in tr["relationships"])),
    }

    rna = {
        k: call("rnainter_interactions", symbol=symbol, evidence=k, limit=5)
        for k in ("any", "experimental", "predicted_only")
    }
    require(
        rna["any"]["total"] > 0
        and all(
            row["protein"].upper() == symbol and row["protein_species"] == "Homo sapiens"
            for page in rna.values()
            for row in page["interactions"]
        ),
        "RNAInter protein and species",
    )
    require(
        all(x["strong"] or x["weak"] for x in rna["experimental"]["interactions"]), "RNAInter evidence"
    )
    require(
        all(
            x["prediction"] and not x["strong"] and not x["weak"]
            for x in rna["predicted_only"]["interactions"]
        ),
        "prediction-only evidence",
    )
    report["RNAInter"] = {
        k: {"total": v["total"], "sample": v["interactions"][:1]} for k, v in rna.items()
    }
    require(called == {s["name"] for s in kit.list_tools()}, "complete registry coverage")
    report["passed"] = sorted(called)
    return report


def main():
    doc = fetch_protein()
    print("Read one human FUS record from protein_function_discovery.proteins", flush=True)
    with InteractionalTools() as kit:
        report = evaluate(kit, doc)
    report["source"] = "protein_function_discovery.proteins"
    out = DATA / "test_reports" / "P35637_interactions.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(f"{len(report['passed'])} tools passed. Report saved to {out}")


if __name__ == "__main__":
    main()
