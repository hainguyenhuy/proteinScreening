"""Molecular argument types and shared tool infrastructure."""

from typing import Annotated

from pydantic import AfterValidator, Field

from .._common import DATA, Accession, Limit, Offset, Provider, client, download, tool

__all__ = [
    "DATA",
    "PDBID",
    "Accession",
    "Chain",
    "Limit",
    "Offset",
    "Provider",
    "client",
    "download",
    "tool",
]


def normalize_pdb_id(value):
    # Legacy entries can also be written as pdb_0000XXXX.
    return value[-4:] if value.lower().startswith("pdb_0000") and value[-4].isdigit() else value


PDBID = Annotated[
    str,
    Field(
        pattern=r"^([0-9][A-Za-z0-9]{3}|[Pp][Dd][Bb]_[A-Za-z0-9]{8})$",
        description="PDB entry ID such as 4HHB.",
    ),
    AfterValidator(normalize_pdb_id),
]
Chain = Annotated[
    str, Field(min_length=1, max_length=20, description="Case-sensitive PDB author chain ID.")
]
