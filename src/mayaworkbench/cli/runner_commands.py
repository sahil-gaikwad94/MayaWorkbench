"""CLI commands for execution-plane capability evidence (WP0/WP1)."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
from pathlib import Path

from mayaworkbench.config import AppPaths
from mayaworkbench.workspace.capabilities import (
    capability_matrix,
    probe_execution_capabilities,
)
from mayaworkbench.workspace.recovery import reconcile
from mayaworkbench.workspace.sanitize import remove_tree


def register_runner_commands(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    runner = sub.add_parser(
        "runner", help="Inspect execution capabilities and trust profiles"
    )
    runner_sub = runner.add_subparsers(dest="runner_command", metavar="<action>")
    runner_sub.add_parser(
        "doctor", help="Report what the host can actually enforce at runtime"
    ).set_defaults(func=cmd_runner_doctor)
    runner_sub.add_parser(
        "profiles", help="List execution trust profiles and their availability"
    ).set_defaults(func=cmd_runner_profiles)
    runner_sub.add_parser(
        "matrix",
        help="Capability matrix derived from code registrations and live probes",
    ).set_defaults(func=cmd_runner_matrix)
    recover = runner_sub.add_parser(
        "recover",
        help="Stop and remove runtimes left behind by a crashed worker",
    )
    recover.add_argument(
        "--root",
        default=None,
        help="Directory to scan for runtime journals (default: the Maya data directory)",
    )
    recover.add_argument(
        "--stale-seconds",
        type=int,
        default=None,
        help="Only reconcile runtimes older than this; a fresh runtime may still be live",
    )
    recover.add_argument(
        "--force",
        action="store_true",
        help="Reconcile even when the runtime is younger than --stale-seconds",
    )
    recover.set_defaults(func=cmd_runner_recover)


def cmd_runner_doctor(args: argparse.Namespace) -> int:
    console = args.console
    report = probe_execution_capabilities()
    if console.json_mode:
        console.json(report)
        return 0
    console.heading("Execution capabilities")
    console.print(f"Python {report['runtime']['python']} on {report['runtime']['platform']}")
    console.print(
        f"uid={report['runtime']['uid']} privileged={report['runtime']['privileged']}"
    )
    console.section("Resource limits")
    for name, item in report["limits"].items():
        mechanism = item["mechanism"] or "none"
        console.print(f"  {name:16} available={item['available']!s:5} mechanism={mechanism}")
    console.section("Network isolation")
    console.print(f"  available={report['network_isolation']['available']}")
    console.section("cgroup v2")
    console.print(f"  available={report['cgroup_v2']['available']} pids={report['cgroup_v2'].get('pids', False)}")
    console.warning(report["warning"])
    return 0


def cmd_runner_profiles(args: argparse.Namespace) -> int:
    console = args.console
    report = probe_execution_capabilities()
    if console.json_mode:
        console.json({"trust_profiles": report["trust_profiles"]})
        return 0
    console.heading("Execution trust profiles")
    for name, item in report["trust_profiles"].items():
        console.print(f"  {name:20} available={item['available']!s:5} {item['boundary']}")
    console.warning("Isolated profiles are blocked, never silently downgraded to host privileges.")
    return 0


def cmd_runner_matrix(args: argparse.Namespace) -> int:
    console = args.console
    matrix = capability_matrix()
    if console.json_mode:
        console.json(matrix.as_dict())
        return 0
    console.heading("Capability matrix")
    console.note(
        "Derived from code registrations and live probes. A skip or an unavailable "
        "boundary is never reported as verified."
    )
    console.table(
        ("Capability", "Status", "Evidence"),
        [(row.capability, row.status, row.evidence) for row in matrix.rows],
    )
    return 0


def _journal_roots(root: Path) -> list[Path]:
    """Every runtime journal directory under ``root`` (bounded walk)."""

    found: list[Path] = []
    if not root.exists():
        return found
    skip = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache"}
    for dirpath, dirnames, _ in os.walk(root):
        dirnames[:] = [name for name in dirnames if name not in skip]
        if Path(dirpath).name == "containers" and (Path(dirpath) / "").exists():
            if any(Path(dirpath).glob("*.json")):
                found.append(Path(dirpath))
        if Path(dirpath).relative_to(root).parts.__len__() >= 5:
            dirnames[:] = []
    return sorted(found)


def cmd_runner_recover(args: argparse.Namespace) -> int:
    console = args.console
    paths = AppPaths.resolve(getattr(args, "home", None))
    root = Path(args.root).expanduser() if getattr(args, "root", None) else paths.home
    tool = shutil.which("podman") or shutil.which("docker")

    def stop_container(entry) -> bool:  # type: ignore[no-untyped-def]
        if tool is None:
            return False
        try:
            result = subprocess.run(
                [tool, "rm", "-f", entry.container_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0

    reports = []
    for journal_root in _journal_roots(root):
        report = reconcile(
            journal_root,
            stop_container=stop_container,
            remove_tree=remove_tree,
            stale_after_seconds=getattr(args, "stale_seconds", None),
            force=bool(getattr(args, "force", False)),
        )
        reports.append({"journal_root": str(journal_root), **report.as_dict()})

    payload = {
        "root": str(root),
        "journal_roots": [item["journal_root"] for item in reports],
        "checked": sum(item["checked"] for item in reports),
        "recovered": sum(item["recovered"] for item in reports),
        "failed": sum(item["failed"] for item in reports),
        "skipped": sum(item["skipped"] for item in reports),
        "reports": reports,
        "oci_client": tool or None,
    }
    if console.json_mode:
        console.json(payload)
        return 0 if payload["failed"] == 0 else 1
    console.heading("Runtime recovery")
    if not reports:
        console.print("No runtime journals were found; nothing to reconcile.")
        return 0
    console.table(
        ("Journal", "Checked", "Recovered", "Failed", "Skipped"),
        [
            (
                item["journal_root"],
                item["checked"],
                item["recovered"],
                item["failed"],
                item["skipped"],
            )
            for item in reports
        ],
    )
    if payload["failed"]:
        console.error(
            "Some runtimes could not be reconciled",
            hint="Inspect the JSON report; an unreachable OCI client leaves containers in place.",
        )
        return 1
    if tool is None and payload["recovered"]:
        console.warning(
            "Task trees were removed, but no OCI client was found to stop containers."
        )
    console.print(
        f"Recovered {payload['recovered']} of {payload['checked']} journalled runtime(s)."
    )
    return 0


__all__ = ["register_runner_commands"]
