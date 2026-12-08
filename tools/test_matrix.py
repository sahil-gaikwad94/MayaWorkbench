#!/usr/bin/env python3
"""Layered test-matrix runner (WP0).

The full suite does not fit in one process on a low-memory host, and a single
truncated run is not a release record. This runner executes the declared layers
as separate pytest processes (one process per test file inside a layer, so a leak
or an OOM cannot take the whole matrix down), writes one JUnit report per file,
and prints a machine-readable summary.

Two rules make the summary honest:

* counts come from the JUnit XML pytest wrote, never from parsing human output;
* a skip is recorded with its reason and is **not** a pass. A skip that no layer
  declared as expected makes the run fail, so "green" cannot hide an unexercised
  capability.

Usage::

    python tools/test_matrix.py --summary-out artifacts/test-matrix.json
    python tools/test_matrix.py --layer exec --verbose
    python tools/test_matrix.py --list

Exit codes: 0 all expected, 1 a failure/error/unexpected skip, 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"

#: Test files that execute a helper *written into the test temp directory* (a
#: fake OCI client, a fake LSP server). A `noexec` shared-memory mount cannot run
#: them, so they use the system temp directory.
#:
#: Everything else — including tests that start a worker process from
#: ``sys.executable`` — runs under the local-memory tmpdir, because the product's
#: own SQLite guard refuses a shared filesystem (this VM's ``/tmp`` is 9p).
_EXEC_FILES = frozenset(
    {
        "test_execution_backends.py",
        "test_container_sessions.py",
        "test_lsp_client.py",
    }
)

#: Skips this matrix expects, by test file. Every other skip fails the run.
EXPECTED_SKIPS: dict[str, int] = {
    # Playwright is not installed in the deterministic environment; the browser
    # render check is a visual smoke test, not a pass. The DOM-free assertions
    # in the same file are authoritative and do run.
    "tests/test_workbench_ui.py": 1,
    # Opt-in harnesses: they always skip without their explicit gate, and a skip
    # licenses no isolation or provider-quality claim.
    "tests/integration/test_container_escape_live.py": 3,
    "tests/integration/test_model_live.py": 3,
}


@dataclass
class FileResult:
    path: str
    layer: str
    tests: int = 0
    passed: int = 0
    failures: int = 0
    errors: int = 0
    skipped: int = 0
    seconds: float = 0.0
    exit_code: int = 0
    skips: list[dict[str, str]] = field(default_factory=list)
    junit: str = ""
    stderr_tail: str = ""

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "layer": self.layer,
            "tests": self.tests,
            "passed": self.passed,
            "failures": self.failures,
            "errors": self.errors,
            "skipped": self.skipped,
            "seconds": round(self.seconds, 3),
            "exit_code": self.exit_code,
            "skips": self.skips,
            "junit": self.junit,
            "stderr_tail": self.stderr_tail,
        }


def _python() -> str:
    return sys.executable


def _tmpdir(preferred: str) -> str:
    """Use the layer's preferred tmpdir when it exists and is usable."""

    candidate = Path(preferred)
    try:
        if candidate.is_dir() and os.access(candidate, os.W_OK):
            return str(candidate)
    except OSError:  # pragma: no cover - unusual mount failure
        pass
    return tempfile.gettempdir()


def _discover() -> list[Path]:
    return sorted(path for path in TESTS.glob("test_*.py") if path.is_file())


def _integration() -> list[Path]:
    directory = TESTS / "integration"
    if not directory.is_dir():
        return []
    return sorted(path for path in directory.glob("test_*.py") if path.is_file())


def _layers() -> dict[str, list[Path]]:
    files = _discover()
    return {
        "core": [path for path in files if path.name not in _EXEC_FILES],
        "exec": [path for path in files if path.name in _EXEC_FILES],
        "integration": _integration(),
    }


def _layers_requested(name: str | None) -> dict[str, list[Path]]:
    layers = _layers()
    if name:
        if name not in layers:
            raise SystemExit(f"unknown layer {name!r}; choose from {', '.join(layers)}")
        return {name: layers[name]}
    return layers


def _parse_junit(path: Path) -> tuple[int, int, int, int, float, list[dict[str, str]]]:
    if not path.exists():
        return 0, 0, 0, 0, 0.0, []
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:  # pragma: no cover - pytest writes valid XML
        return 0, 0, 0, 0, 0.0, []
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    tests = failures = errors = skipped = 0
    seconds = 0.0
    skips: list[dict[str, str]] = []
    for suite in suites:
        tests += int(suite.get("tests", 0) or 0)
        failures += int(suite.get("failures", 0) or 0)
        errors += int(suite.get("errors", 0) or 0)
        skipped += int(suite.get("skipped", 0) or 0)
        seconds += float(suite.get("time", 0) or 0)
        for case in suite.iter("testcase"):
            for item in case.findall("skipped"):
                skips.append(
                    {
                        "test": f"{case.get('classname', '')}::{case.get('name', '')}",
                        "reason": (item.get("message") or item.text or "").strip()[:400],
                    }
                )
    return tests, failures, errors, skipped, seconds, skips


def _run_file(path: Path, layer: str, junit_dir: Path, timeout: int, verbose: bool) -> FileResult:
    relative = path.relative_to(ROOT).as_posix()
    junit = junit_dir / (relative.replace("/", "__").replace(".py", "") + ".xml")
    junit.parent.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ)
    environment["TMPDIR"] = _tmpdir("/tmp" if layer == "exec" else "/dev/shm")
    environment.setdefault("PYTHONPATH", str(ROOT / "src"))
    command = [
        _python(),
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        f"--junitxml={junit}",
        relative,
    ]
    try:
        junit_label = junit.relative_to(ROOT).as_posix()
    except ValueError:  # a caller may put JUnit reports outside the repository
        junit_label = str(junit)
    result = FileResult(path=relative, layer=layer, junit=junit_label)
    if verbose:
        print(f"[{layer}] {relative}", flush=True)
    import subprocess

    try:
        completed = subprocess.run(
            command,
            cwd=str(ROOT),
            env=environment,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        result.exit_code = 124
        result.stderr_tail = f"timed out after {timeout}s"
        return result
    result.exit_code = completed.returncode
    result.stderr_tail = (completed.stderr or "")[-1500:]
    (
        result.tests,
        result.failures,
        result.errors,
        result.skipped,
        result.seconds,
        result.skips,
    ) = _parse_junit(junit)
    result.passed = max(0, result.tests - result.failures - result.errors - result.skipped)
    if verbose and completed.returncode != 0:
        print(completed.stdout[-2000:], file=sys.stderr, flush=True)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--layer", default=None, help="Run one declared layer only")
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="PATH",
        help="Run only these test paths (repeatable; relative to the repository root)",
    )
    parser.add_argument(
        "--shard",
        default=None,
        metavar="I/N",
        help="Run shard I of N (1-based) to keep one process inside a memory budget",
    )
    parser.add_argument("--junit-dir", default="artifacts/junit", help="Where JUnit reports go")
    parser.add_argument("--summary-out", default=None, help="Write the JSON summary here")
    parser.add_argument(
        "--timeout-seconds", type=int, default=900, help="Per test-file timeout (default 900)"
    )
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--list", action="store_true", help="Print the layers and exit")
    parser.add_argument(
        "--no-fail-on-skip",
        action="store_true",
        help="Record unexpected skips without failing (only for diagnostic runs)",
    )
    args = parser.parse_args(argv)

    layers = _layers_requested(args.layer)
    if args.only:
        wanted = {str(Path(item).as_posix()).lstrip("./") for item in args.only}
        filtered: dict[str, list[Path]] = {}
        for name, files in layers.items():
            kept = [path for path in files if path.relative_to(ROOT).as_posix() in wanted]
            if kept:
                filtered[name] = kept
        missing = wanted - {
            path.relative_to(ROOT).as_posix() for files in filtered.values() for path in files
        }
        if missing:
            raise SystemExit("unknown test path(s): " + ", ".join(sorted(missing)))
        layers = filtered
    if args.shard:
        try:
            index_text, count_text = args.shard.split("/", 1)
            index, count = int(index_text), int(count_text)
        except ValueError as exc:
            raise SystemExit(f"--shard must look like 1/2: {exc}") from exc
        if count < 1 or not 1 <= index <= count:
            raise SystemExit("--shard index must be between 1 and N")
        sharded: dict[str, list[Path]] = {}
        position = 0
        for name, files in layers.items():
            kept = []
            for path in files:
                position += 1
                if (position - 1) % count == index - 1:
                    kept.append(path)
            if kept:
                sharded[name] = kept
        layers = sharded
    if args.list:
        for name, files in layers.items():
            print(f"{name}: {len(files)} file(s)")
            for path in files:
                print(f"  {path.relative_to(ROOT).as_posix()}")
        return 0

    junit_dir = (ROOT / args.junit_dir).resolve()
    results: list[FileResult] = []
    for layer, files in layers.items():
        for path in files:
            results.append(_run_file(path, layer, junit_dir, args.timeout_seconds, args.verbose))

    totals = {
        "files": len(results),
        "tests": sum(item.tests for item in results),
        "passed": sum(item.passed for item in results),
        "failures": sum(item.failures for item in results),
        "errors": sum(item.errors for item in results),
        "skipped": sum(item.skipped for item in results),
        "seconds": round(sum(item.seconds for item in results), 3),
    }
    unexpected: list[dict[str, str]] = []
    for item in results:
        expected = EXPECTED_SKIPS.get(item.path, 0)
        if item.skipped > expected:
            unexpected.append(
                {
                    "path": item.path,
                    "expected": str(expected),
                    "observed": str(item.skipped),
                }
            )
    failed_files = [
        item.path
        for item in results
        if item.failures or item.errors or item.exit_code not in (0, 1)
    ]
    ok = not failed_files and (args.no_fail_on_skip or not unexpected)
    summary = {
        "schema": "maya.test-matrix.v1",
        "python": sys.version.split()[0],
        "layers": {name: len(files) for name, files in layers.items()},
        "totals": totals,
        "expected_skips": EXPECTED_SKIPS,
        "unexpected_skips": unexpected,
        "failed_files": failed_files,
        "ok": ok,
        "results": [item.as_dict() for item in results],
    }

    if args.summary_out:
        target = (ROOT / args.summary_out).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
        try:
            summary_label = target.relative_to(ROOT).as_posix()
        except ValueError:
            summary_label = str(target)
        print(f"summary: {summary_label}")
    print(
        f"{totals['files']} files, {totals['tests']} collected, "
        f"{totals['passed']} passed, {totals['failures']} failed, "
        f"{totals['errors']} errors, {totals['skipped']} skipped"
    )
    for item in results:
        for skip in item.skips:
            print(f"  SKIP {item.path} {skip['test']}: {skip['reason'][:160]}")
    if failed_files:
        print("failed files: " + ", ".join(failed_files), file=sys.stderr)
    if unexpected and not args.no_fail_on_skip:
        print(
            "unexpected skips: "
            + ", ".join(f"{item['path']} ({item['observed']}>{item['expected']})" for item in unexpected),
            file=sys.stderr,
        )
    print("RESULT: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
