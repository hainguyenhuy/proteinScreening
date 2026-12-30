"""Data boundary. A task contains no MoonProt annotation or literature."""

import getpass
import json
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field
from pymongo import MongoClient
from pymongo.errors import PyMongoError

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def save(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as f:
        f.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    Path(f.name).replace(path)


@contextmanager
def database():
    # Do not forward a local password to an unrelated shell-supplied host.
    config = dotenv_values(ENV_FILE, interpolate=False)
    uri = os.environ.get("MONGODB_URI", config.get("MONGODB_URI"))
    password = os.getenv("MONGODB_PASSWORD")
    if password is None and "MONGODB_URI" not in os.environ and uri:
        password = config.get("MONGODB_PASSWORD")
    uri = uri or getpass.getpass("MongoDB URI: ")
    try:
        address = urlsplit(uri)
        auth = {}
        if (
            address.username
            and address.password is None
            and "authmechanism=" not in address.query.lower()
        ):
            auth["password"] = password or getpass.getpass("MongoDB password: ")
        client = MongoClient(
            uri,
            **auth,
            appname="proteinScreening",
            serverSelectionTimeoutMS=12000,
            connectTimeoutMS=8000,
            socketTimeoutMS=30000,
        )
    except (PyMongoError, ValueError, TypeError) as exc:
        raise RuntimeError(f"Invalid MongoDB configuration ({type(exc).__name__})") from None
    try:
        with client:
            yield client["protein_function_discovery"]
    except PyMongoError as exc:
        raise RuntimeError(f"MongoDB operation failed ({type(exc).__name__})") from None


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sequence: str = Field(pattern=r"^[ACDEFGHIKLMNPQRSTVWYUBZOXJ]+$")
    accession: str | None = None
    gene: str | None = None
    species: str | None = None
    taxon: int | None = None


def target_for(db, mid):
    mapping = db.moonprot.find_one(
        {"moonprot_id": mid, "mapping_status": "resolved"},
        {"protein_id": 1, "mapping.source_taxonomy_id": 1},
    )
    if not mapping or not mapping.get("protein_id"):
        raise ValueError(f"MoonProt {mid} has no resolved mapping")
    ac = mapping["protein_id"]
    row = db.proteins.find_one(
        {"_id": ac, "uniprot_accession": ac},
        {"sequence": 1, "gene_name": 1, "organism": 1, "sequence_length": 1},
    )
    if not row or row["organism"]["taxonomy_id"] != mapping["mapping"]["source_taxonomy_id"]:
        raise ValueError(f"MoonProt {mid} has no taxon-matched sequence")
    if len(row["sequence"]) != row["sequence_length"]:
        raise ValueError(f"Sequence length mismatch for {ac}")
    return Target(
        sequence=row["sequence"],
        accession=ac,
        gene=row.get("gene_name"),
        species=row["organism"]["species"],
        taxon=row["organism"]["taxonomy_id"],
    )


def feedback_for(db, mid, accession, directory):
    row = db.moonprot.find_one(
        {"moonprot_id": mid, "protein_id": accession, "mapping_status": "resolved"},
        {"functions": 1},
    )
    if not row or not row.get("functions"):
        raise ValueError(f"Missing or changed ground truth for MoonProt {mid}")
    studies = json.loads((directory / f"{mid}.json").read_text())
    if studies["moonprot_id"] != mid or studies["protein_id"] != accession:
        raise ValueError("Publication index is stale or belongs to a different protein")
    return {"functions": row["functions"], "studies": studies}
