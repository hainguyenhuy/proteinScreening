"""Offline, exact sequence identification for a single FASTA or JSON target."""

import hashlib
import sqlite3
import tempfile
import zlib
from contextlib import closing
from io import BytesIO
from pathlib import Path

from Bio import SeqIO, SwissProt

from tools._common import DATA

from .storage import Target


def load_target(path):
    if path.suffix.lower() == ".json":
        return Target.model_validate_json(path.read_text())
    # Do not copy functional annotations from FASTA headers into the task.
    return Target(sequence=str(SeqIO.read(path, "fasta").seq).upper())


def sequence_keys(db):
    for ac, blob in db.execute("SELECT accession, record FROM proteins"):
        residues = zlib.decompress(blob).rsplit(b"\nSQ   ", 1)[1].split(b"\n", 1)[1]
        sequence = b"".join(residues.split(b"//", 1)[0].split())
        yield hashlib.sha256(sequence).digest(), ac


def resolve(target, directory=DATA / "swissprot"):
    """Narrow by sequence digest, then verify full sequences and supplied metadata."""
    path = directory / "swissprot.sqlite"
    if not path.exists():
        return target
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if target.accession:
            candidates = [target.accession]
        else:
            version = db.execute("SELECT md5 FROM metadata").fetchone()[0]
            index = directory / f"exact-{version}.sqlite"
            if not index.exists():
                with tempfile.TemporaryDirectory(dir=directory) as tmp:
                    staged = Path(tmp) / "index.sqlite"
                    with closing(sqlite3.connect(staged)) as out:
                        out.execute("CREATE TABLE sequences (digest BLOB, accession TEXT)")
                        out.executemany("INSERT INTO sequences VALUES (?,?)", sequence_keys(db))
                        out.execute("CREATE INDEX by_digest ON sequences(digest)")
                        out.commit()
                    staged.replace(index)
            digest = hashlib.sha256(target.sequence.encode()).digest()
            with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as lookup:
                candidates = [
                    r[0]
                    for r in lookup.execute(
                        "SELECT accession FROM sequences WHERE digest=?", (digest,)
                    )
                ]
        matches = []
        for ac in candidates:
            row = db.execute("SELECT record FROM proteins WHERE accession=?", (ac,)).fetchone()
            if not row:
                continue
            record = SwissProt.read(BytesIO(zlib.decompress(row[0])))
            species = record.organism.split(" (")[0].rstrip(".")
            taxon = int(record.taxonomy_id[0])
            genes = [g["Name"].split(" {")[0] for g in record.gene_name if "Name" in g]
            if (
                record.sequence != target.sequence
                or (target.taxon and taxon != target.taxon)
                or (target.species and species != target.species)
                or (target.gene and genes and target.gene not in genes)
            ):
                if target.accession:
                    raise ValueError("Target and supplied accession disagree with local Swiss-Prot")
                continue
            matches.append(
                Target(
                    sequence=target.sequence,
                    accession=ac,
                    species=species,
                    taxon=taxon,
                    gene=target.gene or (genes[0] if len(genes) == 1 else None),
                )
            )
            if len(matches) > 1:
                return target
        return matches[0] if matches else target
