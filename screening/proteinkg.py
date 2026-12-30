"""Build and read the ProteinKG25 protein–GO index.

Run `python -m screening.proteinkg` from the project root. For offline rebuilds
put the original ProteinKG25.zip from https://zjunlp.github.io/project/ProteinKG25/
in data/kg25/. The archive contains overlapping train, valid and test records.
Use their union and retain original relation IDs, including negative qualifiers.
Only GO names are retained from go_def.txt. Definitions and GO–GO edges are
not part of this index. Mask the focal protein's MF edges at graph construction.
"""

import argparse
import re
import shutil
import sqlite3
from contextlib import closing
from hashlib import sha256
from io import TextIOWrapper
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1] / "data" / "kg25"
ARCHIVE = "ProteinKG25.zip"
INDEX = ROOT / "index.sqlite"
FILE_ID = "1iTC2-zbvYZCDhWM_wxRufCvV6vvPk8HR"
URL = f"https://drive.usercontent.google.com/download?id={FILE_ID}&export=download&confirm=t"
SHA256 = "1c08d1d8fdededed72cc20126ffe356d219a1ca2e9b6d7aecfcda5025a4371c4"
ASPECTS = {"Function": "MF", "Process": "BP", "Component": "CC"}


def verify(path):
    digest = sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != SHA256:
        raise ValueError(f"Unexpected ProteinKG25 archive SHA-256 for {path}")


def _lines(archive, member):
    with TextIOWrapper(archive.open(f"ProteinKG25/{member}.txt"), encoding="utf-8") as f:
        for line in f:
            yield line.strip()


def _identifiers(archive, member):
    # go_type, go_def and protein_seq share zero-based row indices with these IDs.
    for row, line in enumerate(_lines(archive, member)):
        identifier, index = line.split()
        if int(index) != row:
            raise ValueError(f"Misaligned {member} ID on row {row}")
        yield row, identifier


def _proteins(archive):
    ids = _identifiers(archive, "protein2id")
    for (i, accession), seq in zip(ids, _lines(archive, "protein_seq"), strict=True):
        if not seq.isascii() or not seq.isalpha() or not seq.isupper():
            raise ValueError(f"Invalid sequence for {accession}")
        yield i, accession, seq, sha256(seq.encode()).digest()


def _terms(archive):
    rows = zip(
        _identifiers(archive, "go2id"), _lines(archive, "go_type"),
        _lines(archive, "go_def"), strict=True,
    )
    for (i, go), kind, definition in rows:
        name, delimiter, _ = definition.partition(": ")
        if not re.fullmatch(r"GO:[0-9]{7}", go) or not name or not delimiter or kind not in ASPECTS:
            raise ValueError(f"Malformed GO record on row {i}")
        yield i, go, ASPECTS[kind], name


def _triples(archive, split):
    lines = _lines(archive, f"protein_go_{split}_triplet")
    header = next(lines)
    # Only the valid file carries a count in the released archive.
    count = int(header) if header.isdecimal() else None
    records = lines if count is not None else chain([header], lines)
    n = 0
    for n, line in enumerate(records, 1):
        protein, relation, go = line.split()
        yield int(protein), int(go), int(relation)
    if not n or (count is not None and count != n):
        raise ValueError(f"Unexpected number of {split} triples")


def _populate(db, archive):
    db.executescript("""
        PRAGMA cache_size = -262144;
        CREATE TABLE protein (
            id INTEGER PRIMARY KEY, accession TEXT UNIQUE, sequence TEXT, digest BLOB
        );
        CREATE TABLE term (id INTEGER PRIMARY KEY, go TEXT UNIQUE, aspect TEXT, label TEXT);
        CREATE TABLE relation (id INTEGER PRIMARY KEY, name TEXT UNIQUE);
        CREATE TABLE edge (
            protein INTEGER REFERENCES protein, term INTEGER REFERENCES term,
            relation INTEGER REFERENCES relation,
            PRIMARY KEY (protein, term, relation)
        ) WITHOUT ROWID;
    """)
    db.executemany("INSERT INTO protein VALUES (?,?,?,?)", _proteins(archive))
    db.execute("CREATE INDEX by_digest ON protein(digest)")
    db.executemany("INSERT INTO term VALUES (?,?,?,?)", _terms(archive))
    db.executemany("INSERT INTO relation VALUES (?,?)", _identifiers(archive, "relation2id"))
    for split in ("train", "valid", "test"):
        db.executemany("INSERT OR IGNORE INTO edge VALUES (?,?,?)", _triples(archive, split))
    # Verify references once after loading millions of overlapping records.
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Invalid ProteinKG25 triple reference")
    db.commit()
    return {name: db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            for name in ("protein", "term", "edge")}


def build(root=ROOT):
    """Cache the verified release and atomically replace the local index."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    source = root / ARCHIVE
    with TemporaryDirectory(dir=root) as tmp:
        if not source.exists():
            download = Path(tmp) / ARCHIVE
            with urlopen(URL, timeout=90) as response, download.open("wb") as f:
                shutil.copyfileobj(response, f)
            verify(download)
            download.replace(source)
        else:
            verify(source)
        index = Path(tmp) / INDEX.name
        with ZipFile(source) as archive, closing(sqlite3.connect(index)) as db:
            counts = _populate(db, archive)
        index.replace(root / INDEX.name)
        return counts


class ProteinKG:
    """Read-only index. Returned annotations have no focal-protein filter."""

    def __init__(self, path=INDEX):
        self.db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.db.close()

    def accessions(self, sequence: str) -> list[str]:
        """All exact sequence matches. Identity resolution must still check taxonomy."""
        matches = self.db.execute(
            "SELECT accession FROM protein WHERE digest=? AND sequence=? ORDER BY accession",
            (sha256(sequence.encode()).digest(), sequence),
        )
        return [row[0] for row in matches]

    def sequence(self, accession: str) -> str | None:
        row = self.db.execute(
            "SELECT sequence FROM protein WHERE accession=?", (accession,)
        ).fetchone()
        return row[0] if row else None

    def relations(self, accession: str) -> list[tuple[str, str, str, str]]:
        """Return (GO ID, aspect, label, relation), including NOT| qualifiers."""
        return self.db.execute("""
            SELECT t.go, t.aspect, t.label, r.name
            FROM protein p JOIN edge e ON p.id=e.protein
            JOIN term t ON t.id=e.term JOIN relation r ON r.id=e.relation
            WHERE p.accession=? ORDER BY e.term, e.relation
        """, (accession,)).fetchall()

    def terms(self, accession: str) -> list[tuple[str, str, str]]:
        """Distinct (GO ID, aspect, label) with at least one positive assertion."""
        return list(dict.fromkeys(
            (go, aspect, label) for go, aspect, label, relation in self.relations(accession)
            if not relation.startswith("NOT|")
        ))

    def molecular_functions(self, accession: str) -> dict[str, str]:
        """All positive MF annotations for the accession, deduplicated across splits."""
        return {go: label for go, aspect, label in self.terms(accession) if aspect == "MF"}

    def function_vocabulary(self) -> dict[str, str]:
        """The complete MF vocabulary, independent of any protein's annotations."""
        return dict(self.db.execute("SELECT go, label FROM term WHERE aspect='MF'"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    print(build(parser.parse_args().root))
