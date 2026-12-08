"""Idempotent runtime cleanup and post-crash reconciliation (WP1).

A capability-probe or task container is created by a worker that can be killed
at any point. Without a durable record, a crash leaves a container and a
sanitized tree behind — and a later task would either reuse stale state or leak
it. This module keeps a small on-disk journal per runtime and reconciles it:

* every provisioned runtime writes ``<runtime_id>.json`` **before** it is used;
* a clean stop removes the entry;
* :func:`reconcile` stops the recorded container and removes the recorded trees,
  then removes the entry — running it twice is safe, and an unreadable entry is
  reported instead of guessed at.

Paths from the journal are only acted on when they resolve under the journal
root, so a tampered or moved journal cannot make cleanup delete an unrelated
directory.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

__all__ = [
    "JournalEntry",
    "RecoveryReport",
    "RuntimeJournal",
    "reconcile",
]

_ID_RE = re.compile(r"^[0-9a-f]{16,64}$")


def _digest(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class JournalEntry:
    """One provisioned runtime that has not yet been confirmed stopped."""

    runtime_id: str
    backend: str
    overlay: str
    snapshot: str | None = None
    container_name: str = ""
    session_container: str = ""
    image: str = ""
    created_at: float = 0.0
    state: str = "provisioned"
    policy_sha256: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "runtime_id": self.runtime_id,
            "backend": self.backend,
            "overlay": self.overlay,
            "snapshot": self.snapshot,
            "container_name": self.container_name,
            "session_container": self.session_container,
            "image": self.image,
            "created_at": self.created_at,
            "state": self.state,
            "policy_sha256": self.policy_sha256,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "JournalEntry":
        runtime_id = str(data["runtime_id"])
        if not _ID_RE.match(runtime_id):
            raise ValueError(f"invalid runtime id {runtime_id!r}")
        overlay = str(data["overlay"])
        if not overlay:
            raise ValueError("the journal entry has no overlay path")
        created = data.get("created_at", 0.0)
        try:
            created_at = float(created)
        except (TypeError, ValueError):
            created_at = 0.0
        snapshot = data.get("snapshot")
        return cls(
            runtime_id=runtime_id,
            backend=str(data.get("backend") or ""),
            overlay=overlay,
            snapshot=str(snapshot) if snapshot else None,
            container_name=str(data.get("container_name") or ""),
            session_container=str(data.get("session_container") or ""),
            image=str(data.get("image") or ""),
            created_at=created_at,
            state=str(data.get("state") or "provisioned"),
            policy_sha256=str(data.get("policy_sha256") or ""),
        )


class RuntimeJournal:
    """A per-runtime journal under one directory (``<run_home>/containers``)."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def path_for(self, runtime_id: str) -> Path:
        if not _ID_RE.match(runtime_id):
            raise ValueError("runtime ids must be lowercase hexadecimal")
        return self.root / f"{runtime_id}.json"

    def record(
        self,
        runtime_id: str,
        *,
        backend: str,
        overlay: Path,
        snapshot: Path | None = None,
        container_name: str = "",
        session_container: str = "",
        image: str = "",
        policy_sha256: str = "",
        created_at: float | None = None,
    ) -> JournalEntry:
        entry = JournalEntry(
            runtime_id=runtime_id,
            backend=backend,
            overlay=str(overlay),
            snapshot=str(snapshot) if snapshot else None,
            container_name=container_name,
            session_container=session_container,
            image=image,
            created_at=time.time() if created_at is None else float(created_at),
            policy_sha256=policy_sha256,
        )
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = self.path_for(runtime_id)
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(entry.as_dict(), sort_keys=True), encoding="utf-8")
        os.replace(temporary, target)
        return entry

    def update(self, runtime_id: str, **fields: Any) -> JournalEntry:
        entry = self.get(runtime_id)
        if entry is None:
            raise FileNotFoundError(f"no journal entry for runtime {runtime_id}")
        data = entry.as_dict()
        data.update(fields)
        updated = JournalEntry.from_dict(data)
        target = self.path_for(runtime_id)
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(updated.as_dict(), sort_keys=True), encoding="utf-8")
        os.replace(temporary, target)
        return updated

    def get(self, runtime_id: str) -> JournalEntry | None:
        try:
            path = self.path_for(runtime_id)
        except ValueError:
            return None
        if not path.exists():
            return None
        try:
            return JournalEntry.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def remove(self, runtime_id: str) -> bool:
        try:
            path = self.path_for(runtime_id)
        except ValueError:
            return False
        try:
            path.unlink()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return True

    def entries(self) -> tuple[list[JournalEntry], list[dict[str, str]]]:
        """Return readable entries and the unreadable ones, with a reason."""

        readable: list[JournalEntry] = []
        unreadable: list[dict[str, str]] = []
        if not self.root.exists():
            return readable, unreadable
        for path in sorted(self.root.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                entry = JournalEntry.from_dict(data)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                unreadable.append({"file": path.name, "reason": f"{type(exc).__name__}: {exc}"})
                continue
            readable.append(entry)
        return readable, unreadable


@dataclass(frozen=True)
class RecoveryReport:
    """Outcome of one reconciliation pass."""

    checked: int
    recovered: int
    failed: int
    skipped: int
    entries: tuple[dict[str, Any], ...]
    unreadable: tuple[dict[str, str], ...]
    detail: str = ""

    @property
    def ok(self) -> bool:
        # An unreadable entry means the cleanup state is unknown, so the pass
        # cannot be called clean even though nothing failed to reconcile.
        return self.failed == 0 and self.skipped == 0 and not self.unreadable

    def as_dict(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "recovered": self.recovered,
            "failed": self.failed,
            "skipped": self.skipped,
            "ok": self.ok,
            "entries": list(self.entries),
            "unreadable": list(self.unreadable),
            "detail": self.detail,
            "report_sha256": _digest(
                {
                    "checked": self.checked,
                    "recovered": self.recovered,
                    "failed": self.failed,
                    "skipped": self.skipped,
                    "entries": list(self.entries),
                    "unreadable": list(self.unreadable),
                }
            ),
        }


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (ValueError, OSError):
        return False
    return True


def reconcile(
    journal_root: Path,
    *,
    stop_container: Callable[[JournalEntry], bool],
    remove_tree: Callable[[Path], None],
    now: float | None = None,
    stale_after_seconds: int | None = None,
    force: bool = False,
) -> RecoveryReport:
    """Stop and remove every journalled runtime; safe to run repeatedly.

    ``stale_after_seconds`` keeps a live worker's fresh runtime untouched unless
    ``force`` is set: cleanup after a crash is the common case, but a concurrent
    worker must not lose its container to another process's reconciliation.
    """

    journal = RuntimeJournal(Path(journal_root))
    entries, unreadable = journal.entries()
    clock = time.time() if now is None else float(now)
    results: list[dict[str, Any]] = []
    recovered = failed = skipped = 0
    for entry in entries:
        overlay = Path(entry.overlay)
        snapshot = Path(entry.snapshot) if entry.snapshot else None
        age = max(0.0, clock - entry.created_at) if entry.created_at else None
        if (
            stale_after_seconds is not None
            and not force
            and age is not None
            and age < stale_after_seconds
        ):
            skipped += 1
            results.append(
                {
                    "runtime_id": entry.runtime_id,
                    "status": "skipped",
                    "detail": f"the runtime is {int(age)}s old and is still considered live",
                }
            )
            continue
        if not _inside(overlay, Path(journal_root)) or (
            snapshot is not None and not _inside(snapshot, Path(journal_root))
        ):
            failed += 1
            results.append(
                {
                    "runtime_id": entry.runtime_id,
                    "status": "failed",
                    "detail": "the journalled path resolves outside the runtime root; "
                    "refusing to delete it",
                }
            )
            continue
        detail: list[str] = []
        entry_failed = False
        if entry.container_name:
            try:
                stopped = bool(stop_container(entry))
            except Exception as exc:  # noqa: BLE001 - reconciliation must continue
                stopped = False
                detail.append(f"container stop raised {type(exc).__name__}: {exc}")
            if not stopped:
                entry_failed = True
                detail.append(f"container {entry.container_name} could not be stopped")
        if not entry_failed:
            for path in (overlay, snapshot):
                if path is None:
                    continue
                try:
                    remove_tree(path)
                except Exception as exc:  # noqa: BLE001
                    entry_failed = True
                    detail.append(
                        f"could not remove {path}: {type(exc).__name__}: {exc}"
                    )
        if not entry_failed:
            # Remove the per-runtime parent directory when the two trees were
            # its only contents. rmdir refuses a non-empty directory, so this
            # can never delete something the journal did not describe.
            for parent in {overlay.parent, snapshot.parent if snapshot else None}:
                if parent is None or not _inside(parent, Path(journal_root)):
                    continue
                try:
                    parent.rmdir()
                except OSError:
                    pass
        if not entry_failed and not journal.remove(entry.runtime_id):
            entry_failed = True
            detail.append("the trees were removed but the journal entry could not be deleted")
        if entry_failed:
            failed += 1
            results.append(
                {
                    "runtime_id": entry.runtime_id,
                    "status": "failed",
                    "detail": "; ".join(detail),
                }
            )
            continue
        recovered += 1
        results.append(
            {
                "runtime_id": entry.runtime_id,
                "status": "recovered",
                "detail": "container stopped and task trees removed",
            }
        )

    checked = len(entries)
    detail_text = (
        "nothing to reconcile; every journalled runtime was already stopped"
        if checked == 0 and not unreadable
        else ""
    )
    return RecoveryReport(
        checked=checked,
        recovered=recovered,
        failed=failed,
        skipped=skipped,
        entries=tuple(results),
        unreadable=tuple(unreadable),
        detail=detail_text,
    )


def new_runtime_id() -> str:
    """A journal-safe runtime id (also used by the container backend)."""

    return uuid.uuid4().hex
