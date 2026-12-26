"""Build a restartable MoonProt citation index and cache Europe PMC metadata by PMID."""

import json
import re
import sqlite3
import zlib
from contextlib import closing
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

from Bio import SwissProt
from requests import RequestException

from tools._common import DATA, client

from .storage import save

MATCHES = json.loads(Path(__file__).with_name("citations.json").read_text())
ROOT = DATA / "moonprot_studies"
API = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
# Missing references in the source. These are bibliographic leads, never function labels.
# 513 has a conflicting accession, so this matches the reported name and species only.
SUPPLEMENT = {
    288: ("P24228", "16411754", "Kishida et al., citation recovered from malformed source"),
    303: ("E9BTJ1", "5512538", "aldolase, Leishmania donovani, species-level match"),
    425: ("Q9Y0D3", "17445325", "Prx2, Schistosoma mansoni, name and species"),
    513: ("P40296", "42323719", "human MDH2, name match only, check accession"),
}


def identifiers(ref):
    ids = set(ref.get("pmids") or [])
    text = ref.get("text") or ""
    ids.update(re.findall(r"(?i)(?:PMID|pubmed)\s*[:/]?\s*(\d{5,8})\b", text))
    for line in text.splitlines():
        if re.fullmatch(r"[\d,; .\t]+", line):
            ids.update(re.findall(r"\b\d{5,8}\b", line))
    for link in ref.get("links") or []:
        ids.update(re.findall(r"pubmed(?:\.ncbi\.nlm\.nih\.gov)?/(\d+)", link.get("href") or ""))
    return sorted(str(i) for i in ids if re.fullmatch(r"[1-9]\d{0,7}", str(i)))


def swiss_papers(conn, accession):
    row = conn.execute("SELECT record FROM proteins WHERE accession=?", (accession,)).fetchone()
    if not row:
        return []
    record = SwissProt.read(BytesIO(zlib.decompress(row[0])))
    refs = sorted(record.references, key=lambda ref: "FUNCTION" not in str(ref.positions))
    return [
        {
            "pmid": dict(ref.references)["PubMed"],
            "title": ref.title,
            "source": f"Swiss-Prot {accession}",
            "organism": record.organism,
        }
        for ref in refs
        if dict(ref.references).get("PubMed") and ref.title
    ][:2]


def index_row(row, conn):
    mid = row["moonprot_id"]
    citations = []
    papers = {}
    for ref in row.get("references") or []:
        ids = identifiers(ref)
        text = (ref.get("text") or "").lower().replace("\n", "")
        ids = sorted(set(ids).union(p for key, p in MATCHES.items() if key in text))
        if "identification of moonlighting adhesins of highly-adhesive" in text:
            doi = "10.1016/j.aquaculture.2024.741044"
            papers[doi] = {
                "doi": doi,
                "title": ref["text"].split("Feng, ")[-1].split(", Aquaculture")[0],
                "source": "MoonProt citation matched to Crossref",
                "url": "https://doi.org/" + doi,
            }
        citations.append({"text": ref.get("text"), "pmids": ids, "label": ref.get("source_label")})
        for pmid in ids:
            papers[pmid] = {"pmid": pmid, "source": "MoonProt"}
    accessions = row["mapping"].get("requested_accessions") or []
    if not papers and mid in SUPPLEMENT and accessions == [SUPPLEMENT[mid][0]]:
        _, pmid, note = SUPPLEMENT[mid]
        papers[pmid] = {"pmid": pmid, "source": note}
    if not papers and conn and len(accessions) == 1 and row["mapping_status"] != "conflict":
        for ref in swiss_papers(conn, accessions[0]):
            papers[ref["pmid"]] = ref
    return {
        "moonprot_id": mid,
        "protein_id": row.get("protein_id"),
        "status": row["mapping_status"],
        "citations": citations,
        "papers": list(papers.values()),
    }


def download(session, ids, cache):
    missing = sorted(i for i in ids if not (cache / f"{i}.json").exists())
    for start in range(0, len(missing), 30):
        batch = missing[start : start + 30]
        query = "SRC:MED AND (" + " OR ".join("EXT_ID:" + p for p in batch) + ")"
        try:
            response = session.get(
                API,
                params={
                    "query": query,
                    "resultType": "core",
                    "format": "json",
                    "pageSize": len(batch),
                },
                timeout=(10, 45),
            )
            response.raise_for_status()
            results = response.json()["resultList"]["result"]
        except (RequestException, KeyError, ValueError) as exc:
            print(f"Unresolved batch {start} ({type(exc).__name__}), rerun to retry", flush=True)
            continue
        for item in results:
            pmid = item.get("pmid")
            if pmid not in batch or item.get("source") != "MED" or not item.get("title"):
                continue
            paper = {k: item.get(k) for k in ("pmid", "title", "doi", "pubYear", "abstractText")}
            paper.update(
                url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                fetched=datetime.now(timezone.utc).isoformat(),
            )
            save(cache / f"{pmid}.json", paper)
        print(f"Fetched {len(results)} of {len(batch)} PMIDs, batch {start // 30 + 1}", flush=True)


def build(db, root=ROOT, online=True):
    swiss = DATA / "swissprot/swissprot.sqlite"
    fields = dict.fromkeys(
        ["moonprot_id", "references", "protein_id", "mapping", "mapping_status"], 1
    )
    rows = db.moonprot.find({}, fields).sort("moonprot_id", 1)
    conn = sqlite3.connect(swiss.as_uri() + "?mode=ro", uri=True) if swiss.exists() else None
    try:
        entries = [index_row(row, conn) for row in rows]
    finally:
        if conn:
            conn.close()
    ids = {paper["pmid"] for entry in entries for paper in entry["papers"] if "pmid" in paper}
    cache = root / "pubmed"
    print(f"{len(entries)} MoonProt rows, {len(ids)} unique PMIDs", flush=True)
    if online:
        with closing(client()) as session:
            download(session, ids, cache)
    summary = {
        "records": len(entries),
        "pmids": len(ids),
        "with_metadata": 0,
        "with_abstract": 0,
        "citation_only": [],
        "missing": [],
        "unfetched_pmids": [],
    }
    for entry in entries:
        mid = entry["moonprot_id"]
        for paper in entry["papers"]:
            if "pmid" not in paper:
                continue
            path = cache / (paper["pmid"] + ".json")
            if path.exists():
                paper.update(json.loads(path.read_text()))
            else:
                summary["unfetched_pmids"].append(paper["pmid"])
        if any(p.get("title") for p in entry["papers"]):
            summary["with_metadata"] += 1
        elif entry["citations"] or entry["papers"]:
            summary["citation_only"].append(mid)
        else:
            summary["missing"].append(mid)
        summary["with_abstract"] += int(any(p.get("abstractText") for p in entry["papers"]))
        save(root / f"{mid}.json", entry)
    summary["unfetched_pmids"] = sorted(set(summary["unfetched_pmids"]))
    save(root / "summary.json", summary)
    return summary
