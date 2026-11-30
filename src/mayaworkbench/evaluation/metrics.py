"""North-star metrics for verified task completion (§14).

Activity is not progress. A run counts only when its terminal decision is
accepted (possibly with limitations), its required evidence is complete, and the
recorded verification report agrees. Every other outcome is included in the
denominator, never silently dropped.

A single blended percentage is not a reportable evaluation result, so every rate
carries a Wilson score interval, every group of runs is reported separately, and
an absent value is ``None`` with a stated reason instead of ``0.0``. The score
deliberately separates three questions that a leaderboard usually conflates:

* did the system's *own* evidence support the claim (``verified``),
* did a *human* accept the work (``human_agreement_rate``), and
* how much supervision and money did that take
  (``verified_per_human_hour``, ``cost_per_verified_task_usd``).
"""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

ACCEPTED_DECISIONS = frozenset({"ACCEPTED", "COMPLETED_WITH_LIMITATIONS"})
HUMAN_DECISIONS = frozenset({"ACCEPTED", "REJECTED", "NOT_REVIEWED"})


def wilson_interval(successes: int, total: int, *, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a binomial rate.

    A single blended percentage is not a reportable evaluation result. Every
    rate in the scorecard carries this interval (rounded to four decimals); a
    zero denominator yields ``(0.0, 0.0)`` with no fabricated confidence.
    """
    if total <= 0:
        return 0.0, 0.0
    p = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    centre = (p + z2 / (2 * total)) / denom
    half = (z / denom) * ((p * (1 - p) / total + z2 / (4 * total * total)) ** 0.5)
    return round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)


@dataclass(frozen=True)
class TaskOutcome:
    task_id: str
    decision: str
    human_minutes: float
    cost_usd: float | None
    tool_calls: int
    model_tokens: int
    evidence_complete: bool
    verification_report_present: bool
    family: str = "unlabelled"
    repo: str = "unlabelled"
    human_decision: str = "NOT_REVIEWED"

    @property
    def verified(self) -> bool:
        return (
            self.decision in ACCEPTED_DECISIONS
            and self.verification_report_present
            and self.evidence_complete
        )

    @property
    def human_reviewed(self) -> bool:
        return self.human_decision in {"ACCEPTED", "REJECTED"}

    @property
    def human_agreed(self) -> bool | None:
        if not self.human_reviewed:
            return None
        return (self.human_decision == "ACCEPTED") == (self.decision in ACCEPTED_DECISIONS)


def outcome_from_bundle(
    directory: str | Path,
    *,
    human_minutes: float = 0.0,
    family: str = "unlabelled",
    repo: str = "unlabelled",
    human_decision: str = "NOT_REVIEWED",
) -> TaskOutcome:
    root = Path(directory)
    report_path = root / "report.json"
    if not report_path.is_file():
        raise ValueError(f"no verification report in {root}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    details = report.get("run_details") or {}
    criteria = report.get("criteria") or []
    evidence = report.get("evidence_links") or []
    return TaskOutcome(
        task_id=str(report.get("task_id") or report.get("run_id") or root.name),
        decision=str(report.get("decision") or "UNKNOWN"),
        human_minutes=max(0.0, float(human_minutes)),
        cost_usd=float(details["cost_usd"]) if isinstance(details.get("cost_usd"), (int, float)) else None,
        tool_calls=int(details.get("tool_calls") or 0),
        model_tokens=int(details.get("tokens") or 0),
        evidence_complete=bool(criteria) and all(
            item.get("status") in {"PASSED", "VERIFIED", "COMPLETED_WITH_LIMITATIONS"}
            for item in criteria
        ) if criteria else bool(evidence),
        verification_report_present=True,
        family=family or "unlabelled",
        repo=repo or "unlabelled",
        human_decision=(human_decision or "NOT_REVIEWED").strip().upper().replace(" ", "_"),
    )


def _rate_block(outcomes: Sequence[TaskOutcome]) -> dict[str, Any]:
    verified = [item for item in outcomes if item.verified]
    return {
        "tasks": len(outcomes),
        "verified": len(verified),
        "rate": round(len(verified) / len(outcomes), 3) if outcomes else None,
        "rate_ci": list(wilson_interval(len(verified), len(outcomes))),
    }


def _percentile(values: Iterable[float], quantile: float) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    index = max(0, min(len(ordered) - 1, math.ceil(quantile * len(ordered)) - 1))
    return round(ordered[index], 2)


def _grouped(
    outcomes: Sequence[TaskOutcome], key: str
) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[TaskOutcome]] = {}
    for item in outcomes:
        groups.setdefault(str(getattr(item, key)), []).append(item)
    payload: dict[str, dict[str, Any]] = {}
    for name in sorted(groups):
        block = _rate_block(groups[name])
        costs = [item.cost_usd for item in groups[name] if item.cost_usd is not None]
        block["median_cost_usd"] = (
            round(statistics.median(costs), 4) if costs else None
        )
        payload[name] = block
    return payload


def score(outcomes: list[TaskOutcome]) -> dict[str, Any]:
    """Score a corpus honestly: no fabricated zeroes, no dropped failures."""

    if not outcomes:
        return {
            "tasks": 0,
            "verified": 0,
            "rate": None,
            "rate_ci": [0.0, 0.0],
            "verified_per_human_hour": None,
            "supervision_minutes_total": 0.0,
            "supervision_minutes_verified": 0.0,
            "median_cost_usd": None,
            "total_cost_usd": 0.0,
            "cost_per_verified_task_usd": None,
            "median_tool_calls": None,
            "p90_tool_calls": None,
            "median_model_tokens": None,
            "human_reviewed": 0,
            "human_agreement_rate": None,
            "human_agreement_rate_ci": [0.0, 0.0],
            "human_disagreement_rate": None,
            "by_family": {},
            "by_repo": {},
            "by_decision": {},
            "insufficient_data": ["no tasks in the corpus"],
        }

    verified = [item for item in outcomes if item.verified]
    reviewed = [item for item in outcomes if item.human_reviewed]
    agreed = [item for item in reviewed if item.human_agreed]
    supervision_all = sum(item.human_minutes for item in outcomes)
    supervision_verified = sum(item.human_minutes for item in verified)
    all_costs = [item.cost_usd for item in outcomes if item.cost_usd is not None]
    verified_costs = [item.cost_usd for item in verified if item.cost_usd is not None]
    insufficient: list[str] = []
    if not verified:
        insufficient.append("no verified tasks, so per-task cost and rate are unmeasured")
    if supervision_all <= 0:
        insufficient.append(
            "no supervision minutes were recorded, so verified-per-human-hour is unmeasured"
        )
    if not reviewed:
        insufficient.append(
            "no task carries a human judgement, so human agreement is unmeasured"
        )
    if not all_costs:
        insufficient.append("no run recorded a cost, so spend is unmeasured")

    return {
        "tasks": len(outcomes),
        "verified": len(verified),
        "rate": round(len(verified) / len(outcomes), 3),
        "rate_ci": list(wilson_interval(len(verified), len(outcomes))),
        "verified_per_human_hour": round(len(verified) / (supervision_all / 60), 3)
        if supervision_all > 0 else None,
        "supervision_minutes_total": round(supervision_all, 2),
        "supervision_minutes_verified": round(supervision_verified, 2),
        "median_cost_usd": round(statistics.median(all_costs), 4) if all_costs else None,
        "total_cost_usd": round(sum(all_costs), 4) if all_costs else 0.0,
        "cost_per_verified_task_usd": round(sum(verified_costs) / len(verified), 4)
        if verified and verified_costs else None,
        "median_tool_calls": round(
            statistics.median([float(item.tool_calls) for item in outcomes]), 2
        ) if outcomes else None,
        "p90_tool_calls": _percentile([float(item.tool_calls) for item in outcomes], 0.9),
        "median_model_tokens": round(
            statistics.median([float(item.model_tokens) for item in outcomes]), 2
        ) if outcomes else None,
        "human_reviewed": len(reviewed),
        "human_agreement_rate": round(len(agreed) / len(reviewed), 3) if reviewed else None,
        "human_agreement_rate_ci": list(wilson_interval(len(agreed), len(reviewed))),
        "human_disagreement_rate": round(1 - len(agreed) / len(reviewed), 3)
        if reviewed else None,
        "by_family": _grouped(outcomes, "family"),
        "by_repo": _grouped(outcomes, "repo"),
        "by_decision": {
            decision: sum(1 for item in outcomes if item.decision == decision)
            for decision in sorted({item.decision for item in outcomes})
        },
        "insufficient_data": insufficient,
    }


def unsupported_outcomes(outcomes: Sequence[TaskOutcome]) -> list[dict[str, Any]]:
    """The runs that did *not* verify, each with the reason it failed to count."""

    reasons: list[dict[str, Any]] = []
    for item in outcomes:
        if item.verified:
            continue
        if not item.verification_report_present:
            why = "no verification report"
        elif item.decision not in ACCEPTED_DECISIONS:
            why = f"decision {item.decision}"
        else:
            why = "incomplete evidence"
        payload = asdict(item)
        payload["reason"] = why
        reasons.append(payload)
    return reasons


__all__ = [
    "ACCEPTED_DECISIONS",
    "HUMAN_DECISIONS",
    "TaskOutcome",
    "outcome_from_bundle",
    "score",
    "unsupported_outcomes",
    "wilson_interval",
]
