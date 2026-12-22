"""Exact cosine search for embeddings supplied by the caller."""

import os
import tempfile
from pathlib import Path
from typing import Annotated

import faiss
import numpy as np
from pydantic import Field
from typing_extensions import TypedDict

from .common import Limit, Provider, tool

IndexName = Annotated[
    str,
    Field(
        pattern=r"^[A-Za-z0-9_-]{1,80}$",
        description="Local index name. Use one embedding model and version per index.",
    ),
]
Vector = Annotated[list[float], Field(min_length=1, description="A nonzero vector of finite numbers.")]


class IndexInfo(TypedDict):
    name: str
    dimension: int
    count: int


class Hit(TypedDict):
    identifier: str
    cosine_similarity: float


def normalized(rows):
    matrix = np.asarray(rows, dtype=np.float64)
    if matrix.ndim != 2 or not np.isfinite(matrix).all():
        raise ValueError("Expected a rectangular matrix of finite numbers.")
    scale = np.max(np.abs(matrix), axis=1, keepdims=True)
    if (scale == 0).any():
        raise ValueError("Zero vectors have no cosine similarity.")
    vectors = np.ascontiguousarray(matrix / scale, dtype=np.float32)
    faiss.normalize_L2(vectors)
    return vectors


class SimilarityTools(Provider):
    """Store normalized vectors on disk and reuse the most recent FAISS index."""

    _cache_key = None

    def _load(self, path):
        state = path.stat()
        key = (path, state.st_ino, state.st_mtime_ns)
        if key != self._cache_key:
            with np.load(path, allow_pickle=False) as data:
                ids, matrix = data["ids"].tolist(), data["vectors"]
            index = faiss.IndexFlatIP(matrix.shape[1])
            index.add(matrix)
            self._cache = (ids, index)
            self._cache_key = key
        return self._cache

    @tool(name="demo", identifiers=["a", "b"], embeddings=[[1, 0], [0, 1]])
    def faiss_create(
        self, name: IndexName, identifiers: list[str], embeddings: list[Vector], overwrite: bool = False
    ) -> IndexInfo:
        """Build a persistent exact cosine index from user-supplied embeddings. One unique identifier per row in order. All rows must have equal dimension. Replacing an existing index requires overwrite=true."""
        if not identifiers or len(identifiers) != len(embeddings):
            raise ValueError("Provide one identifier per vector and at least one vector.")
        if len(set(identifiers)) != len(identifiers) or any(not key.strip() for key in identifiers):
            raise ValueError("Identifiers must be unique and nonempty.")
        vectors = normalized(embeddings)
        path = self.data / "faiss" / f"{name}.npz"
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            staged = Path(tmp) / path.name
            np.savez(staged, ids=np.asarray(identifiers), vectors=vectors)
            if overwrite:
                staged.replace(path)
            else:
                try:
                    os.link(staged, path)
                except FileExistsError as exc:
                    raise ValueError(f"Index {name!r} already exists.") from exc
        _, index = self._load(path)
        return IndexInfo(name=name, dimension=index.d, count=index.ntotal)

    @tool(name="demo", query=[1, 0], k=2)
    def faiss_search(self, name: IndexName, query: Vector, k: Limit = 10) -> list[Hit]:
        """Search an index created by faiss_create. Use the same embedding model. Return up to k identifiers by decreasing cosine similarity, with scores in [-1,1]."""
        identifiers, index = self._load(self.data / "faiss" / f"{name}.npz")
        if len(query) != index.d:
            raise ValueError(f"Expected {index.d} values in query.")
        scores, positions = index.search(normalized([query]), min(k, index.ntotal))
        return [
            Hit(identifier=identifiers[i], cosine_similarity=max(-1.0, min(1.0, float(score))))
            for i, score in zip(positions[0], scores[0])
        ]
