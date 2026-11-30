"""Bounded environment briefing for the implementer (agentic environment).

The agent starts a task inside a worktree but has no idea which toolchain the
repository actually uses. It then guesses `pytest` in a Node project, or tries a
network install that the task's policy will refuse. ``env_detect`` exists as an
explicit tool, but relying on the model to call it is a wasted turn.

This module derives a small, deterministic briefing from the files in the
worktree: detected ecosystems, package managers, the argv a provisioner would
run, which install steps need explicit network approval, present/absent
lockfiles and declared services. It executes nothing and installs nothing; it
is *knowledge* injected into orientation, not permission.

The brief is capped so it cannot crowd out repository context, and a failure to
detect is reported as ``available: false`` with the reason rather than an empty
guess.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

MAX_BRIEF_CHARS = 1_400
MAX_RENDER_CHARS = 1_100
MAX_STEPS = 12


def build_environment_brief(
    root: str | Path, *, max_chars: int = MAX_BRIEF_CHARS
) -> dict[str, Any]:
    """Inspect ``root`` and return a bounded environment briefing.

    The function never raises: a broken or unreadable tree yields
    ``{"available": False, "reason": ...}`` so an orientation build cannot fail
    because of environment detection.
    """
    try:
        from mayaworkbench.workspace.environments import requires_network, resolve_spec

        spec = resolve_spec(Path(root), runtime="ROOTLESS_CONTAINER")
    except Exception as exc:  # noqa: BLE001 - orientation is best effort
        return {
            "kind": "environment_brief",
            "available": False,
            "reason": f"{type(exc).__name__}: {exc}"[:300],
        }

    steps = [
        {
            "purpose": step.purpose,
            "argv": list(step.argv),
            "requires_network": requires_network(step),
        }
        for step in spec.steps
    ][:MAX_STEPS]
    brief: dict[str, Any] = {
        "kind": "environment_brief",
        "available": True,
        "source": "filesystem detection of the task worktree; nothing was executed",
        "ecosystems": list(spec.ecosystems),
        "confidence": str(spec.provenance.get("detection_confidence", "")),
        "lockfiles": dict(sorted(spec.lockfiles.items())),
        "lockfile_absent": list(spec.lockfile_absent),
        "package_managers": dict(sorted(spec.package_managers.items())),
        "steps": steps,
        "install_steps_requiring_approval": sorted(
            step["purpose"] for step in steps if step["requires_network"]
        ),
        "services": [service.as_dict() for service in spec.services],
        "spec_sha256": spec.spec_sha256,
        "max_steps": MAX_STEPS,
        "truncated": len(spec.steps) > MAX_STEPS,
        "notes": list(spec.notes[:6]),
    }
    encoded = len(repr(brief))
    if encoded > max_chars:
        brief["notes"] = brief["notes"][:2]
        brief["truncated"] = True
        brief["note"] = (
            f"brief trimmed from {encoded} characters to fit the orientation budget"
        )
    return brief


def render_environment_brief(
    brief: dict[str, Any] | None, *, max_chars: int = MAX_RENDER_CHARS
) -> str:
    """Render a brief as compact prompt text, capped and honest when cut."""
    if not brief:
        return ""
    if not brief.get("available", True):
        return f"Environment: unavailable ({brief.get('reason', 'detection failed')})."
    parts: list[str] = []
    ecosystems = ", ".join(brief.get("ecosystems") or []) or "none detected"
    parts.append(f"Detected ecosystems: {ecosystems}.")
    managers = brief.get("package_managers") or {}
    if managers:
        parts.append(
            "Package managers: "
            + ", ".join(f"{key}={value}" for key, value in sorted(managers.items()))
            + "."
        )
    absent = brief.get("lockfile_absent") or []
    if absent:
        parts.append(
            "No lockfile detected for: " + ", ".join(absent)
            + " (install steps are explicit, not pinned)."
        )
    steps = brief.get("steps") or []
    if steps:
        rendered = "; ".join(
            f"{step['purpose']}: {' '.join(step['argv'])}" for step in steps[:8]
        )
        parts.append(f"Provisioning plan (not executed): {rendered}.")
    network = brief.get("install_steps_requiring_approval") or []
    if network:
        parts.append(
            "Steps that need explicit network approval: " + ", ".join(network) + "."
        )
    services = brief.get("services") or []
    if services:
        parts.append(
            "Declared services (not started by this release): "
            + ", ".join(f"{item.get('name')}:{item.get('port')}" for item in services)
            + "."
        )
    parts.append(
        "This is detection only. Do not assume a dependency is installed, and do "
        "not attempt a network install without the contract's approval."
    )
    text = " ".join(parts)
    if len(text) > max_chars:
        text = text[: max_chars - 20].rstrip() + " [brief truncated]"
    return text


__all__ = [
    "MAX_BRIEF_CHARS",
    "MAX_RENDER_CHARS",
    "build_environment_brief",
    "render_environment_brief",
]
