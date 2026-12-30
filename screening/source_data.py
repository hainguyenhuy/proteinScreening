"""Download versioned STRING bulk files and public target identifiers."""

import argparse
import csv
import gzip
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

ROOT = Path("data/string")
VERSION = "12.5"
BASE = "https://stringdb-downloads.org/download/"
FIELDS = (
    "accession,organism_id,xref_string,xref_alphafolddb,xref_pdb,sequence,organism_name"
)


def fetch(path, url):
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    for i in range(10):
        try:
            with requests.get(url, stream=True, timeout=(20, 100)) as r:
                r.raise_for_status()
                with tmp.open("wb") as out:
                    start = time.monotonic()
                    for block in r.iter_content(65536):
                        elapsed = time.monotonic() - start
                        if i < 2 and elapsed > 10 and out.tell() / elapsed < 90000:
                            raise OSError("slow transfer, retrying")
                        out.write(block)
            if path.suffix == ".gz":
                with gzip.open(tmp) as stream:
                    if not stream.readline():
                        raise ValueError("Empty file")
            return tmp.replace(path)
        except (OSError, requests.RequestException) as exc:
            if i == 9:
                raise
            print(path, exc, flush=True)
            time.sleep(min(4, 2**i))


def bulk(taxon, kind):
    ext = "fa" if kind == "sequences" else "txt"
    stem = f"protein.{kind}.v{VERSION}"
    name = f"{taxon}.{stem}.{ext}.gz"
    return fetch(ROOT / name, BASE + stem + "/" + name)


def uniprot(accessions, directory, script=None):
    directory.mkdir(parents=True, exist_ok=True)
    ids = sorted(set(accessions))
    for pos in range(0, len(ids), 75):
        batch = ids[pos : pos + 75]
        import hashlib

        key = hashlib.sha256(" ".join(batch).encode()).hexdigest()[:16]
        path = directory / f"{key}.tsv"
        if not path.exists():
            params = {
                "query": " OR ".join("accession:" + x for x in batch),
                "fields": FIELDS,
                "format": "tsv",
                "size": 500,
            }
            tmp = path.with_suffix(".part")
            if script:
                spec = {
                    "base_url": "https://rest.uniprot.org",
                    "path": "uniprotkb/search",
                    "params": params,
                    "response_format": "text",
                    "save_raw": True,
                    "raw_output_path": str(tmp.resolve()),
                    "timeout_sec": 60,
                }
                result = json.loads(
                    subprocess.check_output(
                        [sys.executable, str(script)], input=json.dumps(spec).encode()
                    )
                )
                if not result["ok"]:
                    raise RuntimeError(result)
            else:
                response = requests.get(
                    "https://rest.uniprot.org/uniprotkb/search",
                    params=params,
                    timeout=60,
                )
                response.raise_for_status()
                tmp.write_bytes(response.content)
            tmp.replace(path)
        with path.open() as fh:
            yield from csv.DictReader(fh, delimiter="\t")


def downloads(taxa, workers=5):
    def one(pair):
        try:
            print(bulk(*pair), flush=True)
        except OSError as exc:
            print(pair, exc, flush=True)
            raise

    with ThreadPoolExecutor(workers) as pool:
        list(
            pool.map(
                one, [(t, k) for t in taxa for k in ("sequences", "aliases", "links")]
            )
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uniprot-script", type=Path)
    parser.add_argument("--workers", type=int, default=5)
    args = parser.parse_args()
    from .storage import database, save

    with database() as db:
        rows = list(
            db.moonprot.find(
                {},
                {
                    "_id": 0,
                    "moonprot_id": 1,
                    "mapping": 1,
                    "protein_id": 1,
                    "source_url": 1,
                },
            ).sort("moonprot_id")
        )
    save(ROOT / "targets.json", rows)
    ids = [a for row in rows for a in (row["mapping"]["requested_accessions"] or [])]
    proteins = list(uniprot(ids, ROOT / "uniprot", args.uniprot_script))
    save(ROOT / "references.json", proteins)
    print(
        "Missing sequence:",
        sorted(set(ids) - {p["Entry"] for p in proteins if p["Sequence"]}),
        flush=True,
    )
    supplement = json.loads(Path(__file__).with_name("reference_ids.json").read_text())
    save(
        ROOT / "supplement.json",
        list(
            uniprot(
                [row[0] for row in supplement.values()],
                ROOT / "uniprot",
                args.uniprot_script,
            )
        ),
    )
    taxa = {x.split(".")[0] for p in proteins for x in p["STRING"].split(";") if x}
    print("Species:", len(taxa), flush=True)
    downloads(sorted(taxa), args.workers)
