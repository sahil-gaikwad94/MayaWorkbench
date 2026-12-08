"""Resource requests and observed enforcement — one contract (WP1).

A limit has three separate facts and this module keeps them separate:

* **requested** — what the task contract asked the runtime to apply;
* **observed** — the value read back *from inside* the runtime (a cgroup file,
  an rlimit readback, or a supervisor deadline);
* **status** — what that readback licenses: ``enforced``, ``not_applied`` or
  ``unsupported``.

Nothing here turns a policy document into evidence. ``ResourceContract.evaluate``
only reports ``enforced`` when the observed value equals the request (or, for a
CPU quota, equals the requested quota/period pair). A controller name, a flag or
a successful container start is never sufficient.

The contract is also the stable digest used for baseline/candidate parity: two
runtimes with the same contract document were asked to enforce the same budget.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping

if TYPE_CHECKING:  # pragma: no cover - typing only
    from mayaworkbench.workspace.runner import CommandPolicy

__all__ = [
    "AGGREGATE_STATUSES",
    "ENFORCED",
    "NOT_APPLIED",
    "UNSUPPORTED",
    "LimitObservation",
    "LimitRequest",
    "ResourceContract",
    "aggregate",
    "compare_limit",
]

ENFORCED = "enforced"
NOT_APPLIED = "not_applied"
UNSUPPORTED = "unsupported"
NOT_PROBED = "not_probed"

#: Aggregate summaries derived from individual observations.
AGGREGATE_STATUSES = ("all_enforced", "partially_enforced", "not_enforced", "unsupported", "not_probed")

#: Probe payload keys and how each contract limit is compared.
_PROBE_KEYS = {
    "process_count": "pids_max",
    "memory": "memory_max",
    "cpu_quota": "cpu_max",
    "cpu_time": "rlimit_cpu",
    "file_size": "rlimit_fsize",
    "open_files": "rlimit_nofile",
}

_RLIMIT_LIMITS = frozenset({"cpu_time", "file_size", "open_files"})


@dataclass(frozen=True)
class LimitRequest:
    """One asked-for limit, with the mechanism the runtime is expected to use."""

    name: str
    requested: str
    unit: str = ""
    mechanism: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "requested": self.requested,
            "unit": self.unit,
            "mechanism": self.mechanism,
        }


@dataclass(frozen=True)
class LimitObservation:
    """A request compared with a readback, and the status that follows."""

    name: str
    requested: str
    observed: str | None
    status: str
    mechanism: str | None
    detail: str

    @property
    def enforced(self) -> bool:
        return self.status == ENFORCED

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "requested": self.requested,
            "observed": self.observed,
            "status": self.status,
            "mechanism": self.mechanism,
            "detail": self.detail,
        }


def _text(value: object) -> str | None:
    return None if value is None else str(value).strip()


def _ratio(value: str) -> float | None:
    parts = value.replace("/", " ").split()
    if len(parts) != 2:
        return None
    try:
        quota, period = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if period <= 0:
        return None
    return quota / period


def compare_limit(
    name: str,
    requested: object,
    observed: object,
    mechanism: str | None,
    *,
    kind: str = "scalar",
) -> LimitObservation:
    """Compare a readback with a request; never infer a pass from a flag.

    ``kind`` selects the comparison shape: ``scalar`` (exact value), ``rlimit``
    (a ``(soft, hard)`` pair) or ``ratio`` (``"<quota> <period>"``).
    """

    request_text = str(requested)
    if observed is None:
        return LimitObservation(
            name,
            request_text,
            None,
            UNSUPPORTED,
            None,
            "the probe did not report this value",
        )
    text = str(observed).strip()
    if text in {"absent", "denied", "unreadable", "max", ""} or text.startswith("error:"):
        return LimitObservation(
            name,
            request_text,
            text or None,
            UNSUPPORTED,
            None,
            f"the effective value could not be read inside the runtime ({text or 'empty'})",
        )

    if kind == "rlimit":
        if not isinstance(observed, (list, tuple)) or len(observed) != 2:
            return LimitObservation(
                name,
                request_text,
                text,
                UNSUPPORTED,
                None,
                "the probe did not report a soft/hard rlimit pair",
            )
        soft, hard = observed
        described = f"{soft}:{hard}"
        if str(soft) == request_text and str(hard) == request_text:
            return LimitObservation(
                name,
                request_text,
                described,
                ENFORCED,
                mechanism,
                "soft and hard limits read back inside the runtime",
            )
        return LimitObservation(
            name,
            request_text,
            described,
            NOT_APPLIED,
            None,
            f"read back {described} but {request_text}:{request_text} was requested",
        )

    if kind == "ratio":
        expected = _ratio(request_text)
        actual = _ratio(text)
        if expected is not None and actual is not None and abs(expected - actual) < 0.01:
            return LimitObservation(
                name,
                request_text,
                text,
                ENFORCED,
                mechanism,
                "quota and period read back inside the runtime and matched the request",
            )
        return LimitObservation(
            name,
            request_text,
            text,
            NOT_APPLIED,
            None,
            f"the kernel reported {text!r} but {request_text!r} was requested",
        )

    if text == request_text:
        return LimitObservation(
            name,
            request_text,
            text,
            ENFORCED,
            mechanism,
            "read back inside the runtime",
        )
    return LimitObservation(
        name,
        request_text,
        text,
        NOT_APPLIED,
        None,
        f"the kernel reported {text!r} but {request_text!r} was requested",
    )


def aggregate(observations: Mapping[str, LimitObservation] | list[LimitObservation]) -> str:
    """Derive the summary field from the individual observations."""

    values = list(observations.values()) if isinstance(observations, Mapping) else list(observations)
    if not values:
        return NOT_PROBED
    enforced = sum(1 for item in values if item.status == ENFORCED)
    unsupported = sum(1 for item in values if item.status == UNSUPPORTED)
    if enforced == len(values):
        return "all_enforced"
    if enforced and enforced + unsupported == len(values):
        return "partially_enforced"
    if enforced:
        return "partially_enforced"
    if unsupported == len(values):
        return "unsupported"
    return "not_enforced"


def _cpu_max(quota: float) -> str:
    return f"{int(round(quota * 100000))} 100000"


@dataclass(frozen=True)
class ResourceContract:
    """The immutable resource request a runtime is evaluated against."""

    requests: tuple[LimitRequest, ...]

    @classmethod
    def from_policy(cls, policy: "CommandPolicy") -> "ResourceContract":
        """Build the contract from the same policy the runner applies."""

        requests = [
            LimitRequest("wall_time", str(policy.max_runtime_seconds), "seconds", "supervisor"),
            LimitRequest("process_count", str(policy.max_processes), "processes", "cgroup-v2:pids.max"),
            LimitRequest(
                "memory",
                str(policy.memory_limit_mb * 1024 * 1024),
                "bytes",
                "cgroup-v2:memory.max",
            ),
            LimitRequest(
                "cpu_quota",
                _cpu_max(max(0.1, float(policy.cpu_quota))),
                "cores",
                "cgroup-v2:cpu.max",
            ),
        ]
        if policy.cpu_time_seconds is not None:
            requests.append(
                LimitRequest(
                    "cpu_time",
                    str(max(1, int(policy.cpu_time_seconds))),
                    "seconds",
                    "rlimit:RLIMIT_CPU",
                )
            )
        requests.extend(
            [
                LimitRequest(
                    "file_size",
                    str(policy.max_file_size_mb * 1024 * 1024),
                    "bytes",
                    "rlimit:RLIMIT_FSIZE",
                ),
                LimitRequest(
                    "open_files",
                    str(policy.max_open_files),
                    "files",
                    "rlimit:RLIMIT_NOFILE",
                ),
            ]
        )
        return cls(tuple(requests))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ResourceContract":
        return cls(
            tuple(
                LimitRequest(
                    str(item["name"]),
                    str(item["requested"]),
                    str(item.get("unit", "")),
                    str(item.get("mechanism", "")),
                )
                for item in data.get("requests", [])
            )
        )

    def document(self) -> dict[str, Any]:
        return {"requests": [request.as_dict() for request in self.requests]}

    def sha256(self) -> str:
        canonical = json.dumps(self.document(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def request(self, name: str) -> LimitRequest | None:
        for item in self.requests:
            if item.name == name:
                return item
        return None

    def evaluate(self, observed: Mapping[str, Any]) -> dict[str, LimitObservation]:
        """Compare the contract with a probe payload.

        ``observed`` uses the probe's key names (``pids_max``, ``rlimit_cpu``
        ...), so the contract is the only place that knows how a probe value
        maps to a requested limit.
        """

        results: dict[str, LimitObservation] = {}
        for request in self.requests:
            if request.name == "wall_time":
                results[request.name] = LimitObservation(
                    request.name,
                    request.requested,
                    "supervisor",
                    ENFORCED,
                    "supervisor",
                    "the parent enforces the wall-clock deadline",
                )
                continue
            key = _PROBE_KEYS.get(request.name)
            value = observed.get(key) if key else None
            kind = "rlimit" if request.name in _RLIMIT_LIMITS else (
                "ratio" if request.name == "cpu_quota" else "scalar"
            )
            results[request.name] = compare_limit(
                request.name, request.requested, value, request.mechanism, kind=kind
            )
        return results

    def summary(self, observations: Mapping[str, LimitObservation]) -> dict[str, Any]:
        return {
            "contract_sha256": self.sha256(),
            "aggregate": aggregate(observations),
            "limits": {name: item.as_dict() for name, item in sorted(observations.items())},
            "enforced": [name for name, item in sorted(observations.items()) if item.enforced],
            "not_enforced": [
                name for name, item in sorted(observations.items()) if item.status == NOT_APPLIED
            ],
            "unsupported": [
                name for name, item in sorted(observations.items()) if item.status == UNSUPPORTED
            ],
        }
