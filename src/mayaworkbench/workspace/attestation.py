"""Signed runtime-capability evidence (WP1).

A live probe record is only useful if a later reader can tell whether it still
describes the runtime. Two failure modes are handled explicitly:

* **staleness** — the image digest, OCI tool, mount policy, resource contract or
  sanitizer policy changed after the probe ran, so the record no longer
  describes the runtime that would execute a task (:func:`runtime_fingerprint`);
* **tampering** — the record was edited after signing. The evidence payload is
  digested and the metadata is HMAC-SHA256 signed with the user's key
  (``MAYA_SIGNING_KEY``).

An attestation proves *which key signed this record*, never that the scientific
or engineering result is true. ``UNATTESTED`` is a first-class level: a probe
record that has not been signed is still readable, it simply carries no
integrity claim.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

__all__ = [
    "ATTESTATION_LEVELS",
    "DEFAULT_TTL_SECONDS",
    "RUNTIME_EVIDENCE_VERSION",
    "RuntimeEvidenceError",
    "SignedRuntimeEvidence",
    "load_signing_key",
    "runtime_fingerprint",
    "sign_runtime_evidence",
    "verify_runtime_evidence",
]

RUNTIME_EVIDENCE_VERSION = "maya-runtime-evidence-v1"
ATTESTATION_LEVELS = ("UNATTESTED", "SIGNED_BY_USER")
DEFAULT_TTL_SECONDS = 3600
_MIN_KEY_BYTES = 16

#: Fields that identify the runtime a probe observed. A change in any of them
#: invalidates the record even if the signature is still valid.
_FINGERPRINT_FIELDS = (
    "tool",
    "image",
    "mount_policy_sha256",
    "uid",
    "sanitize_policy_sha256",
    "limit_contract_sha256",
)


class RuntimeEvidenceError(ValueError):
    """The evidence record is missing required fields or malformed."""


def _canonical(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )


def runtime_fingerprint(
    evidence: Mapping[str, Any], *, extra: Mapping[str, Any] | None = None
) -> str:
    """Digest the runtime-defining fields of a probe record.

    When the probe did not report a field it is recorded as ``None`` (and thus
    changes if the field later appears), so a partial record cannot
    accidentally match a complete one.
    """

    document: dict[str, Any] = {name: evidence.get(name) for name in _FINGERPRINT_FIELDS}
    if extra:
        document.update({str(name): value for name, value in extra.items()})
    limits = evidence.get("limits") or {}
    if isinstance(limits, Mapping):
        document["limits"] = {
            str(name): (
                str(item.get("status"))
                if isinstance(item, Mapping)
                else str(getattr(item, "status", item))
            )
            for name, item in sorted(limits.items())
        }
    return hashlib.sha256(_canonical(document)).hexdigest()


def load_signing_key(env: Mapping[str, str] | None = None) -> str | None:
    """Return the user signing key, or ``None`` when none is configured.

    A short key is refused rather than silently used: an HMAC key with a handful
    of bytes is not a meaningful integrity claim.
    """

    source = os.environ if env is None else env
    value = source.get("MAYA_SIGNING_KEY", "")
    if not value:
        return None
    if len(value.encode("utf-8")) < _MIN_KEY_BYTES:
        raise RuntimeEvidenceError(
            "MAYA_SIGNING_KEY is too short to sign runtime evidence "
            f"(need at least {_MIN_KEY_BYTES} bytes)"
        )
    return value


def _now(value: datetime | None) -> datetime:
    return value.astimezone(timezone.utc) if value is not None else datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class SignedRuntimeEvidence:
    """A probe record plus its integrity metadata."""

    version: str
    level: str
    fingerprint: str
    evidence_sha256: str
    captured_at: str
    expires_at: str
    key_id: str
    hmac: str
    evidence: Mapping[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "level": self.level,
            "fingerprint": self.fingerprint,
            "evidence_sha256": self.evidence_sha256,
            "captured_at": self.captured_at,
            "expires_at": self.expires_at,
            "key_id": self.key_id,
            "hmac": self.hmac,
            "evidence": dict(self.evidence),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SignedRuntimeEvidence":
        try:
            evidence = dict(data["evidence"])
            record = cls(
                version=str(data.get("version") or ""),
                level=str(data.get("level") or ""),
                fingerprint=str(data.get("fingerprint") or ""),
                evidence_sha256=str(data.get("evidence_sha256") or ""),
                captured_at=str(data.get("captured_at") or ""),
                expires_at=str(data.get("expires_at") or ""),
                key_id=str(data.get("key_id") or ""),
                hmac=str(data.get("hmac") or ""),
                evidence=evidence,
            )
        except (KeyError, TypeError) as exc:
            raise RuntimeEvidenceError(f"the runtime evidence record is incomplete: {exc}") from exc
        if record.level not in ATTESTATION_LEVELS:
            raise RuntimeEvidenceError(f"unknown attestation level {record.level!r}")
        if record.version != RUNTIME_EVIDENCE_VERSION:
            raise RuntimeEvidenceError(
                f"unsupported runtime evidence version {record.version!r}"
            )
        return record

    def expired(self, *, now: datetime | None = None) -> bool:
        try:
            return _now(now) > _parse(self.expires_at)
        except ValueError:
            return True


def sign_runtime_evidence(
    evidence: Mapping[str, Any],
    key: str | None,
    *,
    captured_at: datetime | None = None,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    key_id: str = "user",
) -> SignedRuntimeEvidence:
    """Sign a probe record, or mark it ``UNATTESTED`` when no key is available."""

    if ttl_seconds < 1:
        raise RuntimeEvidenceError("the evidence lifetime must be positive")
    payload = dict(evidence)
    captured = _now(captured_at)
    expires = captured + timedelta(seconds=int(ttl_seconds))
    fingerprint = runtime_fingerprint(payload)
    evidence_sha256 = hashlib.sha256(_canonical(payload)).hexdigest()
    metadata = {
        "version": RUNTIME_EVIDENCE_VERSION,
        "fingerprint": fingerprint,
        "evidence_sha256": evidence_sha256,
        "captured_at": _iso(captured),
        "expires_at": _iso(expires),
        "key_id": key_id,
    }
    if not key:
        return SignedRuntimeEvidence(
            level="UNATTESTED",
            hmac="",
            evidence=payload,
            **metadata,
        )
    signature = hmac.new(
        key.encode("utf-8"), _canonical(metadata), hashlib.sha256
    ).hexdigest()
    return SignedRuntimeEvidence(level="SIGNED_BY_USER", hmac=signature, evidence=payload, **metadata)


def verify_runtime_evidence(
    record: SignedRuntimeEvidence | Mapping[str, Any],
    key: str | None,
    *,
    now: datetime | None = None,
    expected_fingerprint: str | None = None,
) -> tuple[bool, list[str]]:
    """Verify signature, integrity and freshness.

    Returns ``(ok, reasons)``. ``ok`` is true only for a signed, unexpired,
    unmodified record whose fingerprint still matches the current runtime.
    An ``UNATTESTED`` record is readable but never ``ok``.
    """

    item = record if isinstance(record, SignedRuntimeEvidence) else SignedRuntimeEvidence.from_dict(record)
    reasons: list[str] = []
    if item.level != "SIGNED_BY_USER":
        reasons.append(f"the record is {item.level}, so it carries no integrity claim")
    if not key:
        reasons.append("no signing key is configured, so the signature cannot be checked")
    else:
        metadata = {
            "version": item.version,
            "fingerprint": item.fingerprint,
            "evidence_sha256": item.evidence_sha256,
            "captured_at": item.captured_at,
            "expires_at": item.expires_at,
            "key_id": item.key_id,
        }
        expected = hmac.new(
            key.encode("utf-8"), _canonical(metadata), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected, item.hmac):
            reasons.append("the signature does not match the record metadata")
    actual_digest = hashlib.sha256(_canonical(item.evidence)).hexdigest()
    if actual_digest != item.evidence_sha256:
        reasons.append("the evidence payload was modified after it was signed")
    if runtime_fingerprint(item.evidence) != item.fingerprint:
        reasons.append("the recorded fingerprint does not describe the embedded evidence")
    if expected_fingerprint is not None and expected_fingerprint != item.fingerprint:
        reasons.append(
            "the runtime changed after this evidence was captured; it is stale"
        )
    if item.expired(now=now):
        reasons.append(f"the evidence expired at {item.expires_at}")
    return (not reasons, reasons)
