"""Optional signature envelope for evidence bundles (MW-P2-03).

A local hash detects accidental modification; it cannot distinguish a bundle
whose manifest was rewritten by an attacker. An HMAC over the manifest root
hash proves which held key signed that root. It does **not** prove that the
scientific result is true, and it is optional: unsigned bundles stay usable and
are labelled ``UNATTESTED``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from pathlib import Path
from typing import Any

from mayaworkbench.clock import utcnow
from mayaworkbench.errors import VerificationError

ATTESTATION_NAME = "attestation.json"
PROOF_NAME = ".maya-proof.json"

#: Attestation levels are deliberately about *who signed*, never about result truth.
ATTESTED_LEVELS = ("UNATTESTED", "HASHED", "SIGNED_BY_USER", "SIGNED_BY_CI")


def _load_key(key: bytes | str | None) -> bytes:
    if key is not None:
        return key.encode("utf-8") if isinstance(key, str) else key
    raw = os.environ.get("MAYA_SIGNING_KEY", "")
    if not raw:
        raise VerificationError(
            "No signing key is available",
            hint="Set MAYA_SIGNING_KEY in your environment; it is never stored in the bundle.",
        )
    return raw.encode("utf-8")


def _root_hash(entries: list[dict[str, Any]]) -> str:
    lines = "\n".join(
        f"{entry['sha256']}  {entry['name']}"
        for entry in sorted(entries, key=lambda item: item["name"])
    )
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _manifest_root(manifest: Any) -> tuple[str, str | None]:
    """Return ``(root, problem)`` for an untrusted manifest.

    The attestation signs exactly the manifest root, so a malformed root or
    file list must become a typed verification failure. Encoding a non-ASCII
    "root" as ASCII would otherwise raise ``UnicodeEncodeError`` out of the
    verifier, and a crash is not a verdict.
    """

    if not isinstance(manifest, dict):
        return "", "manifest is not a JSON object"
    root = manifest.get("root_sha256")
    if not isinstance(root, str) or not _SHA256_RE.fullmatch(root):
        return "", "manifest root_sha256 is missing or not a SHA-256 digest"
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        return root, "manifest has no file list"
    for entry in entries:
        if not isinstance(entry, dict):
            return root, "manifest contains a malformed file entry"
        name, digest = entry.get("name"), entry.get("sha256")
        if not isinstance(name, str) or not name:
            return root, "manifest contains a file entry with no name"
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            return root, f"manifest entry for {name} has an invalid sha256"
    return root, None


def _optional_key(key: bytes | str | None) -> bytes | None:
    """Explicit key, else MAYA_SIGNING_KEY, else None (unverified, not an error).

    Signing already falls back to the environment; verification must use the
    same key source, otherwise `verify check-attestation` reports "no key"
    immediately after `verify attest` signed with that environment key.
    """
    if key is not None:
        return key.encode("utf-8") if isinstance(key, str) else key
    raw = os.environ.get("MAYA_SIGNING_KEY", "").strip()
    return raw.encode("utf-8") if raw else None


def sign_bundle(directory: str | Path, *, key: bytes | str | None = None) -> dict[str, Any]:
    target = Path(directory).expanduser().resolve()
    manifest_path = target / "manifest.json"
    if not manifest_path.is_file():
        raise VerificationError("manifest.json is missing; nothing to sign")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise VerificationError(f"manifest.json is unreadable: {exc}") from exc
    root, problem = _manifest_root(manifest)
    if problem is not None:
        raise VerificationError(f"cannot sign a malformed manifest: {problem}")
    if _root_hash(manifest["files"]) != root:
        raise VerificationError(
            "cannot sign a manifest whose root_sha256 does not match its file list"
        )
    secret = _load_key(key)
    signature = hmac.new(secret, root.encode("ascii"), hashlib.sha256).hexdigest()
    payload = {
        "level": "SIGNED_BY_USER",
        "key_id": hashlib.sha256(secret).hexdigest()[:16],
        "root_sha256": root,
        "signature": signature,
        "algorithm": "HMAC-SHA256",
        "signed_at": utcnow().isoformat(),
        "claim": "This signature identifies the signing key for this manifest root; "
        "it does not prove the underlying scientific result.",
    }
    (target / ATTESTATION_NAME).write_text(
        json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8"
    )
    return payload


def verify_attestation(
    directory: str | Path, *, key: bytes | str | None = None
) -> dict[str, Any]:
    target = Path(directory).expanduser().resolve()
    if not target.is_dir():
        return {
            "level": "UNATTESTED",
            "ok": False,
            "verified": False,
            "error": "bundle directory not found",
        }
    path = target / ATTESTATION_NAME
    if not path.is_file():
        return {"level": "UNATTESTED", "ok": True, "verified": False}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"level": "UNATTESTED", "ok": False, "verified": False, "error": str(exc)}
    if not isinstance(payload, dict):
        return {
            "level": "UNATTESTED",
            "ok": False,
            "verified": False,
            "error": "attestation is not a JSON object",
        }
    manifest_path = target / "manifest.json"
    if not manifest_path.is_file():
        return {"level": "UNATTESTED", "ok": False, "verified": False, "error": "manifest missing"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "level": "UNATTESTED",
            "ok": False,
            "verified": False,
            "error": f"manifest.json is unreadable: {exc}",
        }
    current_root, problem = _manifest_root(manifest)
    if problem is not None:
        return {
            "level": str(payload.get("level", "UNATTESTED")),
            "ok": False,
            "verified": False,
            "error": problem,
        }
    if payload.get("root_sha256") != current_root:
        return {
            "level": "SIGNED_BY_USER",
            "ok": False,
            "verified": False,
            "error": "attestation refers to a different manifest root",
        }
    secret = _optional_key(key)
    if secret is None:
        return {
            "level": payload.get("level", "SIGNED_BY_USER"),
            "ok": True,
            "verified": False,
            "key_id": payload.get("key_id"),
            "note": "signature present but no key supplied for verification",
        }
    expected = hmac.new(secret, current_root.encode("ascii"), hashlib.sha256).hexdigest()
    matches = hmac.compare_digest(expected, str(payload.get("signature", "")))
    return {
        "level": payload.get("level", "SIGNED_BY_USER"),
        "ok": matches,
        "verified": matches,
        "key_id": payload.get("key_id"),
        "error": None if matches else "signature does not match the supplied key",
    }


def write_proof(
    directory: str | Path,
    *,
    level: str = "SIGNED_BY_USER",
    identity: str | None = None,
    key: bytes | str | None = None,
) -> dict[str, Any]:
    """Write a `.maya-proof.json` envelope identifying the signer of a manifest root.

    ``SIGNED_BY_CI`` requires an explicit CI identity from the environment; the
    signature still proves only which key signed, not that the result is true.
    """
    if level not in ATTESTED_LEVELS:
        raise VerificationError(f"Unknown attestation level: {level}")
    if level == "SIGNED_BY_CI" and not identity:
        identity = os.environ.get("MAYA_CI_IDENTITY", "")
        if not identity:
            raise VerificationError(
                "SIGNED_BY_CI requires an identity",
                hint="Set MAYA_CI_IDENTITY in the signing environment.",
            )
    target = Path(directory).expanduser().resolve()
    manifest_path = target / "manifest.json"
    if not manifest_path.is_file():
        raise VerificationError("manifest.json is missing; nothing to attest")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise VerificationError(f"manifest.json is unreadable: {exc}") from exc
    root, problem = _manifest_root(manifest)
    if problem is not None:
        raise VerificationError(f"cannot attest a malformed manifest: {problem}")
    if _root_hash(manifest["files"]) != root:
        raise VerificationError(
            "cannot attest a manifest whose root_sha256 does not match its file list"
        )
    secret = _load_key(key)
    signature = hmac.new(secret, root.encode("ascii"), hashlib.sha256).hexdigest()
    payload = {
        "schema": "maya-proof/v1",
        "level": level,
        "identity": identity or "local-user",
        "key_id": hashlib.sha256(secret).hexdigest()[:16],
        "root_sha256": root,
        "signature": signature,
        "algorithm": "HMAC-SHA256",
        "attested_at": utcnow().isoformat(),
        "claim": (
            "This signature identifies the signing key and identity for this manifest "
            "root. It does not prove the scientific result."
        ),
    }
    (target / PROOF_NAME).write_text(
        json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8"
    )
    return payload


def verify_proof(directory: str | Path, *, key: bytes | str | None = None) -> dict[str, Any]:
    """Verify a proof envelope against the current manifest root and held key."""
    target = Path(directory).expanduser().resolve()
    if not target.is_dir():
        return {
            "ok": False,
            "level": "UNATTESTED",
            "verified": False,
            "error": "bundle directory not found",
        }
    path = target / PROOF_NAME
    if not path.is_file():
        return {"ok": True, "level": "UNATTESTED", "verified": False}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "level": "UNATTESTED", "verified": False, "error": str(exc)}
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "level": "UNATTESTED",
            "verified": False,
            "error": "proof is not a JSON object",
        }
    if payload.get("schema") != "maya-proof/v1":
        return {"ok": False, "level": "UNATTESTED", "verified": False, "error": "unknown proof schema"}
    manifest_path = target / "manifest.json"
    if not manifest_path.is_file():
        return {"ok": False, "level": "UNATTESTED", "verified": False, "error": "manifest missing"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "ok": False,
            "level": "UNATTESTED",
            "verified": False,
            "error": f"manifest.json is unreadable: {exc}",
        }
    root, problem = _manifest_root(manifest)
    if problem is not None:
        return {
            "ok": False,
            "level": str(payload.get("level", "UNATTESTED")),
            "verified": False,
            "error": problem,
        }
    if payload.get("root_sha256") != root:
        return {
            "ok": False,
            "level": payload.get("level", "UNATTESTED"),
            "verified": False,
            "error": "proof refers to a different manifest root",
        }
    secret = _optional_key(key)
    if secret is None:
        return {
            "ok": True,
            "level": payload.get("level", "UNATTESTED"),
            "verified": False,
            "identity": payload.get("identity"),
            "note": "no key supplied; signature was not verified",
        }
    expected = hmac.new(secret, root.encode("ascii"), hashlib.sha256).hexdigest()
    matches = hmac.compare_digest(expected, str(payload.get("signature", "")))
    return {
        "ok": matches,
        "level": payload.get("level", "UNATTESTED"),
        "verified": matches,
        "identity": payload.get("identity"),
        "error": None if matches else "signature does not match the supplied key",
    }


__all__ = [
    "ATTESTATION_NAME",
    "PROOF_NAME",
    "ATTESTED_LEVELS",
    "sign_bundle",
    "verify_attestation",
    "write_proof",
    "verify_proof",
]
