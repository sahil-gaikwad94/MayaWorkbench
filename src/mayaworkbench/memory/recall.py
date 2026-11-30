"""Budgeted, provenance-aware memory recall (working-memory assembly).

Agent memory research converges on one point: storing facts is the easy half;
what reaches the model is the binding constraint. A flat dump of every memory
either overflows the prompt or drowns the relevant item. This module assembles
a *recall pack*:

* **gated** — retracted and stale items never appear, unconfirmed items require
  an explicit opt-in, expired items are excluded, and every exclusion is listed
  with its reason;
* **ranked** — lexical relevance (always available) fused with optional neural
  cosine similarity;
* **salient** — confirmation, recency, provenance breadth and recorded reuse
  raise an item, so a confirmed decision outranks a stray note;
* **diverse** — maximal marginal relevance avoids spending the whole budget on
  three paraphrases of one statement;
* **budgeted** — selection stops at a declared token budget, with the estimator
  named rather than implied.

Nothing here mutates memory and nothing here promotes an unconfirmed item.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping

from mayaworkbench.clock import utcnow
from mayaworkbench.domain.enums import MemoryKind, MemoryStatus
from mayaworkbench.domain.models import ProjectMemory

_TOKEN_RE = re.compile(r"[A-Za-z_][\w-]{2,}")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "into",
        "when",
        "then",
        "have",
        "make",
        "should",
        "could",
        "would",
        "about",
        "using",
        "after",
        "before",
        "does",
        "their",
        "there",
        "which",
        "while",
    }
)

#: Character-per-token estimator. It is deliberately conservative (code and
#: identifiers tokenize worse than prose) and labelled in the payload.
CHARS_PER_TOKEN = 4

_KIND_WEIGHT: dict[str, float] = {
    MemoryKind.DECISION.value: 1.0,
    MemoryKind.CONVENTION.value: 0.9,
    MemoryKind.LIMITATION.value: 0.85,
    MemoryKind.FACT.value: 0.8,
    MemoryKind.NEGATIVE_RESULT.value: 0.8,
    MemoryKind.EXPERIMENT_RESULT.value: 0.75,
}


def _tokens(text: str) -> set[str]:
    return {
        token.lower()
        for token in _TOKEN_RE.findall(text)
        if token.lower() not in _STOPWORDS
    }


def estimate_tokens(text: str) -> int:
    """Conservative token estimate for budget accounting (never exact)."""
    return max(1, math.ceil(len(text) / CHARS_PER_TOKEN)) if text else 0


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _age_days(moment: datetime | None, now: datetime) -> float:
    if moment is None:
        return 0.0
    delta = now - moment
    return max(0.0, delta.total_seconds() / 86_400.0)


def _expired(memory: ProjectMemory, now: datetime) -> bool:
    raw = (memory.details or {}).get("expires_at")
    if not raw:
        return False
    try:
        return datetime.fromisoformat(str(raw)) <= now
    except ValueError:
        return False


def salience(
    memory: ProjectMemory,
    *,
    now: datetime | None = None,
    half_life_days: float = 90.0,
) -> float:
    """Deterministic salience in ``[0, 1]``.

    Weights: confirmation 0.50, recency 0.30 (exponential half-life), provenance
    breadth 0.10, recorded reuse 0.10. Unconfirmed memory can never reach 1.0
    even when it is fresh, which keeps a model note below a confirmed decision.
    """
    if half_life_days <= 0:
        raise ValueError("half_life_days must be positive")
    moment = now or utcnow()
    status_weight = 1.0 if memory.status is MemoryStatus.CONFIRMED else 0.35
    age = _age_days(memory.updated_at or memory.created_at, moment)
    recency = 0.5 ** (age / half_life_days)
    breadth = min(1.0, len(memory.sources or []) / 3.0)
    reuse = min(1.0, max(0.0, float((memory.details or {}).get("recall_count", 0) or 0)) / 5.0)
    value = (
        0.5 * status_weight
        + 0.3 * recency
        + 0.1 * breadth
        + 0.1 * reuse
    )
    return round(max(0.0, min(1.0, value)), 6)


@dataclass(frozen=True)
class RecallItem:
    memory_id: str
    title: str
    statement: str
    kind: str
    status: str
    relevance: float
    salience: float
    score: float
    estimated_tokens: int
    sources: list[dict[str, Any]] = field(default_factory=list)
    commit_sha: str | None = None
    why: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "title": self.title,
            "statement": self.statement,
            "kind": self.kind,
            "status": self.status,
            "relevance": self.relevance,
            "salience": self.salience,
            "score": self.score,
            "estimated_tokens": self.estimated_tokens,
            "sources": list(self.sources),
            "commit_sha": self.commit_sha,
            "why": list(self.why),
        }


@dataclass(frozen=True)
class RecallPack:
    project_id: str
    goal: str
    budget_tokens: int
    used_tokens: int
    items: tuple[RecallItem, ...]
    excluded: tuple[dict[str, str], ...]
    notes: tuple[str, ...]
    method: dict[str, Any]
    pack_sha256: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "memory-recall/1.0",
            "project_id": self.project_id,
            "goal": self.goal,
            "budget_tokens": self.budget_tokens,
            "used_tokens": self.used_tokens,
            "items": [item.as_dict() for item in self.items],
            "excluded": [dict(item) for item in self.excluded],
            "notes": list(self.notes),
            "method": self.method,
            "pack_sha256": self.pack_sha256,
        }

    def render(self) -> str:
        """Render the pack for a prompt; no authority is implied by the text."""
        lines = [
            "Project memory (user-governed; confirmed items only unless stated):",
        ]
        for item in self.items:
            sources = ", ".join(
                f"{source.get('kind')}:{source.get('ref')}" for source in item.sources
            )
            lines.append(
                f"- [{item.kind}/{item.status}] {item.title}: {item.statement}"
                + (f" (sources: {sources})" if sources else "")
            )
        return "\n".join(lines)


def _pack_digest(items: tuple[RecallItem, ...]) -> str:
    payload = [
        {"id": item.memory_id, "statement": item.statement, "score": item.score}
        for item in items
    ]
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def build_recall_pack(
    service: Any,
    project_id: str,
    goal: str,
    *,
    budget_tokens: int = 1200,
    limit: int = 500,
    include_unconfirmed: bool = False,
    neural: Any = None,
    now: datetime | None = None,
    half_life_days: float = 90.0,
    neural_weight: float = 0.6,
    diversity: float = 0.65,
) -> RecallPack:
    """Select the memories worth spending prompt budget on.

    ``neural`` is an optional object exposing
    ``similarities(query, {id: text}) -> {id: score}`` (see
    :class:`~mayaworkbench.retrieval.neural.NeuralRanker`). If it raises, the
    pack is built lexically and the failure is recorded in ``method`` and
    ``notes`` — recall degrades, it does not fail.
    """
    if budget_tokens < 1:
        raise ValueError("budget_tokens must be at least 1")
    if not 0.0 <= neural_weight <= 1.0:
        raise ValueError("neural_weight must be in [0, 1]")
    if not 0.0 <= diversity <= 1.0:
        raise ValueError("diversity must be in [0, 1]")
    moment = now or utcnow()
    memories = service.list(project_id, limit=max(1, limit))
    goal_tokens = _tokens(goal)

    excluded: list[dict[str, str]] = []
    candidates: list[ProjectMemory] = []
    for memory in memories:
        if memory.status is MemoryStatus.RETRACTED:
            excluded.append({"memory_id": memory.id, "reason": "retracted"})
            continue
        if memory.status is MemoryStatus.STALE:
            excluded.append(
                {"memory_id": memory.id, "reason": "stale: pinned revision moved"}
            )
            continue
        if memory.status is MemoryStatus.UNCONFIRMED and not include_unconfirmed:
            excluded.append(
                {
                    "memory_id": memory.id,
                    "reason": "unconfirmed; opt in with include_unconfirmed",
                }
            )
            continue
        if _expired(memory, moment):
            excluded.append({"memory_id": memory.id, "reason": "expired"})
            continue
        candidates.append(memory)

    notes: list[str] = []
    method: dict[str, Any] = {
        "relevance": "lexical_jaccard",
        "token_estimator": f"ceil(characters/{CHARS_PER_TOKEN})",
        "salience_weights": {
            "confirmation": 0.5,
            "recency_half_life_days": half_life_days,
            "provenance": 0.1,
            "recorded_reuse": 0.1,
        },
        "diversity": diversity,
        "include_unconfirmed": include_unconfirmed,
        "neural": None,
    }

    neural_scores: dict[str, float] = {}
    if neural is not None and candidates:
        documents = {
            item.id: f"{item.title}\n{item.statement}" for item in candidates
        }
        try:
            neural_scores = dict(neural.similarities(goal, documents))
        except Exception as exc:  # noqa: BLE001 - recall degrades to lexical
            notes.append(
                f"neural relevance unavailable, lexical ranking used: "
                f"{type(exc).__name__}: {exc}"[:300]
            )
            method["neural"] = {"status": "unavailable"}
        else:
            method["neural"] = {
                "status": "used",
                "provider": (
                    neural.describe().get("provider")
                    if callable(getattr(neural, "describe", None))
                    else None
                ),
                "weight": neural_weight,
            }
            method["relevance"] = "neural_cosine+lexical_jaccard"

    scored: list[tuple[float, float, float, ProjectMemory]] = []
    for memory in candidates:
        text = f"{memory.title}\n{memory.statement}"
        lexical = _jaccard(goal_tokens, _tokens(text))
        if neural_scores:
            neural_score = max(0.0, min(1.0, float(neural_scores.get(memory.id, 0.0))))
            relevance = (1 - neural_weight) * lexical + neural_weight * neural_score
        else:
            relevance = lexical
        salience_value = salience(
            memory, now=moment, half_life_days=half_life_days
        )
        kind_weight = _KIND_WEIGHT.get(memory.kind.value, 0.7)
        score = round(
            (0.7 * relevance + 0.3 * salience_value) * kind_weight, 6
        )
        if relevance <= 0.0:
            excluded.append(
                {
                    "memory_id": memory.id,
                    "reason": "no lexical or neural overlap with the goal",
                }
            )
            continue
        scored.append((score, relevance, salience_value, memory))

    scored.sort(key=lambda row: (-row[0], -row[1], row[3].id))

    selected: list[RecallItem] = []
    selected_tokens: set[str] = set()
    used = 0
    for score, relevance, salience_value, memory in scored:
        text = f"{memory.title}\n{memory.statement}"
        tokens = estimate_tokens(text)
        why: list[str] = []
        if neural_scores:
            why.append("neural+lexical relevance")
        else:
            why.append("lexical relevance")
        why.append(f"{memory.status.value.lower()} memory")
        memory_tokens = _tokens(text)
        redundancy = _jaccard(memory_tokens, selected_tokens)
        if redundancy >= diversity and selected:
            adjusted = score * (1 - diversity)
            if adjusted < 0.02:
                excluded.append(
                    {
                        "memory_id": memory.id,
                        "reason": (
                            f"redundant with an already-selected item "
                            f"(jaccard {redundancy:.2f})"
                        ),
                    }
                )
                continue
            score = round(adjusted, 6)
            why.append(f"down-weighted for redundancy ({redundancy:.2f})")
        if used + tokens > budget_tokens:
            excluded.append(
                {
                    "memory_id": memory.id,
                    "reason": (
                        f"budget exhausted ({tokens} tokens needed, "
                        f"{max(0, budget_tokens - used)} remaining)"
                    ),
                }
            )
            continue
        used += tokens
        selected_tokens |= memory_tokens
        selected.append(
            RecallItem(
                memory_id=memory.id,
                title=memory.title,
                statement=memory.statement,
                kind=memory.kind.value,
                status=memory.status.value,
                relevance=round(relevance, 6),
                salience=salience_value,
                score=score,
                estimated_tokens=tokens,
                sources=[
                    {"kind": source.kind, "ref": source.ref}
                    for source in (memory.sources or [])
                ],
                commit_sha=memory.commit_sha,
                why=why,
            )
        )
        if used >= budget_tokens:
            break

    if not memories:
        notes.append("the project has no memory records")
    if not selected:
        notes.append("no memory item matched the goal within the budget")
    if excluded and len(excluded) > 200:
        excluded = excluded[:200]
        notes.append("the exclusion list was truncated to 200 entries")

    items = tuple(selected)
    return RecallPack(
        project_id=project_id,
        goal=goal,
        budget_tokens=budget_tokens,
        used_tokens=used,
        items=items,
        excluded=tuple(excluded),
        notes=tuple(notes),
        method=method,
        pack_sha256=_pack_digest(items),
    )


__all__ = [
    "CHARS_PER_TOKEN",
    "RecallItem",
    "RecallPack",
    "build_recall_pack",
    "estimate_tokens",
    "salience",
]
