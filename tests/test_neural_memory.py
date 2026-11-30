"""Cached neural embeddings and budgeted memory recall (Phase 8).

Both features exist to keep one promise: a score that says "neural" must come
from a provider, and a memory pack must show what it excluded and why.
"""

from __future__ import annotations

import json
import math
from datetime import timedelta

import pytest

from mayaworkbench.clock import utcnow
from mayaworkbench.domain.enums import MemoryKind, MemoryStatus
from mayaworkbench.memory.recall import build_recall_pack, salience
from mayaworkbench.retrieval.neural import (
    EmbeddingCache,
    NeuralRanker,
    NeuralUnavailable,
    cosine,
    provider_signature,
)


class FakeEmbeddingProvider:
    """Deterministic provider double; no network and no secret."""

    name = "fake-embeddings"
    mode = "TEST"

    def __init__(self, *, model: str = "fake-v1", dim: int = 4, fail: bool = False):
        self.model = model
        self._dim = dim
        self.fail = fail
        self.calls: list[list[str]] = []

    @property
    def dimension(self) -> int:
        return self._dim

    def describe(self):
        return {
            "name": self.name,
            "mode": self.mode,
            "model": self.model,
            "dimension": self._dim,
            "semantic": True,
        }

    def _vector(self, text: str) -> list[float]:
        lowered = text.lower()
        return [
            1.0 if "token" in lowered else 0.0,
            1.0 if "attention" in lowered else 0.0,
            1.0 if "cache" in lowered else 0.0,
            0.2,
        ]

    def embed(self, text: str) -> list[float]:
        return self._vector(text)

    def embed_batch(self, texts):
        if self.fail:
            raise RuntimeError("provider is down")
        self.calls.append(list(texts))
        return [self._vector(text) for text in texts]


def test_cosine_and_signature_are_strict():
    assert cosine([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert cosine([0.0, 0.0], [1.0, 0.0]) == 0.0
    with pytest.raises(NeuralUnavailable):
        cosine([1.0], [1.0, 2.0])
    assert provider_signature(FakeEmbeddingProvider(model="a")) != provider_signature(
        FakeEmbeddingProvider(model="b")
    )


def test_cache_avoids_repeat_provider_calls(tmp_path):
    provider = FakeEmbeddingProvider()
    cache = EmbeddingCache(tmp_path / "cache", provider_signature(provider), dimension=4)
    ranker = NeuralRanker(provider, cache=cache)
    documents = {"a": "token splitting", "b": "attention mask"}

    first = ranker.rank("token splitting", documents)
    calls_after_first = sum(len(batch) for batch in provider.calls)
    assert first[0].document_id == "a"
    assert calls_after_first == 2  # the query is identical to document a

    second = ranker.rank("token splitting", documents)
    assert sum(len(batch) for batch in provider.calls) == calls_after_first
    assert [hit.document_id for hit in second] == [hit.document_id for hit in first]
    assert all(hit.cached for hit in second)
    assert cache.stats()["entries"] == 2  # distinct texts only
    assert cache.stats()["bytes"] > 0


def test_cache_is_scoped_per_provider_and_rejects_tampering(tmp_path):
    provider = FakeEmbeddingProvider(model="fake-v1")
    other = FakeEmbeddingProvider(model="fake-v2")
    root = tmp_path / "cache"
    first = EmbeddingCache(root, provider_signature(provider), dimension=4)
    second = EmbeddingCache(root, provider_signature(other), dimension=4)
    assert first.directory != second.directory
    assert first.put("token text", [1.0, 0.0, 0.0, 0.2])
    assert second.get("token text") is None

    path = first._path(__import__("hashlib").sha256(b"token text").hexdigest())
    path.write_text("{not json", encoding="utf-8")
    assert first.get("token text") is None


def test_cache_entry_with_wrong_dimension_is_a_miss(tmp_path):
    provider = FakeEmbeddingProvider(dim=4)
    cache = EmbeddingCache(tmp_path / "cache", provider_signature(provider), dimension=4)
    assert cache.put("token", [1.0, 1.0, 1.0, 1.0])
    assert cache.put("token", [1.0, 1.0]) is False
    assert cache.get("token") == [1.0, 1.0, 1.0, 1.0]
    other = EmbeddingCache(tmp_path / "cache", provider_signature(provider), dimension=3)
    assert other.get("token") is None


def test_cache_prune_is_bounded(tmp_path):
    provider = FakeEmbeddingProvider()
    cache = EmbeddingCache(
        tmp_path / "cache", provider_signature(provider), dimension=4, max_entries=3
    )
    for index in range(8):
        assert cache.put(f"token {index}", [1.0, 0.0, 0.0, 0.2])
    cache.prune()
    assert cache.entries() <= 3


def test_provider_failure_is_typed_not_a_fake_score(tmp_path):
    provider = FakeEmbeddingProvider(fail=True)
    ranker = NeuralRanker(provider, cache=None)
    with pytest.raises(NeuralUnavailable):
        ranker.rank("token", {"a": "token text"})


# --------------------------------------------------------------------- memory
def _add(services, project, title, statement, **overrides):
    payload = dict(
        project_id=project.id,
        kind=MemoryKind.FACT,
        title=title,
        statement=statement,
    )
    payload.update(overrides)
    return services.memory_service.add(**payload)


def test_recall_pack_gates_and_reports_exclusions(services, project):
    relevant = _add(
        services, project, "Whitespace tokenizer", "The tokenizer splits on whitespace."
    )
    _add(services, project, "Unrelated", "The build uses CMake targets.")
    unconfirmed = _add(
        services,
        project,
        "Whitespace guess",
        "The tokenizer might split on whitespace.",
        author_kind="MODEL",
    )
    retracted = _add(
        services, project, "Old tokenizer", "The tokenizer splits on commas."
    )
    services.memory_service.retract(retracted.id, reason="superseded")

    pack = build_recall_pack(
        services.memory_service, project.id, "how does the whitespace tokenizer split"
    )
    ids = [item.memory_id for item in pack.items]
    assert ids == [relevant.id]
    reasons = {item["memory_id"]: item["reason"] for item in pack.excluded}
    assert "unconfirmed" in reasons[unconfirmed.id]
    assert reasons[retracted.id] == "retracted"
    assert pack.used_tokens <= pack.budget_tokens
    assert pack.method["token_estimator"].startswith("ceil(characters/")
    assert "lexical" in pack.method["relevance"]
    assert pack.pack_sha256


def test_recall_pack_can_opt_into_unconfirmed(services, project):
    relevant = _add(services, project, "Tokenizer note", "Tokenizer splits on whitespace.")
    guess = _add(
        services,
        project,
        "Tokenizer guess",
        "The tokenizer splits on whitespace maybe.",
        author_kind="MODEL",
    )
    default = build_recall_pack(
        services.memory_service, project.id, "tokenizer whitespace"
    )
    assert [item.memory_id for item in default.items] == [relevant.id]
    opted_in = build_recall_pack(
        services.memory_service,
        project.id,
        "tokenizer whitespace",
        include_unconfirmed=True,
    )
    assert {item.memory_id for item in opted_in.items} >= {relevant.id, guess.id}
    assert opted_in.method["include_unconfirmed"] is True


def test_recall_pack_respects_budget_and_expiry(services, project):
    _add(services, project, "Tokenizer rules", "Tokenizer splits on whitespace.")
    expired = _add(
        services,
        project,
        "Tokenizer legacy",
        "Tokenizer splits on whitespace too.",
        details={"expires_at": (utcnow() - timedelta(days=1)).isoformat()},
    )
    tight = build_recall_pack(
        services.memory_service, project.id, "tokenizer whitespace", budget_tokens=1
    )
    assert tight.items == ()
    assert any("budget" in item["reason"] for item in tight.excluded)

    pack = build_recall_pack(services.memory_service, project.id, "tokenizer whitespace")
    assert expired.id not in [item.memory_id for item in pack.items]
    assert {"memory_id": expired.id, "reason": "expired"} in pack.excluded


def test_recall_pack_avoids_redundant_items(services, project):
    first = _add(
        services, project, "Tokenizer whitespace", "Tokenizer splits on whitespace."
    )
    second = _add(
        services, project, "Tokenizer whitespace", "Tokenizer splits on whitespace."
    )
    pack = build_recall_pack(
        services.memory_service,
        project.id,
        "tokenizer whitespace",
        diversity=1.0,
    )
    assert len(pack.items) == 1
    assert pack.items[0].memory_id in {first.id, second.id}
    assert any("redundant" in item["reason"] for item in pack.excluded)


def test_recall_pack_uses_neural_scores_and_degrades_honestly(services, project):
    lexical_only = _add(
        services, project, "Tokenizer", "Tokenizer splits on whitespace."
    )

    class FixedRanker:
        def similarities(self, query, documents):
            assert query == "how are chunks separated"
            return {key: 0.9 for key in documents}

        def describe(self):
            return {"provider": {"name": "fake"}}

    pack = build_recall_pack(
        services.memory_service,
        project.id,
        "how are chunks separated",
        neural=FixedRanker(),
    )
    assert [item.memory_id for item in pack.items] == [lexical_only.id]
    assert pack.method["relevance"] == "neural_cosine+lexical_jaccard"
    assert pack.method["neural"]["status"] == "used"

    class BrokenRanker:
        def similarities(self, query, documents):
            raise RuntimeError("embedding endpoint refused")

    degraded = build_recall_pack(
        services.memory_service,
        project.id,
        "how are chunks separated",
        neural=BrokenRanker(),
    )
    assert degraded.method["neural"] == {"status": "unavailable"}
    assert any("neural relevance unavailable" in note for note in degraded.notes)


def test_memory_context_cli_reports_a_pack(tmp_path, capsys):
    from mayaworkbench.cli.main import main

    base = ["--home", str(tmp_path / "home"), "--json"]
    assert main(base + ["init", "--project", "memory"]) == 0
    capsys.readouterr()
    assert (
        main(
            base
            + [
                "memory",
                "add",
                "--kind",
                "FACT",
                "--title",
                "Tokenizer",
                "--statement",
                "The tokenizer splits on whitespace.",
            ]
        )
        == 0
    )
    capsys.readouterr()
    code = main(
        base
        + [
            "memory",
            "context",
            "--goal",
            "how does the whitespace tokenizer split",
            "--budget-tokens",
            "200",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["items"]
    assert payload["used_tokens"] <= 200
    assert payload["items"][0]["status"] == "CONFIRMED"


def test_salience_ranks_confirmed_and_recent_above_unconfirmed():
    class Row:
        def __init__(self, status, updated_at, sources=()):
            self.status = status
            self.updated_at = updated_at
            self.created_at = updated_at
            self.sources = list(sources)
            self.details = {}

    now = utcnow()
    confirmed = Row(MemoryStatus.CONFIRMED, now, sources=["a", "b", "c"])
    guess = Row(MemoryStatus.UNCONFIRMED, now, sources=["a", "b", "c"])
    old = Row(MemoryStatus.CONFIRMED, now - timedelta(days=365))
    assert salience(confirmed, now=now) > salience(guess, now=now)
    assert salience(confirmed, now=now) > salience(old, now=now)
    assert 0.0 <= salience(guess, now=now) <= 1.0
    assert math.isclose(salience(confirmed, now=now, half_life_days=1), salience(confirmed, now=now, half_life_days=1))
