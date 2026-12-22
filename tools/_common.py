"""Shared tool metadata, paths and HTTP transport."""

import tempfile
from pathlib import Path
from typing import Annotated

import requests
from pydantic import Field
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DATA = Path(__file__).resolve().parents[1] / "data"


def client():
    session = requests.Session()
    retries = Retry(total=3, backoff_factor=0.6, status_forcelist=[429, 500, 502, 503, 504])
    session.mount("https://", HTTPAdapter(max_retries=retries))
    return session


def download(session, url, path, check):
    """Only publish a file once the complete response has passed validation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        with session.get(url, stream=True, timeout=(15, 120)) as response:
            response.raise_for_status()
            with staged.open("wb") as out:
                for chunk in response.iter_content(1024 * 1024):
                    out.write(chunk)
        check(staged)
        staged.replace(path)


Accession = Annotated[
    str,
    Field(
        pattern=r"^[A-Za-z0-9]{6}(?:[A-Za-z0-9]{4})?(?:-[1-9][0-9]*)?$",
        description="UniProt accession, optionally with isoform suffix.",
    ),
]


Offset = Annotated[int, Field(ge=0, description="Number of matching rows to skip.")]
Limit = Annotated[int, Field(ge=1, le=1000, description="Maximum number of rows to return.")]


class Provider:
    def __init__(self, data_dir, session):
        self.data = Path(data_dir).resolve()
        self.session = session


def tool(**example):
    """Expose only explicitly decorated methods to agents."""

    def register(method):
        method.example = example
        return method

    return register
