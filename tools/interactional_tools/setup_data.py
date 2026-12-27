"""Install curated TF networks, chromosome annotations and RNA–protein interactions."""

import argparse
import gzip
import hashlib
import json
import re
import shutil
import sqlite3
import tarfile
import tempfile
from contextlib import closing
from pathlib import Path

import duckdb

from .._common import DATA, client, download
from .sources import (
    BIOPLEX,
    BIOPLEX_COLUMNS,
    BIOPLEX_FILES,
    GENCODE,
    RELEASES,
    RNA_FILE,
    RNA_SHA256,
    RNA_URL,
    TRRUST,
)

ATTR = re.compile(
    r'(?:^|; )(gene_id|gene_type|gene_name|transcript_id|transcript_type|transcript_name) "([^"]+)"'
)


def checksum(path, algorithm="sha256"):
    digest = hashlib.new(algorithm)
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def check_trrust(path):
    rows = path.read_text().splitlines()
    for row in rows:
        tf, target, mode, publications = row.split("\t")
        if not (tf and target and publications and mode in {"Activation", "Repression", "Unknown"}):
            raise ValueError("Invalid TRRUST record")
    if not rows:
        raise ValueError("Empty TRRUST file")
    return len(rows)


def gtf_features(path):
    with gzip.open(path, "rb") as stream:
        for raw in stream:
            if raw.startswith(b"#") or not (b"\tgene\t" in raw or b"\ttranscript\t" in raw):
                continue
            chrom, _, kind, start, end, _, strand, _, attrs = raw.decode().split("\t", 8)
            if kind not in ("gene", "transcript"):
                continue
            a = dict(ATTR.findall(attrs))
            gid, tid = a["gene_id"], a.get("transcript_id")
            yield (
                chrom,
                int(start),
                int(end),
                strand,
                kind,
                gid,
                a["gene_name"],
                a["gene_type"],
                tid,
                a.get("transcript_name"),
                a.get("transcript_type"),
                gid.split(".")[0],
                tid.split(".")[0] if tid else None,
            )


def build_gencode(source, target):
    with closing(sqlite3.connect(target)) as db:
        db.execute("""CREATE TABLE features(
          chrom TEXT, start INTEGER, end INTEGER, strand TEXT, feature TEXT,
          gene_id TEXT, gene_name TEXT COLLATE NOCASE, gene_type TEXT, transcript_id TEXT,
          transcript_name TEXT COLLATE NOCASE, transcript_type TEXT, gene_base TEXT, transcript_base TEXT)""")
        db.executemany("INSERT INTO features VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", gtf_features(source))
        for name in ("gene_name", "transcript_name", "gene_base", "transcript_base"):
            db.execute(f"CREATE INDEX idx_{name} ON features({name})")
        db.execute("CREATE INDEX idx_locus ON features(chrom,start,end)")
        counts = dict(db.execute("SELECT feature,count(*) FROM features GROUP BY feature"))
        if set(counts) != {"gene", "transcript"}:
            raise ValueError("Missing GENCODE features")
        db.commit()
    return counts


def check_rna(path):
    with tarfile.open(path, "r:gz") as archive:
        member = archive.next()
        if not member or not member.isfile() or member.name != "Download_data_RP.txt":
            raise ValueError("Expected the RNAInter RNA–protein archive")
        return member.size


def verify_rna_release(path):
    check_rna(path)
    if checksum(path) != RNA_SHA256:
        raise ValueError(
            "The RNAInter download differs from the v4.0 snapshot. Check the source and release."
        )


def build_rna(source, target):
    """Read only the expected regular file. Store one compressed, protein-sorted Parquet dataset."""
    expected_size = check_rna(source)
    raw = target.parent / "rpi.tsv"
    with (
        tarfile.open(source, "r|gz") as archive,
        raw.open("wb") as out,
        archive.extractfile(archive.next()) as stream,
    ):
        shutil.copyfileobj(stream, out, length=1024 * 1024)
    if raw.stat().st_size != expected_size:
        raise ValueError("Incomplete RNAInter file")
    with duckdb.connect(
        config={"threads": 4, "memory_limit": "4GB", "temp_directory": str(target.parent / "tmp")}
    ) as db:
        db.execute("SET preserve_insertion_order=false")
        db.execute(
            """CREATE TEMP TABLE rpi AS SELECT RNAInterID AS interaction_id,
                "Interactor1.Symbol" AS rna, Category1 AS rna_type, Species1 AS rna_species,
                "Interactor2.Symbol" AS protein, Category2 AS protein_type, Species2 AS protein_species,
                Raw_ID1 AS rna_id, Raw_ID2 AS protein_id, CAST(score AS DOUBLE) AS score,
                strong, weak, predict AS prediction
            FROM read_csv(?, delim='\t', header=true, quote='', escape='', all_varchar=true,
                      nullstr=['N/A',''], parallel=true)""",
            [str(raw)],
        )
        count = db.execute("SELECT count(*) FROM rpi").fetchone()[0]
        if not count:
            raise ValueError("Empty RNAInter dataset")
        db.execute(
            """COPY (SELECT *, upper(protein) AS symbol_key FROM rpi
                    ORDER BY symbol_key, protein_species, score DESC)
                  TO ? (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 32768)""",
            [str(target)],
        )
        return {"interactions": count}


def check_bioplex(path):
    with path.open() as stream:
        header = stream.readline().rstrip("\n").replace('"', "").split("\t")
        if header != BIOPLEX_COLUMNS or not stream.readline():
            raise ValueError(f"Unexpected BioPlex table {path.name}")


def build_bioplex(sources, target):
    """Store each pair in both directions. Isoform suffixes stay on the partner only."""
    with closing(sqlite3.connect(target)) as db:
        db.execute(
            """CREATE TABLE edges(accession TEXT, partner_accession TEXT, symbol TEXT,
            partner_symbol TEXT, cell_line TEXT, probability REAL)"""
        )
        counts = {}
        for line, path in sources.items():
            rows = []
            with path.open() as stream:
                next(stream)
                for raw in stream:
                    _, _, a, b, sa, sb, _, _, p = (v.strip('"') for v in raw.rstrip("\n").split("\t"))
                    rows.append((a.split("-")[0], b, sa, sb, line, float(p)))
                    if a.split("-")[0] != b.split("-")[0]:
                        rows.append((b.split("-")[0], a, sb, sa, line, float(p)))
            db.executemany("INSERT INTO edges VALUES (?,?,?,?,?,?)", rows)
            counts[line] = len(rows)
        db.execute("CREATE INDEX by_accession ON edges(accession, probability DESC)")
        db.commit()
    return counts


def prepare(folder=DATA, only=None, refresh=False):
    manifest_path = folder / "interaction_manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    with client() as session:

        def install(group, name, url, check, *, suffix=None, build=None, **metadata):
            if only and group not in only:
                return
            path = folder / group / name
            if refresh or not path.is_file():
                print("Downloading", name, flush=True)
                download(session, url, path, check)
            check(path)
            key = f"{group}/{name}"
            sha = checksum(path)
            old = manifest.get(key, {})
            if build:
                target = path.parent / suffix
                if refresh or not target.exists() or old.get("sha256") != sha:
                    print("Indexing", name, flush=True)
                    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
                        staged = Path(tmp) / target.name
                        counts = build(path, staged)
                        staged.replace(target)
                else:
                    counts = old["counts"]
            else:
                counts = {"records": check_trrust(path)}
            manifest[key] = {"url": url, "sha256": sha, "counts": counts, **metadata}
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                dest = Path(tmp) / manifest_path.name
                dest.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
                dest.replace(manifest_path)
            print(key, counts, flush=True)

        for species, (release, assembly, md5) in RELEASES.items():
            name = f"trrust_rawdata.{species}.tsv"
            install("trrust", name, f"{TRRUST}/{name}", check_trrust, release="2", species=species)
            name = f"gencode.v{release}.annotation.gtf.gz"

            def verify(path, expected=md5):
                if checksum(path, "md5") != expected:
                    raise ValueError(f"GENCODE release checksum mismatch for {path.name}")

            install(
                "gencode",
                name,
                f"{GENCODE}/Gencode_{species}/release_{release}/{name}",
                verify,
                suffix=f"{species}.sqlite",
                build=build_gencode,
                release=release,
                species=species,
                assembly=assembly,
                md5=md5,
            )
        install(
            "rnainter",
            RNA_FILE,
            RNA_URL,
            verify_rna_release,
            suffix="rpi.parquet",
            build=build_rna,
            release="4.0",
        )

        if not only or "bioplex" in only:
            sources = {}
            for line, name in BIOPLEX_FILES.items():
                path = folder / "bioplex" / name
                if refresh or not path.is_file():
                    print("Downloading", name, flush=True)
                    download(session, f"{BIOPLEX}/{name}", path, check_bioplex)
                check_bioplex(path)
                sources[line] = path
            index = folder / "bioplex" / "bioplex.sqlite"
            digests = {n: checksum(p) for n, p in sources.items()}
            old = manifest.get("bioplex/bioplex.sqlite", {})
            if refresh or not index.exists() or old.get("sources") != digests:
                print("Indexing BioPlex", flush=True)
                with tempfile.TemporaryDirectory(dir=index.parent) as tmp:
                    staged = Path(tmp) / index.name
                    counts = build_bioplex(sources, staged)
                    staged.replace(index)
            else:
                counts = old["counts"]
            manifest["bioplex/bioplex.sqlite"] = {
                "counts": counts,
                "release": "3.0",
                "sources": digests,
                "urls": {n: f"{BIOPLEX}/{n}" for n in BIOPLEX_FILES.values()},
            }
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                dest = Path(tmp) / manifest_path.name
                dest.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
                dest.replace(manifest_path)
            print("bioplex", counts, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", nargs="+", choices=["bioplex", "gencode", "rnainter", "trrust"])
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    prepare(only=args.only, refresh=args.refresh)
