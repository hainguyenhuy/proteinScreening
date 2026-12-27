"""Install study files, species-specific expression indexes and optional global GOA data."""

import argparse
import gzip
import hashlib
import json
import sqlite3
import tempfile
import time
import zipfile
from contextlib import closing
from pathlib import Path

import duckdb
import requests

from .._common import DATA, client, download
from .atlas import AtlasTools, catalog, check_matrix
from .indexes import build_goa, build_hpa, build_index, build_pax, index_bgee
from .sources import (
    ATLAS,
    BGEE,
    BGEE_SPECIES,
    CROSSREF,
    DEFAULT_STUDIES,
    GO_ORGANISMS,
    GOA,
    HPA,
    ONTOLOGY,
    PAX,
    PAX_TAXA,
    QUICKGO,
)


def digest(path, algorithm="sha256"):
    h = hashlib.new(algorithm)
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def large_download(session, url, path, check):
    """Resume partial range downloads only when the source and its validators match."""
    with session.get(
        url,
        headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"},
        stream=True,
        timeout=(20, 120),
    ) as response:
        response.raise_for_status()
        ranges = response.headers.get("Content-Range", "")
        validator = response.headers.get("ETag") or response.headers.get("Last-Modified")
    if not validator or not ranges.startswith("bytes 0-0/"):
        download(session, url, path, check)
        return
    size = int(ranges.split("/")[-1])
    part = path.with_suffix(path.suffix + ".part")
    version = part.with_suffix(part.suffix + ".json")
    key = json.dumps([url, size, validator])
    if (
        not version.exists()
        or version.read_text() != key
        or (part.exists() and part.stat().st_size > size)
    ):
        part.unlink(missing_ok=True)
        version.write_text(key)
    pos = part.stat().st_size if part.exists() else 0
    while pos < size:
        end = min(pos + (64 << 20), size) - 1
        headers = {"Range": f"bytes={pos}-{end}", "If-Range": validator, "Accept-Encoding": "identity"}
        for attempt in range(5):
            try:
                with session.get(url, headers=headers, timeout=(20, 120), stream=True) as r:
                    r.raise_for_status()
                    if (
                        r.status_code != 206
                        or r.headers.get("Content-Range") != f"bytes {pos}-{end}/{size}"
                    ):
                        raise ValueError(f"Range validation failed for {path.name}")
                    block = r.content
                    if len(block) != end + 1 - pos:
                        raise requests.ConnectionError("Partial range")
                break
            except requests.RequestException:
                if attempt == 4:
                    raise
                time.sleep(2**attempt)
        with part.open("ab") as out:
            out.write(block)
        pos = end + 1
    try:
        check(part)
    except Exception:
        part.unlink(missing_ok=True)
        raise
    part.replace(path)
    version.unlink(missing_ok=True)


def check_gzip(path):
    with gzip.open(path, "rb") as file:
        if not file.readline():
            raise ValueError("Empty gzip file")
        while file.read(1024 * 1024):
            pass


def check_nonempty(path):
    if not path.stat().st_size:
        raise ValueError(f"Empty file {path.name}")


def fetch_pombe(session, path):
    params = {"taxonId": 284812, "aspect": "cellular_component", "geneProductType": "protein"}
    info = session.get(QUICKGO + "/search", params={**params, "limit": 1}, timeout=60)
    info.raise_for_status()
    expected = info.json()["numberOfHits"]
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        with session.get(
            QUICKGO + "/downloadSearch",
            headers={"Accept": "text/gaf"},
            params={**params, "downloadLimit": 100000},
            stream=True,
            timeout=(20, 180),
        ) as response:
            response.raise_for_status()
            with gzip.open(staged, "wb") as file:
                for block in response.iter_content(1024 * 1024):
                    file.write(block)
        with gzip.open(staged, "rt") as file:
            if not expected or sum(not line.startswith("!") for line in file) != expected:
                raise ValueError("Incomplete fission yeast GAF from QuickGO")
        staged.replace(path)


def stale(index, files):
    return not index.exists() or any(f.stat().st_mtime_ns > index.stat().st_mtime_ns for f in files)


class Installer:
    def __init__(self, session, root, refresh):
        self.root = root
        self.session = session
        self.refresh = refresh
        self.files = {}

    def record(self, path, url, **metadata):
        self.files[str(path.relative_to(self.root))] = dict(
            url=url, bytes=path.stat().st_size, sha256=digest(path), **metadata
        )

    def fetch(self, folder, name, url, check=check_nonempty, large=False):
        path = self.root / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.refresh or not path.exists():
            print(f"Downloading {name}", flush=True)
            (large_download if large else download)(self.session, url, path, check)
        self.record(path, url)
        return path

    def goa(self, worldwide):
        ontology = self.fetch("goa", "go-basic.obo", ONTOLOGY)
        root = ontology.parent
        paths = []
        if worldwide:
            name = "goa_uniprot_all.gaf.gz"
            url = f"{GOA}/UNIPROT/{name}"

            def verify(path):
                response = self.session.get(url + ".md5", timeout=60)
                response.raise_for_status()
                if digest(path, "md5") != response.text.strip().split()[0]:
                    raise ValueError("GOA publisher checksum mismatch")

            paths.append(self.fetch("goa", name, url, verify, large=True))
            dbpath = root / "global.sqlite"
        else:
            for slug in GO_ORGANISMS.values():
                name = f"goa_{slug}.gaf.gz"
                paths.append(self.fetch("goa", name, f"{GOA}/{slug.upper()}/{name}", check_gzip))
            pombe = root / "goa_pombe.gaf.gz"
            if self.refresh or not pombe.exists():
                fetch_pombe(self.session, pombe)
            self.record(
                pombe,
                QUICKGO
                + "/downloadSearch?taxonId=284812&aspect=cellular_component&geneProductType=protein&downloadLimit=100000",
            )
            paths.append(pombe)
            dbpath = root / "components.sqlite"
        if stale(dbpath, [*paths, ontology]):
            build_index(dbpath, build_goa, paths, ontology)
        with closing(sqlite3.connect(dbpath)) as db:
            counts = dict(db.execute("SELECT taxon,count(*) FROM components GROUP BY taxon"))
            self.files[str(dbpath.relative_to(self.root))] = {
                "rows_by_taxon": counts,
                "rows": sum(counts.values()),
            }

    def pax(self):
        links = self.fetch("paxdb", CROSSREF, f"{PAX}/{CROSSREF}")
        paths = [
            self.fetch("paxdb", f"{taxon}.zip", f"{PAX}/datasets/{taxon}.zip") for taxon in PAX_TAXA
        ]
        dbpath = links.parent / "paxdb.sqlite"
        if stale(dbpath, [links, *paths]):
            build_index(dbpath, build_pax, paths, links)
        with closing(sqlite3.connect(dbpath)) as db:
            self.files["paxdb/paxdb.sqlite"] = {
                "studies": db.execute("SELECT count(*) FROM studies").fetchone()[0],
                "measurements": db.execute("SELECT count(*) FROM measures").fetchone()[0],
            }

    def bgee(self):
        for species in BGEE_SPECIES.values():
            name = f"{species}_expr_simple_all_conditions.tsv.gz"
            path = self.fetch("bgee", name, f"{BGEE}/{name}", check_gzip, large=True)
            out = path.parent / (species + ".parquet")
            if stale(out, [path]):
                print(f"Indexing {species}", flush=True)
                index_bgee(path, out)
            with duckdb.connect() as db:
                count = db.execute("SELECT count(*) FROM read_parquet(?)", [str(out)]).fetchone()[0]
            self.files[str(out.relative_to(self.root))] = {"calls": count}

    def hpa(self):
        def check(path):
            with zipfile.ZipFile(path) as archive:
                if not any(n.endswith(".tsv") for n in archive.namelist()):
                    raise ValueError("Expected a Human Protein Atlas TSV archive")

        path = self.fetch("hpa", "proteinatlas.tsv.zip", HPA, check)
        dbpath = path.parent / "hpa.sqlite"
        if stale(dbpath, [path]):
            build_index(dbpath, build_hpa, path)
        with closing(sqlite3.connect(dbpath)) as db:
            self.files["hpa/hpa.sqlite"] = {
                "rows": db.execute("SELECT count(*) FROM hpa").fetchone()[0],
                "license": "CC BY-SA 4.0",
            }

    def atlas(self, studies):
        name = "experiments.json"
        path = self.fetch("atlas", name, f"{ATLAS}/{name}", catalog)
        self.files["atlas/" + name]["studies"] = len(catalog(path))
        provider = AtlasTools(self.root, self.session)
        for study in studies:
            item = provider.studies().get(study)
            if not item:
                raise ValueError(f"Unknown Expression Atlas study {study}")
            config = study + "-configuration.xml"
            self.fetch("atlas", config, item["url"] + config)
            for matrix in provider.atlas_design(study)["matrices"]:
                self.fetch("atlas", matrix, item["url"] + matrix, check_matrix)

    def publish(self):
        path = self.root / "conditional_manifest.json"
        result = json.loads(path.read_text()) if path.exists() else {}
        result.update(self.files)
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            staged = Path(tmp) / path.name
            staged.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
            staged.replace(path)
        self.files.clear()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=["goa", "paxdb", "bgee", "atlas", "hpa"])
    parser.add_argument(
        "--global-goa",
        action="store_true",
        help="Use all-species GAF instead of the eight local species. Large download and index.",
    )
    parser.add_argument(
        "--study",
        action="append",
        help="Install this Atlas study instead of the example studies. Repeatable.",
    )
    parser.add_argument(
        "--refresh", action="store_true", help="Replace selected source files and rebuild indexes."
    )
    args = parser.parse_args()
    with client() as session:
        setup = Installer(session, DATA, args.refresh)
        jobs = {
            "goa": lambda: setup.goa(args.global_goa),
            "paxdb": setup.pax,
            "atlas": lambda: setup.atlas(args.study or DEFAULT_STUDIES),
            "bgee": setup.bgee,
            "hpa": setup.hpa,
        }
        for name, job in jobs.items():
            if not args.only or args.only == name:
                job()
                setup.publish()
                print("Installed", name, flush=True)


if __name__ == "__main__":
    main()
