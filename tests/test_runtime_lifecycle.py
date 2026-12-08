"""WP1: resource contracts, images, services, recovery and runtime attestation.

These tests exercise the lifecycle modules directly. Where a real kernel or OCI
client is required they use a documented stand-in and assert only what the
module itself derived — never that a container ran.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mayaworkbench.errors import PolicyError, RuntimeUnavailable
from mayaworkbench.workspace import capabilities as capabilities_module
from mayaworkbench.workspace.attestation import (
    RuntimeEvidenceError,
    load_signing_key,
    runtime_fingerprint,
    sign_runtime_evidence,
    verify_runtime_evidence,
)
from mayaworkbench.workspace.capabilities import (
    CAPABILITY_STATUSES,
    capability_matrix,
    capability_source_exists,
)
from mayaworkbench.workspace.images import (
    ImageManifest,
    ImageManifestError,
    build_argv,
    inspect_image,
    manifest_cache_key,
    require_isolated_builder,
)
from mayaworkbench.workspace.recovery import RuntimeJournal, reconcile
from mayaworkbench.workspace.resource_limits import (
    ENFORCED,
    NOT_APPLIED,
    UNSUPPORTED,
    ResourceContract,
    aggregate,
    compare_limit,
)
from mayaworkbench.workspace.runner import CommandPolicy
from mayaworkbench.workspace.services import ServiceContract, ServiceManager

_DIGEST = "sha256:" + "b" * 64


def _policy(**overrides) -> CommandPolicy:
    values = dict(
        profile="CPU_SMOKE",
        trust_profile="LOCAL_TRUSTED",
        network_policy="DENY_BY_DEFAULT",
        dependency_policy="DENY",
        max_processes=8,
        memory_limit_mb=512,
        max_file_size_mb=1,
        max_open_files=64,
        cpu_time_seconds=2,
        cpu_quota=1.0,
        max_runtime_seconds=300,
    )
    values.update(overrides)
    return CommandPolicy(**values)


# --------------------------------------------------------------- resource limits
def test_contract_is_built_from_the_same_policy_the_runner_applies():
    contract = ResourceContract.from_policy(_policy())
    names = [request.name for request in contract.requests]
    assert names == [
        "wall_time",
        "process_count",
        "memory",
        "cpu_quota",
        "cpu_time",
        "file_size",
        "open_files",
    ]
    assert contract.request("memory").requested == str(512 * 1024 * 1024)
    assert contract.request("cpu_quota").requested == "100000 100000"
    # The digest changes when any requested budget changes.
    tighter = ResourceContract.from_policy(_policy(max_processes=4))
    assert tighter.sha256() != contract.sha256()


def test_contract_evaluation_is_derived_from_readbacks_not_the_request():
    contract = ResourceContract.from_policy(_policy())
    observed = {
        "pids_max": "8",
        "memory_max": str(512 * 1024 * 1024),
        "cpu_max": "100000 100000",
        "rlimit_cpu": [2, 2],
        "rlimit_fsize": [1024 * 1024, 1024 * 1024],
        "rlimit_nofile": [64, 64],
    }
    results = contract.evaluate(observed)
    assert all(item.status == ENFORCED for item in results.values()), results
    assert aggregate(results) == "all_enforced"

    wrong = dict(observed)
    wrong["pids_max"] = "max"
    wrong["memory_max"] = str(1024 * 1024 * 1024)
    results = contract.evaluate(wrong)
    assert results["process_count"].status == UNSUPPORTED
    assert results["memory"].status == NOT_APPLIED
    assert aggregate(results) == "partially_enforced"


def test_a_missing_or_contradictory_readback_is_never_enforced():
    assert compare_limit("pids", 8, None, "cgroup").status == UNSUPPORTED
    assert compare_limit("pids", 8, "max", "cgroup").status == UNSUPPORTED
    assert compare_limit("fsize", 10, [5, 10], "rlimit", kind="rlimit").status == NOT_APPLIED
    assert compare_limit("cpu", "200000 100000", "100000 100000", "cgroup", kind="ratio").status == NOT_APPLIED
    summary = ResourceContract.from_policy(_policy()).summary({})
    assert summary["aggregate"] == "not_probed"


# ----------------------------------------------------------------------- images
def test_image_manifest_requires_a_digest_and_a_platform():
    with pytest.raises(ImageManifestError):
        ImageManifest(reference="python:3.12-slim", digest="latest", platform="linux/amd64", runtime="python")
    with pytest.raises(ImageManifestError):
        ImageManifest(reference="python", digest=_DIGEST, platform="amd64", runtime="python")
    manifest = ImageManifest(
        reference="python",
        digest=_DIGEST,
        platform="linux/amd64",
        runtime="python-3.12",
        lockfile_hashes={"uv.lock": _DIGEST},
        install_commands=(("pip", "install", "-r", "requirements.txt"),),
    )
    assert manifest.digest_reference == f"python@{_DIGEST}"
    assert manifest_cache_key(manifest) == manifest_cache_key(
        ImageManifest.from_dict(json.loads(json.dumps(manifest.as_dict())))
    )
    rebuilt = ImageManifest.from_dict(manifest.as_dict())
    assert manifest_cache_key(rebuilt) == manifest_cache_key(manifest)


def test_image_build_is_refused_outside_an_isolated_profile():
    manifest = ImageManifest("python", _DIGEST, "linux/amd64", "python-3.12")
    with pytest.raises(PolicyError):
        require_isolated_builder("LOCAL_TRUSTED")
    with pytest.raises(PolicyError):
        build_argv(manifest, context=".", tag="maya:test", trust_profile="LOCAL_TRUSTED")
    argv = build_argv(manifest, context=".", tag="maya:test")
    assert argv[0:2] == ["podman", "build"]
    assert "--pull=never" in argv
    assert argv[argv.index("--platform") + 1] == "linux/amd64"
    joined = " ".join(argv)
    assert manifest_cache_key(manifest) in joined


class _InspectRunner:
    def __init__(self, payload: str, exit_code: int = 0):
        self.payload = payload
        self.exit_code = exit_code
        self.calls: list[list[str]] = []

    def run(self, argv, *, timeout_seconds: int):
        self.calls.append(argv)

        class Result:
            pass

        result = Result()
        result.exit_code = self.exit_code
        result.stdout = self.payload
        result.stderr = "" if self.exit_code == 0 else self.payload
        return result


def test_image_inspection_reports_what_the_client_returned():
    payload = json.dumps([{"Digest": _DIGEST, "Os": "linux", "Architecture": "amd64", "Size": 42}])
    inspection = inspect_image(_InspectRunner(payload), "python:3.12-slim")
    assert inspection.present is True
    assert inspection.digest == _DIGEST
    assert inspection.platform == "linux/amd64"
    assert inspection.size_bytes == 42

    missing = inspect_image(_InspectRunner("no such image", exit_code=125), "python:3.12-slim")
    assert missing.present is False
    assert "no such image" in missing.reason

    broken = inspect_image(_InspectRunner("<html>"), "python:3.12-slim")
    assert broken.present is False
    assert "JSON" in broken.reason


# --------------------------------------------------------------------- services
class _Process:
    def __init__(self, behaviour: str):
        self.pid = 4242
        self.behaviour = behaviour
        self.stopped = False

    def output(self) -> str:
        return "service log line\n"

    def stop(self) -> bool:
        self.stopped = True
        return True


class _ServiceRuntime:
    trust_profile = "ROOTLESS_CONTAINER"

    def __init__(self, healthy_after: int = 0):
        self.healthy_after = healthy_after
        self.probes = 0
        self.spawned: list[_Process] = []

    def spawn(self, argv, *, name):
        process = _Process("ok")
        self.spawned.append(process)
        return process

    def exec(self, argv, *, timeout_seconds: int):
        self.probes += 1

        class Result:
            pass

        result = Result()
        result.exit_code = 0 if self.probes > self.healthy_after else 1
        return result


def test_services_are_refused_on_the_host_profile():
    runtime = _ServiceRuntime()
    runtime.trust_profile = "LOCAL_TRUSTED"
    manager = ServiceManager(runtime, [ServiceContract("db", ("postgres",))])
    with pytest.raises(PolicyError):
        manager.start_all()


def test_service_startup_requires_a_healthy_probe_and_stops_on_exit():
    runtime = _ServiceRuntime(healthy_after=1)
    contract = ServiceContract(
        "api", ("python", "app.py"), health_argv=("python", "-c", "import app"), startup_timeout_seconds=5
    )
    with ServiceManager(runtime, [contract], sleep=lambda _s: None) as manager:
        states = manager.states
        assert states["api"].status == "RUNNING"
        assert states["api"].healthy is True
        assert states["api"].log_sha256
        manager.require_ready()
    assert runtime.spawned[0].stopped is True


def test_a_required_service_that_never_becomes_healthy_blocks_the_task():
    runtime = _ServiceRuntime(healthy_after=10_000)
    manager = ServiceManager(
        runtime,
        [ServiceContract("db", ("postgres",), health_argv=("pg_isready",), startup_timeout_seconds=1)],
        sleep=lambda _s: None,
        clock=_FakeClock(),
    )
    states = manager.start_all()
    assert states["db"].status == "FAILED"
    assert runtime.spawned[0].stopped is True
    with pytest.raises(RuntimeUnavailable):
        manager.require_ready()
    # Repeated cleanup is safe.
    assert manager.stop_all() == {}


class _FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 0.6
        return self.now


def test_a_runtime_without_persistent_processes_reports_unsupported():
    class NoSpawn:
        trust_profile = "ROOTLESS_CONTAINER"

        def exec(self, argv, *, timeout_seconds: int):  # pragma: no cover - unused
            raise AssertionError("no service should be started")

    manager = ServiceManager(NoSpawn(), [ServiceContract("db", ("postgres",))])
    states = manager.start_all()
    assert states["db"].status == "UNSUPPORTED"
    assert manager.ready is False


# --------------------------------------------------------------------- recovery
def _entry(root: Path, runtime_id: str = "a" * 32, **overrides):
    overlay = root / runtime_id / "work"
    snapshot = root / runtime_id / "source"
    overlay.mkdir(parents=True, exist_ok=True)
    snapshot.mkdir(parents=True, exist_ok=True)
    (overlay / "app.py").write_text("print(1)\n", encoding="utf-8")
    journal = RuntimeJournal(root)
    journal.record(
        runtime_id,
        backend="rootless-container",
        overlay=overlay,
        snapshot=snapshot,
        container_name="maya-test",
        **overrides,
    )
    return journal, overlay, snapshot


def test_reconciliation_stops_containers_removes_trees_and_is_idempotent(tmp_path):
    journal, overlay, snapshot = _entry(tmp_path / "containers")
    stopped: list[str] = []

    def remove_tree(path: Path) -> None:
        if path.exists():
            import shutil

            shutil.rmtree(path)

    report = reconcile(
        journal.root,
        stop_container=lambda entry: stopped.append(entry.container_name) or True,
        remove_tree=remove_tree,
    )
    assert report.ok is True
    assert report.checked == 1 and report.recovered == 1
    assert stopped == ["maya-test"]
    assert not overlay.exists() and not snapshot.exists()
    assert journal.entries()[0] == []

    again = reconcile(
        journal.root, stop_container=lambda entry: True, remove_tree=remove_tree
    )
    assert again.checked == 0 and again.detail.startswith("nothing to reconcile")


def test_reconciliation_refuses_paths_outside_its_root(tmp_path):
    journal_root = tmp_path / "containers"
    journal = RuntimeJournal(journal_root)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep\n", encoding="utf-8")
    journal_root.mkdir(parents=True)
    (journal_root / ("c" * 32 + ".json")).write_text(
        json.dumps(
            {
                "runtime_id": "c" * 32,
                "backend": "rootless-container",
                "overlay": str(outside),
                "container_name": "",
            }
        ),
        encoding="utf-8",
    )
    report = reconcile(journal_root, stop_container=lambda entry: True, remove_tree=lambda path: None)
    assert report.ok is False
    assert "outside the runtime root" in report.entries[0]["detail"]
    assert (outside / "keep.txt").exists()


def test_a_fresh_runtime_is_skipped_unless_reconciliation_is_forced(tmp_path):
    journal, overlay, _snapshot = _entry(tmp_path / "containers")
    report = reconcile(
        journal.root,
        stop_container=lambda entry: True,
        remove_tree=lambda path: None,
        stale_after_seconds=3600,
    )
    assert report.checked == 1 and report.skipped == 1
    assert overlay.exists()
    forced = reconcile(
        journal.root,
        stop_container=lambda entry: True,
        remove_tree=lambda path: None,
        stale_after_seconds=3600,
        force=True,
    )
    assert forced.recovered == 1


def test_an_unreadable_journal_entry_is_reported_not_guessed(tmp_path):
    root = tmp_path / "containers"
    root.mkdir()
    (root / "broken.json").write_text("{not json", encoding="utf-8")
    report = reconcile(root, stop_container=lambda entry: True, remove_tree=lambda path: None)
    assert report.ok is False
    assert report.skipped == 0
    assert report.unreadable and "broken.json" in report.unreadable[0]["file"]


# ------------------------------------------------------------------ attestation
def _evidence() -> dict:
    return {
        "probe_status": "passed",
        "tool": "/usr/bin/podman",
        "image": "python:3.12-slim",
        "mount_policy_sha256": "a" * 64,
        "sanitize_policy_sha256": "b" * 64,
        "limit_contract_sha256": "c" * 64,
        "uid": 1000,
        "limits": {
            "process_count": {"status": "enforced", "observed": "8"},
            "memory": {"status": "enforced", "observed": "536870912"},
        },
        "cleanup": "passed",
    }


def test_runtime_evidence_signs_verifies_and_detects_staleness():
    key = "unit-test-signing-key-1234567890"
    captured = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    record = sign_runtime_evidence(_evidence(), key, captured_at=captured, ttl_seconds=600)
    assert record.level == "SIGNED_BY_USER"
    ok, reasons = verify_runtime_evidence(
        record, key, now=captured + timedelta(minutes=1)
    )
    assert ok is True, reasons

    ok, reasons = verify_runtime_evidence(record, "wrong-key-but-long-enough-0000")
    assert ok is False and any("signature" in reason for reason in reasons)

    tampered = record.as_dict()
    tampered["evidence"]["image"] = "attacker/image"
    ok, reasons = verify_runtime_evidence(tampered, key, now=captured)
    assert ok is False
    assert any("fingerprint" in reason or "modified" in reason for reason in reasons)

    expired, reasons = verify_runtime_evidence(
        record, key, now=captured + timedelta(hours=2)
    )
    assert expired is False and any("expired" in reason for reason in reasons)

    changed = verify_runtime_evidence(
        record,
        key,
        now=captured + timedelta(minutes=1),
        expected_fingerprint=runtime_fingerprint({**_evidence(), "image": "other:1"}),
    )
    assert changed[0] is False and any("stale" in reason for reason in changed[1])


def test_unsigned_runtime_evidence_is_readable_but_not_verified():
    record = sign_runtime_evidence(_evidence(), None)
    assert record.level == "UNATTESTED" and record.hmac == ""
    ok, reasons = verify_runtime_evidence(record, None)
    assert ok is False and any("UNATTESTED" in reason for reason in reasons)


def test_signing_key_is_read_from_the_environment_and_short_keys_are_refused():
    assert load_signing_key({"MAYA_SIGNING_KEY": "x" * 32}) == "x" * 32
    assert load_signing_key({}) is None
    with pytest.raises(RuntimeEvidenceError):
        load_signing_key({"MAYA_SIGNING_KEY": "short"})


# --------------------------------------------------------------- capability matrix
def test_capability_matrix_rows_point_at_real_sources_and_tests():
    matrix = capability_matrix()
    assert matrix.rows
    for row in matrix.rows:
        assert row.status in CAPABILITY_STATUSES
        assert capability_source_exists(row.source), row.source
        assert row.tests, row.capability
        for test in row.tests:
            assert capability_source_exists(test), test


def test_capability_matrix_status_follows_the_probe_not_a_stored_string(monkeypatch):
    base = {
        "trust_profiles": {},
        "limits": {},
        "execution_backends": {
            "trusted-local": {"available": True, "boundary": "host"},
            "rootless-container": {"available": False, "reasons": ["no OCI runtime"]},
        },
    }

    class _Report:
        def __init__(self, payload):
            self.payload = payload

        def as_dict(self):
            return self.payload

    monkeypatch.setattr(
        capabilities_module,
        "probe_execution_capability_report",
        lambda: _Report(base),
    )
    rows = {row.capability: row for row in capability_matrix().rows}
    assert rows["execution.backend.rootless-container"].status == "SHIPPED_UNVERIFIED"

    available = json.loads(json.dumps(base))
    available["execution_backends"]["rootless-container"] = {
        "available": True,
        "reasons": [],
    }
    monkeypatch.setattr(
        capabilities_module,
        "probe_execution_capability_report",
        lambda: _Report(available),
    )
    rows = {row.capability: row for row in capability_matrix().rows}
    assert rows["execution.backend.rootless-container"].status == "LIVE_VERIFIED"


def test_capability_matrix_names_only_registered_research_providers():
    rows = {row.capability: row for row in capability_matrix().rows}
    evidence = rows["research.discovery"].evidence
    # Generated from the module's SearchProvider registrations, so it cannot
    # advertise a provider this build does not have.
    assert "registered search providers:" in evidence
    from mayaworkbench.research import discovery as discovery_module

    for name in ("openalex", "arxiv"):
        if not any(
            getattr(value, "name", "") == name
            for value in vars(discovery_module).values()
            if isinstance(value, type)
        ):
            assert name not in evidence
