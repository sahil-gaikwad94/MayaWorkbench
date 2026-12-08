"""Immutable runtime image manifests and local image inspection (WP1).

An image is identified by more than a tag. A task's reproducibility evidence
needs the base image digest, the platform, the runtime and the lockfile hashes
whose install steps produced it. :class:`ImageManifest` is that record, and
:func:`manifest_cache_key` is the immutable key a layer/package cache can use.

Two rules are enforced in code:

* an image build is refused outside an isolated runtime profile
  (:func:`require_isolated_builder`) — never in the developer's host profile;
* an inspection that cannot be performed reports ``present=False`` with a
  concrete reason instead of assuming the image exists.

Nothing here claims a real container ran: inspection results come from the OCI
client actually reporting them.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol

from mayaworkbench.errors import PolicyError

__all__ = [
    "ISOLATED_BUILD_PROFILES",
    "ImageInspection",
    "ImageManifest",
    "ImageManifestError",
    "build_argv",
    "inspect_image",
    "manifest_cache_key",
    "require_isolated_builder",
]

#: Only an isolated runtime may build an image. A host build executes arbitrary
#: build scripts with the user's privileges, which is exactly the boundary WP1
#: exists to remove.
ISOLATED_BUILD_PROFILES = frozenset({"ROOTLESS_CONTAINER"})

_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_PLATFORM_RE = re.compile(r"^[a-z0-9_]+/[a-z0-9_]+$")
_REFERENCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/:@]*$")


class ImageManifestError(ValueError):
    """An image manifest is malformed and cannot be used as evidence."""


@dataclass(frozen=True)
class ImageManifest:
    """The immutable description of the image a task runtime starts from."""

    reference: str
    digest: str
    platform: str
    runtime: str
    lockfile_hashes: Mapping[str, str] = field(default_factory=dict)
    install_commands: tuple[tuple[str, ...], ...] = ()
    sbom_sha256: str | None = None
    builder: str = "podman"

    def __post_init__(self) -> None:
        if not _REFERENCE_RE.match(self.reference or ""):
            raise ImageManifestError(
                "the image reference is empty or contains unsupported characters"
            )
        if not _DIGEST_RE.match(self.digest or ""):
            raise ImageManifestError(
                "the image digest must be a sha256 digest, not a mutable tag"
            )
        if not _PLATFORM_RE.match(self.platform or ""):
            raise ImageManifestError("the image platform must look like 'linux/amd64'")
        if not self.runtime:
            raise ImageManifestError("the image runtime (for example 'python-3.12') is required")
        for name, digest in self.lockfile_hashes.items():
            if not _DIGEST_RE.match(str(digest)):
                raise ImageManifestError(f"lockfile hash for {name!r} is not a sha256 digest")
        for command in self.install_commands:
            if not command or not all(isinstance(part, str) and part for part in command):
                raise ImageManifestError("install commands must be non-empty argv tuples")
        if self.sbom_sha256 is not None and not _DIGEST_RE.match(self.sbom_sha256):
            raise ImageManifestError("the SBOM digest must be a sha256 digest")

    def document(self) -> dict[str, Any]:
        return {
            "reference": self.reference,
            "digest": self.digest,
            "platform": self.platform,
            "runtime": self.runtime,
            "lockfile_hashes": dict(sorted(self.lockfile_hashes.items())),
            "install_commands": [list(command) for command in self.install_commands],
            "sbom_sha256": self.sbom_sha256,
            "builder": self.builder,
        }

    def as_dict(self) -> dict[str, Any]:
        return self.document()

    @property
    def digest_reference(self) -> str:
        """``name@sha256:...`` — a reference a runtime cannot silently retag."""

        return f"{self.reference.split('@', 1)[0]}@{self.digest}"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ImageManifest":
        try:
            return cls(
                reference=str(data["reference"]),
                digest=str(data["digest"]),
                platform=str(data["platform"]),
                runtime=str(data["runtime"]),
                lockfile_hashes={
                    str(name): str(digest)
                    for name, digest in dict(data.get("lockfile_hashes") or {}).items()
                },
                install_commands=tuple(
                    tuple(str(part) for part in command)
                    for command in data.get("install_commands") or ()
                ),
                sbom_sha256=(
                    str(data["sbom_sha256"]) if data.get("sbom_sha256") else None
                ),
                builder=str(data.get("builder") or "podman"),
            )
        except (KeyError, TypeError) as exc:
            raise ImageManifestError(f"the image manifest is incomplete: {exc}") from exc


def manifest_cache_key(manifest: ImageManifest) -> str:
    """Content key for a package/layer cache: image + platform + dependencies."""

    canonical = json.dumps(manifest.document(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ImageInspection:
    """What the local OCI client reported about an image reference."""

    reference: str
    present: bool
    digest: str = ""
    platform: str = ""
    size_bytes: int = 0
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "reference": self.reference,
            "present": self.present,
            "digest": self.digest,
            "platform": self.platform,
            "size_bytes": self.size_bytes,
            "reason": self.reason,
        }


class CommandRunnerLike(Protocol):  # pragma: no cover - structural typing only
    def run(
        self, argv: list[str], *, timeout_seconds: int, **kwargs: Any
    ) -> Any: ...


def inspect_image(
    runner: CommandRunnerLike | Callable[[list[str], int], Any],
    reference: str,
    *,
    timeout_seconds: int = 30,
) -> ImageInspection:
    """Ask the OCI client what image a reference currently resolves to.

    A failure is reported as ``present=False`` with the client's own reason; it
    is never converted into "the image is available".
    """

    argv = ["podman", "inspect", "--type", "image", "--format", "json", reference]
    try:
        if callable(getattr(runner, "run", None)):
            result = runner.run(argv, timeout_seconds=timeout_seconds)  # type: ignore[union-attr]
        else:
            result = runner(argv, timeout_seconds)  # type: ignore[operator]
    except Exception as exc:  # noqa: BLE001 - an inspection failure is the result
        return ImageInspection(reference, False, reason=f"{type(exc).__name__}: {exc}"[:400])

    exit_code = getattr(result, "exit_code", None)
    if exit_code is None and isinstance(result, tuple) and len(result) == 3:
        exit_code, stdout, stderr = result
    else:
        stdout = getattr(result, "stdout", "") or ""
        stderr = getattr(result, "stderr", "") or ""
    if exit_code != 0:
        detail = (stderr or stdout).strip()[:400]
        return ImageInspection(
            reference, False, reason=detail or f"the OCI client exited {exit_code}"
        )
    try:
        payload = json.loads(stdout)
    except (TypeError, ValueError):
        return ImageInspection(reference, False, reason="the client did not return JSON")
    if isinstance(payload, list):
        if not payload:
            return ImageInspection(reference, False, reason="the client returned no image record")
        record = payload[0]
    elif isinstance(payload, dict):
        record = payload
    else:  # pragma: no cover - defensive
        return ImageInspection(reference, False, reason="the client returned an unexpected shape")
    if not isinstance(record, dict):
        return ImageInspection(reference, False, reason="the image record is not an object")
    digest = str(record.get("Digest") or "")
    os_name = str(record.get("Os") or "")
    architecture = str(record.get("Architecture") or "")
    size = record.get("Size") or 0
    try:
        size_bytes = int(size)
    except (TypeError, ValueError):
        size_bytes = 0
    return ImageInspection(
        reference=reference,
        present=True,
        digest=digest,
        platform=f"{os_name}/{architecture}" if os_name and architecture else "",
        size_bytes=size_bytes,
        reason="",
    )


def require_isolated_builder(trust_profile: str) -> None:
    """Refuse an image build outside an isolated runtime profile."""

    if trust_profile not in ISOLATED_BUILD_PROFILES:
        raise PolicyError(
            f"image builds are refused for trust profile {trust_profile!r}",
            hint="A build executes project install scripts; run it inside "
            "ROOTLESS_CONTAINER, never on the host.",
        )


def build_argv(
    manifest: ImageManifest,
    *,
    context: str,
    tag: str,
    trust_profile: str = "ROOTLESS_CONTAINER",
) -> list[str]:
    """Build the OCI client argv for an isolated, reproducible image build.

    The argv is *data*: it is produced only after the manifest validates and the
    caller is in an isolated profile. It pins the platform, never pulls a base
    image implicitly, and labels the build with the manifest cache key so the
    resulting image is traceable to its lockfiles.
    """

    require_isolated_builder(trust_profile)
    key = manifest_cache_key(manifest)
    return [
        manifest.builder,
        "build",
        "--platform",
        manifest.platform,
        "--pull=never",
        "--label",
        f"maya.image.cache-key={key}",
        "--label",
        f"maya.image.runtime={manifest.runtime}",
        "--label",
        f"maya.image.base-digest={manifest.digest}",
        "--tag",
        tag,
        context,
    ]
