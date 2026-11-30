"""Cached neural embeddings and cosine ranking for retrieval and memory.

The repository already ships an optional, fail-closed
:class:`~mayaworkbench.retrieval.semantic.ApiEmbeddingProvider`. What was
missing is the operational half that makes a remote embedding model usable in
an agent loop:

* **a content-addressed cache** so the same text is never embedded twice, and a
  repeated query does not spend tokens or latency;
* **a provider signature** (name, model and dimension) so vectors from one
  model are never silently reused by another;
* **bounded batching** so one query does not issue one HTTP request per
  document;
* **fail-closed ranking**: if the provider is unavailable the caller receives a
  typed :class:`NeuralUnavailable` error, never a lexical score relabelled as
  neural.

The hashing "embedding" in ``retrieval.semantic`` stays the dependency-free
default and describes itself as lexical. This module is opt-in and always
records which provider actually produced a score.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Protocol, Sequence, runtime_checkable

CACHE_SCHEMA_VERSION = "1"
DEFAULT_BATCH_SIZE = 32
DEFAULT_MAX_ENTRIES = 50_000


class NeuralUnavailable(RuntimeError):
    """The neural provider could not produce vectors; callers must fall back."""


@runtime_checkable
class EmbeddingLike(Protocol):
    name: str
    mode: str
    dimension: int

    def embed(self, text: str) -> list[float]: ...

    def describe(self) -> dict[str, Any]: ...


def cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity; a dimension mismatch is an error, not a zero score."""
    if len(left) != len(right):
        raise NeuralUnavailable(
            f"embedding dimension mismatch: {len(left)} != {len(right)}"
        )
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if not left_norm or not right_norm:
        return 0.0
    return dot / (left_norm * right_norm)


def _text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def provider_signature(provider: EmbeddingLike) -> str:
    """Stable identity of the model behind a provider.

    Two providers that report the same name/model/dimension share a cache;
    anything that differs (including a renamed model) gets its own namespace.
    The signature is derived from ``describe()``, so a provider that lies about
    its model also gets a distinct cache rather than a silent mix.
    """
    described = provider.describe() if hasattr(provider, "describe") else {}
    parts = {
        "name": str(getattr(provider, "name", "")) or str(described.get("name", "")),
        "model": str(described.get("model", "")),
        "dimension": int(getattr(provider, "dimension", 0) or described.get("dimension", 0) or 0),
        "mode": str(getattr(provider, "mode", "")) or str(described.get("mode", "")),
    }
    payload = json.dumps(parts, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


class EmbeddingCache:
    """Content-addressed on-disk vector cache, scoped to one provider signature.

    Layout::

        <root>/<signature>/<first two hex chars>/<text sha256>.json

    Each record stores the text digest, the vector and its dimension. A record
    whose dimension does not match the requested one is treated as a miss (and
    rewritten on the next store), so an edited cache cannot silently corrupt a
    ranking. Writes are atomic: a reader never sees a partial vector.
    """

    def __init__(
        self,
        root: str | Path,
        provider_signature: str,
        *,
        dimension: int | None = None,
        max_entries: int = DEFAULT_MAX_ENTRIES,
    ) -> None:
        if not provider_signature.strip():
            raise ValueError("provider_signature must not be empty")
        if dimension is not None and dimension < 1:
            raise ValueError("dimension must be positive when supplied")
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self.root = Path(root).expanduser().resolve()
        self.signature = provider_signature.strip()
        self.dimension = dimension
        self.max_entries = int(max_entries)
        self.directory = self.root / self.signature

    # ------------------------------------------------------------------ paths
    def _path(self, digest: str) -> Path:
        return self.directory / digest[:2] / f"{digest}.json"

    def _iter_files(self) -> Iterable[Path]:
        if not self.directory.is_dir():
            return ()
        return self.directory.glob("*/*.json")

    # ------------------------------------------------------------------- read
    def get(self, text: str) -> list[float] | None:
        path = self._path(_text_digest(text))
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if raw.get("schema") != CACHE_SCHEMA_VERSION:
            return None
        if raw.get("text_sha256") != _text_digest(text):
            return None
        vector = raw.get("vector")
        if not isinstance(vector, list) or not vector:
            return None
        if self.dimension is not None and len(vector) != self.dimension:
            return None
        try:
            values = [float(value) for value in vector]
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(value) for value in values):
            return None
        return values

    def get_many(self, texts: Sequence[str]) -> dict[str, list[float]]:
        cached: dict[str, list[float]] = {}
        for text in dict.fromkeys(texts):
            vector = self.get(text)
            if vector is not None:
                cached[text] = vector
        return cached

    # ------------------------------------------------------------------ write
    def put(self, text: str, vector: Sequence[float]) -> bool:
        values = [float(value) for value in vector]
        if not values or not all(math.isfinite(value) for value in values):
            return False
        if self.dimension is not None and len(values) != self.dimension:
            return False
        digest = _text_digest(text)
        path = self._path(digest)
        payload = {
            "schema": CACHE_SCHEMA_VERSION,
            "text_sha256": digest,
            "dimension": len(values),
            "vector": values,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(
                prefix=".embed-", dir=str(path.parent), text=True
            )
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    json.dump(payload, stream, separators=(",", ":"))
                os.replace(temporary, path)
            except BaseException:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
        except OSError:
            return False
        return True

    def put_many(self, vectors: Mapping[str, Sequence[float]]) -> int:
        stored = 0
        for text, vector in vectors.items():
            stored += int(self.put(text, vector))
        if stored:
            self.prune()
        return stored

    # -------------------------------------------------------------- lifecycle
    def entries(self) -> int:
        return sum(1 for _ in self._iter_files())

    def stats(self) -> dict[str, Any]:
        files = list(self._iter_files())
        total_bytes = 0
        oldest: float | None = None
        for path in files:
            try:
                stat = path.stat()
            except OSError:
                continue
            total_bytes += stat.st_size
            oldest = stat.st_mtime if oldest is None else min(oldest, stat.st_mtime)
        return {
            "provider_signature": self.signature,
            "directory": str(self.directory),
            "entries": len(files),
            "bytes": total_bytes,
            "max_entries": self.max_entries,
            "oldest_mtime": oldest,
        }

    def prune(self, *, target_ratio: float = 0.9) -> int:
        """Evict the oldest records once the cache exceeds ``max_entries``.

        Eviction is best effort and never deletes outside the provider
        signature directory. It returns the number of removed records.
        """
        if not 0.0 < target_ratio <= 1.0:
            raise ValueError("target_ratio must be in (0, 1]")
        files = list(self._iter_files())
        if len(files) <= self.max_entries:
            return 0
        keep = max(1, int(self.max_entries * target_ratio))
        def _mtime(path: Path) -> float:
            try:
                return path.stat().st_mtime
            except OSError:
                return 0.0

        files.sort(key=_mtime)
        removed = 0
        for path in files[: max(0, len(files) - keep)]:
            try:
                path.unlink()
                removed += 1
            except OSError:
                continue
        return removed

    def clear(self) -> int:
        removed = 0
        for path in list(self._iter_files()):
            try:
                path.unlink()
                removed += 1
            except OSError:
                continue
        return removed

    def describe(self) -> dict[str, Any]:
        return {
            "kind": "embedding_cache",
            "provider_signature": self.signature,
            "max_entries": self.max_entries,
            **{key: value for key, value in self.stats().items() if key != "max_entries"},
        }


@dataclass(frozen=True)
class NeuralHit:
    document_id: str
    score: float
    cached: bool

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.document_id, "score": round(self.score, 6), "cached": self.cached}


class NeuralRanker:
    """Embed documents through a provider, caching vectors by content.

    ``rank`` returns every document that produced a finite vector, sorted by
    cosine similarity. It never invents a score: a provider failure raises
    :class:`NeuralUnavailable` so the caller can keep its lexical ranking and
    record that neural scores were unavailable.
    """

    def __init__(
        self,
        provider: EmbeddingLike,
        *,
        cache: EmbeddingCache | None = None,
        batch_size: int = DEFAULT_BATCH_SIZE,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self.provider = provider
        self.batch_size = int(batch_size)
        self.cache = cache

    def describe(self) -> dict[str, Any]:
        described = self.provider.describe() if hasattr(self.provider, "describe") else {}
        return {
            "kind": "neural_ranker",
            "provider": described or {"name": getattr(self.provider, "name", "")},
            "cache": self.cache.describe() if self.cache is not None else None,
            "batch_size": self.batch_size,
        }

    # ---------------------------------------------------------------- vectors
    def _provider_vectors(self, texts: Sequence[str]) -> list[list[float]]:
        batch = getattr(self.provider, "embed_batch", None)
        try:
            if callable(batch):
                vectors = list(batch(list(texts)))
            else:
                vectors = [self.provider.embed(text) for text in texts]
        except Exception as exc:  # noqa: BLE001 - typed, redacted by provider
            raise NeuralUnavailable(
                f"neural provider failed: {type(exc).__name__}: {exc}"[:400]
            ) from None
        if len(vectors) != len(texts):
            raise NeuralUnavailable(
                f"neural provider returned {len(vectors)} vectors for {len(texts)} texts"
            )
        checked: list[list[float]] = []
        for vector in vectors:
            values = [float(value) for value in vector]
            if not values or not all(math.isfinite(value) for value in values):
                raise NeuralUnavailable("neural provider returned a non-finite vector")
            checked.append(values)
        return checked

    def embed(self, texts: Sequence[str]) -> tuple[list[list[float]], int]:
        """Return vectors in input order plus the number served from cache."""
        ordered = list(dict.fromkeys(texts))
        cached = self.cache.get_many(ordered) if self.cache is not None else {}
        missing = [text for text in ordered if text not in cached]
        fetched: dict[str, list[float]] = {}
        for start in range(0, len(missing), self.batch_size):
            chunk = missing[start : start + self.batch_size]
            vectors = self._provider_vectors(chunk)
            for text, vector in zip(chunk, vectors):
                fetched[text] = vector
        if self.cache is not None and fetched:
            self.cache.put_many(fetched)
        merged = {**cached, **fetched}
        return [merged[text] for text in texts], len(cached)

    def rank(self, query: str, documents: Mapping[str, str]) -> list[NeuralHit]:
        if not documents:
            return []
        ids = list(documents)
        texts = [documents[item] for item in ids]
        vectors, cached_count = self.embed([query, *texts])
        query_vector, document_vectors = vectors[0], vectors[1:]
        hits: list[NeuralHit] = []
        for document_id, vector in zip(ids, document_vectors):
            hits.append(
                NeuralHit(
                    document_id=document_id,
                    score=cosine(query_vector, vector),
                    cached=cached_count > 0,
                )
            )
        hits.sort(key=lambda item: (-item.score, item.document_id))
        return hits

    def similarities(self, query: str, documents: Mapping[str, str]) -> dict[str, float]:
        """Convenience map for callers that fuse neural scores with other signals."""
        return {hit.document_id: hit.score for hit in self.rank(query, documents)}


def cache_root(home: str | Path) -> Path:
    """Default cache location under a Maya home directory."""
    return Path(home).expanduser() / "cache" / "embeddings"


def build_ranker(
    provider: EmbeddingLike,
    *,
    home: str | Path,
    max_entries: int = DEFAULT_MAX_ENTRIES,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> NeuralRanker:
    """Build a ranker with a provider-scoped cache under ``home``."""
    dimension = int(getattr(provider, "dimension", 0) or 0) or None
    cache = EmbeddingCache(
        cache_root(home),
        provider_signature(provider),
        dimension=dimension,
        max_entries=max_entries,
    )
    return NeuralRanker(provider, cache=cache, batch_size=batch_size)


def cache_status(home: str | Path, provider: EmbeddingLike) -> dict[str, Any]:
    dimension = int(getattr(provider, "dimension", 0) or 0) or None
    cache = EmbeddingCache(
        cache_root(home), provider_signature(provider), dimension=dimension
    )
    return cache.stats()


def clear_cache(home: str | Path, provider: EmbeddingLike) -> int:
    dimension = int(getattr(provider, "dimension", 0) or 0) or None
    cache = EmbeddingCache(
        cache_root(home), provider_signature(provider), dimension=dimension
    )
    return cache.clear()


__all__ = [
    "CACHE_SCHEMA_VERSION",
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_MAX_ENTRIES",
    "EmbeddingCache",
    "EmbeddingLike",
    "NeuralHit",
    "NeuralRanker",
    "NeuralUnavailable",
    "build_ranker",
    "cache_root",
    "cache_status",
    "clear_cache",
    "cosine",
    "provider_signature",
]
