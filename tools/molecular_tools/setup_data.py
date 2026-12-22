"""Download AAindex1 and index the complete annotated Swiss-Prot flat file."""

import argparse
import gzip
import hashlib
import json
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
import zlib
from contextlib import closing
from pathlib import Path

from .common import DATA, client, download

AA_URL = "https://www.genome.jp/ftp/db/community/aaindex/aaindex1"
BASE = "https://ftp.uniprot.org/pub/databases/uniprot/current_release/knowledgebase/complete"
ARCHIVE = "uniprot_sprot.dat.gz"


def checksum(path, algorithm="sha256"):
    digest = hashlib.new(algorithm)
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def release_info(path):
    doc = ET.parse(path)
    tag = doc.find(f".//{{*}}file[@name='{ARCHIVE}']")
    if tag is None:
        raise ValueError("No Swiss-Prot archive in UniProt release metadata")
    return doc.findtext("{*}version"), tag.findtext(".//{*}hash[@type='md5']")


def records(archive):
    """Split on complete record terminators without decompressing to disk."""
    tail = b""
    with gzip.open(archive) as source:
        while chunk := source.read(4 * 1024 * 1024):
            *batch, tail = (tail + chunk).split(b"\n//\n")
            for record in batch:
                header, accessions, _ = record.split(b"\n", 2)
                if not (
                    header.startswith(b"ID   ")
                    and b" Reviewed;" in header
                    and accessions.startswith(b"AC   ")
                ):
                    raise ValueError("Unexpected Swiss-Prot record header")
                yield (
                    accessions.split(b";", 1)[0][5:].decode(),
                    header.split()[1].decode(),
                    zlib.compress(record + b"\n//\n", 1),
                )
    if tail.strip():
        raise ValueError("Incomplete Swiss-Prot record")


def build_index(archive, target, release, md5):
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / target.name
        with closing(sqlite3.connect(staged)) as db:
            db.execute("CREATE TABLE proteins(accession TEXT, entry TEXT, record BLOB)")
            db.executemany("INSERT INTO proteins VALUES (?, ?, ?)", records(archive))
            count = db.execute("SELECT count(*) FROM proteins").fetchone()[0]
            if not count:
                raise ValueError("Empty Swiss-Prot archive")
            db.execute("CREATE UNIQUE INDEX by_ac ON proteins(accession)")
            db.execute("CREATE UNIQUE INDEX by_entry ON proteins(entry)")
            db.execute("CREATE TABLE metadata(release TEXT, md5 TEXT, records INTEGER)")
            db.execute("INSERT INTO metadata VALUES (?, ?, ?)", (release, md5, count))
            db.commit()
        staged.replace(target)
    return count


def prepare(folder=DATA, refresh=False):
    from .sequence import parse_aaindex

    aa = folder / "aaindex" / "aaindex1"
    swiss = folder / "swissprot"
    meta, archive = swiss / "RELEASE.metalink", swiss / ARCHIVE
    index = swiss / "swissprot.sqlite"
    with client() as session:
        if refresh or not aa.exists():
            download(session, AA_URL, aa, parse_aaindex)
        if refresh or not meta.exists():
            download(session, f"{BASE}/{meta.name}", meta, release_info)
        release, md5 = release_info(meta)

        def verify(path):
            if checksum(path, "md5") != md5:
                raise ValueError("Swiss-Prot checksum mismatch. Retry with --refresh.")

        if refresh or not archive.exists():
            download(session, f"{BASE}/{ARCHIVE}", archive, verify)
        else:
            verify(archive)

    state = None
    if index.exists():
        with closing(sqlite3.connect(index)) as db:
            state = db.execute("SELECT release, md5, records FROM metadata").fetchone()
    if refresh or not state or state[:2] != (release, md5):
        print("Indexing Swiss-Prot...", flush=True)
        count = build_index(archive, index, release, md5)
    else:
        count = state[2]
    manifest = {
        "aaindex1": {"url": AA_URL, "records": len(parse_aaindex(aa)), "sha256": checksum(aa)},
        "swissprot": {
            "url": f"{BASE}/{ARCHIVE}",
            "release": release,
            "records": count,
            "md5": md5,
            "sha256": checksum(archive),
        },
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="Fetch current releases and rebuild")
    prepare(refresh=parser.parse_args().refresh)
