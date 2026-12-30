"""Recover the sequence omitted during MoonProt ingestion, discarding page text."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from html import unescape

import requests

from .source_data import ROOT
from .storage import save


def parse(html, mid):
    fields = {
        k.strip().lower(): unescape(re.sub("<[^>]+>", "\n", v)).strip()
        for k, v in re.findall(
            "<td>([^<>]+)</td><td>(.*?)</td>", html, re.DOTALL | re.IGNORECASE
        )
    }
    if fields.get("moonprot id") != str(mid):
        raise ValueError("Unexpected MoonProt ID")
    fasta = fields.get("fasta sequence", "")
    lines = fasta.splitlines()
    header = lines.pop(0) if lines and lines[0].startswith(">") else ""
    seq = "".join("".join(lines).split()).upper().rstrip("*")
    if not seq and header:
        match = re.search(r"(?:SV=\d+|\s)\s*([A-Z]{15,}(?:\s+[A-Z]{5,})*)$", header)
        if match:
            seq = "".join(match[1].split())
    taxon = re.search(r"(?:OX=|\()(\d{2,8})\b", header)
    acc = re.search(r"\b(?:sp|tr)\|([A-Z0-9]+)\|", header)
    pdb = re.search(r"^>([0-9][A-Za-z0-9]{3})_", header)
    return {
        "sequence": seq if re.fullmatch("[A-Z]{10,}", seq) else None,
        "taxon": taxon[1] if taxon else None,
        "accession": acc[1] if acc else None,
        "pdb": pdb[1] if pdb else None,
    }


def recover(row):
    mid = row["moonprot_id"]
    path = ROOT / "moon" / f"{mid}.json"
    if path.exists() and json.loads(path.read_text())["sequence"]:
        return
    url = f"http://www.moonlightingproteins.org/protein_detail/?mpid={mid}"
    for _ in range(3):
        try:
            resp = requests.get(url, timeout=25)
            resp.raise_for_status()
            save(path, parse(resp.text, mid))
            return
        except (OSError, ValueError) as exc:
            error = str(exc)
    print(mid, error, flush=True)


if __name__ == "__main__":
    refs = {p["Entry"]: p for p in json.loads((ROOT / "references.json").read_text())}
    rows = json.loads((ROOT / "targets.json").read_text())

    def priority(row):
        ac = (row["mapping"]["requested_accessions"] or [""])[0]
        return (
            bool(refs.get(ac, {}).get("Sequence"))
            and row["mapping"]["status"] != "conflict"
        )

    with ThreadPoolExecutor(3) as pool:
        list(
            pool.map(
                recover,
                sorted(
                    [r for r in rows if r["mapping"]["status"] != "resolved"],
                    key=priority,
                ),
            )
        )

    import argparse

    from .source_data import uniprot

    parser = argparse.ArgumentParser()
    parser.add_argument("--uniprot-script")
    args = parser.parse_args()
    additional = {
        json.loads(p.read_text())["accession"] for p in (ROOT / "moon").glob("*.json")
    }
    additional.discard(None)
    missing = additional - refs.keys()
    save(
        ROOT / "extra.json",
        list(uniprot(missing, ROOT / "uniprot", args.uniprot_script)),
    )
