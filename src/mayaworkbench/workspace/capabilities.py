"""Canonical runtime capability evidence for the execution plane.

This module reports what the host can *actually* provide. It never translates
"the OS has a knob" into "Maya enforces it": a controller name is only presence
evidence, a namespace flag is only a claim, and a profile is available only
after the corresponding runtime probe passes. Per-run enforcement evidence
comes from ``CommandResult.limits`` after an in-child readback.

All consumers (CLI doctor/profiles, environment doctor, docs) use the single
:class:`ExecutionCapabilityReport` produced here so the status terminology
cannot drift between surfaces.
"""

from __future__ import annotations

import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mayaworkbench.domain.enums import ExecutionTrust
from mayaworkbench.workspace.backends import RootlessContainerBackend
from mayaworkbench.workspace.cgroups import probe_cgroup_enforcement
from mayaworkbench.workspace.runner import (
    CommandPolicy,
    LIMIT_NAMES,
    _network_probe_script,
)

try:  # POSIX only
    import resource  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - Windows
    resource = None  # type: ignore[assignment]


_RLIMIT_BY_NAME = {
    "cpu_time": "RLIMIT_CPU",
    "memory": "RLIMIT_AS",
    "open_files": "RLIMIT_NOFILE",
    "file_size": "RLIMIT_FSIZE",
}


def _network_probe() -> dict[str, Any]:
    """Positive proof only: an isolated child cannot reach a parent listener."""
    unshare = shutil.which("unshare")
    if not unshare:
        return {"available": False, "reason": "unshare is not installed"}
    failures: list[str] = []
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        port = int(listener.getsockname()[1])
        for flags in (["-n"], ["-Urn"]):
            try:
                probe = subprocess.run(
                    [unshare, *flags, sys.executable, "-c", _network_probe_script(port)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=10,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                failures.append(f"{' '.join(flags)}: {exc}")
                continue
            if probe.returncode == 0:
                return {
                    "available": True,
                    "mechanism": "network_namespace",
                    "flags": flags,
                    "verification": "positive_loopback_unreachability",
                }
            detail = (probe.stderr or b"").decode("utf-8", errors="replace").strip()
            failures.append(f"{' '.join(flags)}: {detail or f'exit {probe.returncode}'}")
    except OSError as exc:  # pragma: no cover - loopback bind failure
        failures.append(f"could not create verification listener: {exc}")
    finally:
        listener.close()
    return {"available": False, "reason": "; ".join(failures)}


def _cgroup_probe() -> dict[str, Any]:
    enforcement = probe_cgroup_enforcement()
    controllers_path = "/sys/fs/cgroup/cgroup.controllers"
    try:
        with open(controllers_path, encoding="ascii") as handle:
            present = handle.read().split()
    except OSError:
        present = []
    return {
        "available": bool(enforcement["available"]),
        "controllers": present,
        "pids": "pids" in present,
        "wired_into_runner": True,
        "verification": enforcement,
        "note": (
            "Controller names are presence only. A writable delegated child scope "
            "with an exact finite pids.max readback is required before the runner "
            "reports process_count: enforced."
        ),
    }


_OCI_LIMIT_PROBE = r"""
import json, os, socket, sys

port, expected_pids, expected_mem_mb, expected_cpus, secret_marker = sys.argv[1:6]
report = {"limits": {}, "network": {}, "secrets": {}, "mounts": {}}

# Effective cgroup v2 values as seen by THIS container.
for name, path in (
    ("pids", "/sys/fs/cgroup/pids.max"),
    ("memory_bytes", "/sys/fs/cgroup/memory.max"),
    ("cpu_quota", "/sys/fs/cgroup/cpu.max"),
):
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            report["limits"][name] = handle.read().strip()
    except OSError as exc:
        report["limits"][name] = "unreadable:" + type(exc).__name__

# Active network probe: a --network none container cannot reach a listener
# owned by the parent on loopback. Flag presence alone is not proof.
try:
    connection = socket.create_connection(("127.0.0.1", int(port)), timeout=1)
    connection.close()
    report["network"] = "REACHABLE"
except OSError:
    report["network"] = "DENIED"

# Secret denial from every task-visible mount. The original worktree's .env and
# git config must not exist in the sanitized snapshot at /src.
for label, path in (
    ("src_env", "/src/.env"),
    ("src_git_config", "/src/.git/config"),
    ("src_npmrc", "/src/.npmrc"),
    ("src_credentials", "/src/config/credentials.json"),
):
    try:
        with open(path, "rb") as handle:
            data = handle.read(256).decode("utf-8", "replace")
        report["secrets"][label] = "LEAK" if secret_marker in data else "READABLE"
    except OSError:
        report["secrets"][label] = "DENIED"

# Mount visibility: /src must be a read-only bind, /work a writable bind.
try:
    with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as handle:
        mountinfo = handle.read()
    report["mounts"]["src"] = any(" /src " in line for line in mountinfo.splitlines())
    report["mounts"]["work"] = any(" /work " in line for line in mountinfo.splitlines())
except OSError:
    pass

print("MAYA_OCI_PROBE=" + json.dumps(report, sort_keys=True))
"""


def _verified_limit(
    name: str, requested: Any, observed: Any, *, matcher=None
) -> dict[str, Any]:
    """Build per-limit evidence from an observed value (never from the policy)."""
    ok = False
    if matcher is not None:
        try:
            ok = bool(matcher(observed))
        except (TypeError, ValueError):
            ok = False
    else:
        # cgroup files report integers as strings; compare numerically when
        # both sides are integral so a readback of "8" matches a request of 8.
        candidate = observed
        if isinstance(observed, str) and observed.isdigit():
            candidate = int(observed)
        ok = (
            not isinstance(observed, bool)
            and candidate == requested
            and observed not in (None, "", "max", "unreadable")
        )
    return {
        "requested": requested,
        "observed": observed,
        "status": "enforced" if ok else "not_applied",
        "mechanism": "cgroup-v2-live-readback" if ok else None,
        "detail": (
            f"{name} read back inside the task container and matched the request"
            if ok
            else f"{name} could not be verified against the request inside the container"
        ),
    }


def verified_limits_from_probe(oci: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extract the enforced per-limit evidence from an OCI probe report."""
    limits = oci.get("smoke_test", {}).get("limits", {})
    return {
        name: limits[name]
        for name in ("cpu_quota", "memory_bytes", "pids")
        if isinstance(limits.get(name), dict) and limits[name].get("status") == "enforced"
    }



def _oci_probe() -> dict[str, Any]:
    """Verify rootless OCI availability with a live, task-equivalent probe.

    Controller names and a `container starts` smoke test are not evidence that
    a *specific* limit is applied. The authoritative answer comes from
    :meth:`RootlessContainerBackend.verify_capabilities`, which reads the
    effective ``pids.max``/``memory.max``/``cpu.max`` and rlimits back from
    inside a container launched with the same flags a task uses.

    The probe is opt-in (``MAYA_OCI_SMOKE=1``) because it starts a container;
    until it passes, every limit stays ``not_applied`` and the profile is
    unavailable.
    """

    allow_docker = os.environ.get("MAYA_ALLOW_DOCKER", "").lower() in {"1", "true", "yes"}
    podman = shutil.which("podman")
    docker = shutil.which("docker") if allow_docker else None
    tool = podman or docker
    rootless = False
    reasons: list[str] = []
    if tool is None:
        reasons.append(
            "no verified rootless OCI runtime found (podman preferred; docker requires "
            "MAYA_ALLOW_DOCKER=1 and explicit rootless verification)"
        )
    elif Path(tool).name == "podman":
        try:
            info = subprocess.run(
                [tool, "info", "--format", "{{.Host.Security.Rootless}}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            rootless = (
                info.returncode == 0
                and info.stdout.decode("ascii", "replace").strip() == "true"
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            reasons.append(f"podman rootless verification failed: {exc}")
        if not rootless:
            reasons.append("podman did not confirm a rootless host")
    else:
        reasons.append("docker rootless status is unverified by this probe")

    cgroup = probe_cgroup_enforcement()
    # Deliberately small, fast values: the probe proves the *mechanism* at these
    # values. A real task re-verifies with its own contract policy before use.
    policy = CommandPolicy(
        profile="CPU_SMOKE",
        trust_profile="LOCAL_TRUSTED",
        network_policy="DENY_BY_DEFAULT",
        dependency_policy="DENY",
        max_processes=16,
        memory_limit_mb=512,
        cpu_time_seconds=2,
        cpu_quota=1.0,
        max_runtime_seconds=300,
    )
    probe_home = Path(tempfile.gettempdir()) / "maya-capability-probe"
    backend = RootlessContainerBackend(
        Path.cwd(),
        probe_home,
        policy,
        tool=Path(tool).name if tool else None,
        allow_docker=allow_docker,
    )
    prerequisites_ok, prerequisite_reasons = backend.prerequisites()
    smoke_enabled = os.environ.get("MAYA_OCI_SMOKE", "").lower() in {
        "1",
        "true",
        "yes",
    }
    smoke: dict[str, Any] = {"status": "not_run"}
    evidence: dict[str, Any] | None = None
    if not smoke_enabled:
        smoke["detail"] = (
            "set MAYA_OCI_SMOKE=1 to run the bounded in-container probe; "
            "availability stays false until it passes"
        )
    elif not prerequisites_ok:
        smoke = {
            "status": "skipped",
            "detail": "; ".join(prerequisite_reasons),
        }
    else:
        observed = backend.verify_capabilities()
        evidence = observed.as_dict()
        smoke = {
            "status": observed.probe_status,
            "detail": observed.detail[:500],
            "mandatory_failures": observed.mandatory_failures,
        }

    capabilities = backend.capabilities().as_dict()
    available = bool(capabilities["available"] and smoke["status"] == "passed")
    if not available:
        reasons.extend(capabilities.get("reasons") or [])
    return {
        "available": available,
        "runtime": {"tool": tool, "rootless": rootless},
        "cgroup": cgroup,
        "smoke_test": smoke,
        "evidence": evidence,
        "capabilities": capabilities,
        "limit_policy": policy.describe(),
        "reason": "; ".join(dict.fromkeys(reasons))
        if reasons
        else "rootless OCI isolation verified by a live in-container probe",
    }


@dataclass(frozen=True)
class ExecutionCapabilityReport:
    """Machine-readable, single-source execution truth for every surface."""

    runtime: dict[str, Any]
    trust_profiles: dict[str, Any]
    limits: dict[str, Any]
    network_isolation: dict[str, Any]
    cgroup_v2: dict[str, Any]
    execution_backends: dict[str, Any]
    warning: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "runtime": self.runtime,
            "trust_profiles": self.trust_profiles,
            "limits": self.limits,
            "network_isolation": self.network_isolation,
            "cgroup_v2": self.cgroup_v2,
            "execution_backends": self.execution_backends,
            "warning": self.warning,
        }


def probe_execution_capability_report() -> ExecutionCapabilityReport:
    """Generate the canonical report from live runtime probes."""
    limits: dict[str, Any] = {}
    for name in LIMIT_NAMES:
        if name == "wall_time":
            limits[name] = {
                "available": True,
                "mechanism": "supervisor",
                "detail": "parent polls the wall clock and kills the process group",
            }
        elif name == "process_count":
            limits[name] = {
                "available": False,
                "mechanism": None,
                "detail": "RLIMIT_NPROC is per-UID and not enforced for privileged "
                "processes; process count is enforced only by a verified cgroup "
                "scope (CommandRunner use_cgroup_scope) or a container backend, "
                "and is reported per run in CommandResult.limits",
            }
        elif name == "cpu_quota":
            limits[name] = {
                "available": False,
                "mechanism": None,
                "detail": "CPU concurrency (cores) is a cgroup cpu.max control; the "
                "host runner reports it as unsupported and the container backend "
                "proves it with an in-container readback",
            }
        else:
            attribute = _RLIMIT_BY_NAME[name]
            supported = resource is not None and hasattr(resource, attribute)
            limits[name] = {
                "available": bool(supported),
                "mechanism": f"rlimit-{name}" if supported else None,
                "detail": "kernel support only; per-run status comes from getrlimit "
                "readback in CommandResult.limits",
            }

    network = _network_probe()
    cgroup = _cgroup_probe()
    oci = _oci_probe()
    backend_caps = dict(oci["capabilities"])
    backend_caps["available"] = bool(backend_caps["available"] and oci["available"])
    backend_caps["oci_verification"] = oci

    profiles: dict[str, Any] = {}
    descriptions = {
        ExecutionTrust.READ_ONLY_ANALYSIS: (
            "read-only tool mask enforced in ToolGateway; zero subprocesses or writes"
        ),
        ExecutionTrust.LOCAL_TRUSTED: "host user privileges; NOT a sandbox",
        ExecutionTrust.ROOTLESS_CONTAINER: "rootless OCI with verified cgroups",
        ExecutionTrust.REMOTE_MICROVM: "per-task isolated VM (user-owned infrastructure)",
        ExecutionTrust.GPU_RUNNER: "user-owned GPU/TPU runner (user-owned infrastructure)",
    }
    for profile in ExecutionTrust:
        if profile is ExecutionTrust.LOCAL_TRUSTED:
            available, reason = True, "implemented and labelled; host privileges, not a sandbox"
        elif profile is ExecutionTrust.READ_ONLY_ANALYSIS:
            available, reason = (
                True,
                "enforced by ToolGateway read-only capability mask; "
                "no subprocesses or writes are permitted",
            )
        elif profile is ExecutionTrust.ROOTLESS_CONTAINER:
            available = oci["available"]
            reason = f"{oci['reason']}; smoke test: {oci['smoke_test']['status']}"
        else:
            available, reason = False, (
                "requires user-provided infrastructure; requests are blocked rather than downgraded"
            )
        profiles[profile.value] = {
            "available": bool(available),
            "boundary": descriptions[profile],
            "reason": reason,
        }

    uid = os.getuid() if hasattr(os, "getuid") else None
    return ExecutionCapabilityReport(
        runtime={
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "uid": uid,
            "privileged": bool(uid == 0),
        },
        trust_profiles=profiles,
        limits=limits,
        network_isolation=network,
        cgroup_v2=cgroup,
        execution_backends={
            "trusted-local": {
                "available": True,
                "boundary": "host user privileges; NOT a sandbox",
            },
            "rootless-container": backend_caps,
        },
        warning=(
            "LOCAL_TRUSTED executes project code with the user's OS privileges "
            "and is NOT a sandbox. A Git worktree is source isolation, not process or "
            "filesystem isolation."
        ),
    )


def probe_execution_capabilities() -> dict[str, Any]:
    """Backwards-compatible JSON-serialisable view of the canonical report."""
    return probe_execution_capability_report().as_dict()


# ------------------------------------------------------------------ matrix

#: The only statuses a capability may have in this product. There is no
#: "probably fine": an unverified isolation boundary is ``SHIPPED_UNVERIFIED``,
#: never ``LIVE_VERIFIED``.
CAPABILITY_STATUSES = (
    "LIVE_VERIFIED",
    "SHIPPED_UNVERIFIED",
    "PARTIAL",
    "SPEC_ONLY",
    "NOT_STARTED",
)

_PROJECT_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class CapabilityRow:
    """One capability, its single status, where it lives and what proved it."""

    capability: str
    status: str
    source: str
    tests: tuple[str, ...]
    evidence: str

    def __post_init__(self) -> None:
        if self.status not in CAPABILITY_STATUSES:
            raise ValueError(f"unknown capability status {self.status!r}")

    def as_dict(self) -> dict[str, Any]:
        return {
            "capability": self.capability,
            "status": self.status,
            "source": self.source,
            "tests": list(self.tests),
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class CapabilityMatrix:
    """Current truth derived from code registrations and live probes."""

    rows: tuple[CapabilityRow, ...]
    probe: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        counts: dict[str, int] = {status: 0 for status in CAPABILITY_STATUSES}
        for row in self.rows:
            counts[row.status] += 1
        return {
            "capabilities": [row.as_dict() for row in self.rows],
            "counts": counts,
            "probe": self.probe,
            "statuses": list(CAPABILITY_STATUSES),
        }


def _registered_tools() -> tuple[list[str], list[str]]:
    from mayaworkbench.workspace import tools as tool_module

    capabilities = getattr(tool_module, "TOOL_CAPABILITIES", {}) or {}
    read_only = getattr(tool_module, "READ_ONLY_TOOLS", frozenset()) or ()
    return sorted(str(name) for name in capabilities), sorted(str(name) for name in read_only)


def _checker_families() -> list[str]:
    from mayaworkbench.tasks.checkers import FAMILIES

    return [str(family.name) for family in FAMILIES]


def _discovery_providers() -> list[str]:
    """Names of the search providers this build actually registers."""

    from mayaworkbench.research import discovery as discovery_module

    base = getattr(discovery_module, "SearchProvider", None)
    names: set[str] = set()
    for value in vars(discovery_module).values():
        if not isinstance(value, type) or base is None or not issubclass(value, base):
            continue
        if value is base:
            continue
        name = getattr(value, "name", "")
        if isinstance(name, str) and name:
            names.add(name)
    return sorted(names)


def _static_rows() -> list[CapabilityRow]:
    tools, read_only = _registered_tools()
    families = _checker_families()
    providers = _discovery_providers()
    return [
        CapabilityRow(
            "tool_gateway",
            "SHIPPED_UNVERIFIED",
            "src/mayaworkbench/workspace/tools.py",
            ("tests/test_tool_gateway_runner.py", "tests/test_advanced_tools.py"),
            f"{len(tools)} registered tools; {len(read_only)} are in the read-only mask",
        ),
        CapabilityRow(
            "checker_families",
            "SHIPPED_UNVERIFIED",
            "src/mayaworkbench/tasks/checkers.py",
            ("tests/test_checkers.py", "tests/test_agent_intelligence.py"),
            f"{len(families)} families: {', '.join(families)}",
        ),
        CapabilityRow(
            "research.discovery",
            "SHIPPED_UNVERIFIED",
            "src/mayaworkbench/research/discovery.py",
            ("tests/test_typed_claims.py", "tests/test_fetch_pinning.py"),
            "registered search providers: " + (", ".join(providers) or "none"),
        ),
        CapabilityRow(
            "sessions",
            "SHIPPED_UNVERIFIED",
            "src/mayaworkbench/workspace/sessions.py",
            ("tests/test_sessions.py", "tests/test_container_sessions.py"),
            "host and container-owned sessions; container ownership needs a live OCI host",
        ),
        CapabilityRow(
            "environment.provisioning",
            "PARTIAL",
            "src/mayaworkbench/workspace/provisioning.py",
            ("tests/test_environment_provisioning.py", "tests/test_provisioning.py"),
            "declared steps and inventory run only inside an isolated runtime; no image "
            "build, package cache or service lifecycle in the provisioner itself",
        ),
        CapabilityRow(
            "environment.images",
            "PARTIAL",
            "src/mayaworkbench/workspace/images.py",
            ("tests/test_runtime_lifecycle.py",),
            "immutable image manifests, cache keys, inspection and isolated build argv; "
            "no live build on this host",
        ),
        CapabilityRow(
            "environment.services",
            "PARTIAL",
            "src/mayaworkbench/workspace/services.py",
            ("tests/test_runtime_lifecycle.py",),
            "declared service start/health/log/stop with a required-service gate; needs a "
            "runtime that can own a persistent process",
        ),
        CapabilityRow(
            "runtime.recovery",
            "SHIPPED_UNVERIFIED",
            "src/mayaworkbench/workspace/recovery.py",
            ("tests/test_runtime_lifecycle.py",),
            "per-runtime journal plus idempotent reconciliation (unit-tested; a real "
            "container stop is host-dependent)",
        ),
        CapabilityRow(
            "runtime.evidence_attestation",
            "SHIPPED_UNVERIFIED",
            "src/mayaworkbench/workspace/attestation.py",
            ("tests/test_runtime_lifecycle.py",),
            "HMAC-SHA256 runtime evidence with fingerprint staleness and expiry; user key only",
        ),
        CapabilityRow(
            "verification.evidence",
            "SHIPPED_UNVERIFIED",
            "src/mayaworkbench/verification/bundle.py",
            ("tests/test_verification_evidence.py", "tests/test_attestation.py"),
            "hash-verified bundles with optional user-key signing; no external identity",
        ),
        CapabilityRow(
            "evaluation.run_corpus",
            "SHIPPED_UNVERIFIED",
            "src/mayaworkbench/evaluation/corpus.py",
            ("tests/test_eval_corpus.py",),
            "hash-pinned run corpus with drift refusal; internal seed corpus only",
        ),
    ]


def capability_matrix() -> CapabilityMatrix:
    """Build the capability matrix from registrations and live probes.

    Nothing in this function copies a historical status line: registration rows
    count what the modules actually export, and execution rows follow the probe
    report (an unavailable isolated profile can never be ``LIVE_VERIFIED``).
    """

    report = probe_execution_capability_report().as_dict()
    rows: list[CapabilityRow] = []

    for name, item in report["trust_profiles"].items():
        reason = str(item.get("reason") or "")
        if item["available"] and "live probe" in reason:
            status = "LIVE_VERIFIED"
        elif item["available"]:
            status = "SHIPPED_UNVERIFIED"
        else:
            status = "PARTIAL"
        rows.append(
            CapabilityRow(
                f"execution.profile.{name}",
                status,
                "src/mayaworkbench/workspace/capabilities.py",
                ("tests/test_runner_capabilities.py",),
                reason,
            )
        )

    for name, item in report["execution_backends"].items():
        if name == "trusted-local":
            rows.append(
                CapabilityRow(
                    "execution.backend.trusted-local",
                    "SHIPPED_UNVERIFIED",
                    "src/mayaworkbench/workspace/backends.py",
                    ("tests/test_execution_backends.py",),
                    str(item.get("boundary") or "host user privileges; NOT a sandbox"),
                )
            )
            continue
        available = bool(item.get("available"))
        rows.append(
            CapabilityRow(
                f"execution.backend.{name}",
                "LIVE_VERIFIED" if available else "SHIPPED_UNVERIFIED",
                "src/mayaworkbench/workspace/backends.py",
                ("tests/test_execution_backends.py", "tests/test_runtime_workspace.py"),
                (
                    "live in-container probe passed"
                    if available
                    else "; ".join(item.get("reasons") or []) or "implemented; not live-verified here"
                ),
            )
        )

    for name, item in report["limits"].items():
        available = bool(item.get("available"))
        rows.append(
            CapabilityRow(
                f"resource_limit.{name}",
                "SHIPPED_UNVERIFIED" if available else "PARTIAL",
                "src/mayaworkbench/workspace/resource_limits.py",
                ("tests/test_runner_limits.py", "tests/test_runtime_lifecycle.py"),
                str(item.get("detail") or item.get("mechanism") or ""),
            )
        )

    rows.extend(_static_rows())
    return CapabilityMatrix(rows=tuple(rows), probe=report)


def capability_source_exists(relative: str) -> bool:
    """Whether a matrix row points at a real file (used by its regression test)."""

    return (_PROJECT_ROOT / relative).is_file()


__all__ = [
    "CAPABILITY_STATUSES",
    "CapabilityMatrix",
    "CapabilityRow",
    "ExecutionCapabilityReport",
    "_OCI_LIMIT_PROBE",
    "_verified_limit",
    "capability_matrix",
    "capability_source_exists",
    "verified_limits_from_probe",
    "probe_execution_capability_report",
    "probe_execution_capabilities",
]
