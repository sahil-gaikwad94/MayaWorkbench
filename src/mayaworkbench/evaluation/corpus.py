"""A frozen corpus of real run evidence (Phase 6 measurement half).

The benchmark harness in :mod:`mayaworkbench.evaluation.live` turns a labelled
task corpus into scorecards. This module is the other half: it collects the
evidence bundles that real supervised runs already produce into a **frozen,
hash-pinned corpus**, so the north-star metric can be computed from work a user
actually did instead of from a demo.

Design rules, all enforced here rather than documented:

1. **The corpus is pinned, not listed.** Every entry carries the SHA-256 of the
   canonical JSON of the bundle's ``report.json``. Loading a corpus recomputes
   that hash; a bundle that changed since the corpus was frozen is an error,
   not a silently newer result.
2. **Labels are data, not inference.** The human decision, supervision minutes,
   family and repository come from an explicit judgements file. A bundle with no
   judgement is ``NOT_REVIEWED`` — never assumed accepted.
3. **Paths travel.** Bundle paths are stored relative to the corpus file, so the
   corpus can be shipped with the bundles it scores.
4. **A bundle is self-consistent.** When ``manifest.json`` is present, the
   recorded hash of ``report.json`` must match the file, so editing the report
   after export is detected.

Nothing in this module executes repository code, contacts a network, or reads a
secret.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator

CORPUS_SCHEMA_VERSION = "eval-corpus/1.0"
REPORT_NAME = "report.json"
MANIFEST_NAME = "manifest.json"
HUMAN_DECISIONS = ("ACCEPTED", "REJECTED", "NOT_REVIEWED")
_SEVERITIES = ("error", "warning")


class CorpusError(ValueError):
    """A corpus is malformed, drifting, or not scoreable as written."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )


class CorpusEntry(BaseModel):
    """One scored run: its bundle, its labels and the evidence hash it was frozen at."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: str = Field(min_length=1, max_length=200)
    bundle: str = Field(min_length=1, max_length=1000)
    evidence_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    family: str = Field(default="unlabelled", min_length=1, max_length=120)
    repo: str = Field(default="unlabelled", min_length=1, max_length=300)
    human_minutes: float = Field(default=0.0, ge=0.0)
    human_decision: str = Field(default="NOT_REVIEWED")
    notes: str = Field(default="", max_length=2000)

    @field_validator("human_decision")
    @classmethod
    def _known_decision(cls, value: str) -> str:
        normalised = (value or "NOT_REVIEWED").strip().upper().replace(" ", "_")
        if normalised not in HUMAN_DECISIONS:
            raise ValueError(
                "human_decision must be one of " + ", ".join(HUMAN_DECISIONS)
            )
        return normalised

    def label_payload(self) -> dict[str, Any]:
        """The part of an entry that identifies its label, not its location."""

        return {
            "task_id": self.task_id,
            "family": self.family,
            "repo": self.repo,
            "human_minutes": round(float(self.human_minutes), 4),
            "human_decision": self.human_decision,
            "notes": self.notes,
            "evidence_sha256": self.evidence_sha256,
        }


class RunCorpus(BaseModel):
    """A frozen, content-addressed set of scored runs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = CORPUS_SCHEMA_VERSION
    name: str = Field(min_length=1, max_length=200)
    created_by: str = Field(default="maya eval corpus build", max_length=200)
    entries: tuple[CorpusEntry, ...] = ()
    corpus_hash: str = Field(default="", pattern=r"^[0-9a-f]{0,64}$")

    @field_validator("entries")
    @classmethod
    def _unique_tasks(cls, value: tuple[CorpusEntry, ...]) -> tuple[CorpusEntry, ...]:
        seen: set[str] = set()
        for entry in value:
            if entry.task_id in seen:
                raise ValueError(f"duplicate task_id in corpus: {entry.task_id}")
            seen.add(entry.task_id)
        return tuple(sorted(value, key=lambda item: item.task_id))

    def resolved_hash(self) -> str:
        """Recompute the hash from labels + evidence identifiers."""

        payload = [entry.label_payload() for entry in self.entries]
        return _sha256(_canonical(payload))


def report_payload(directory: str | Path) -> dict[str, Any]:
    """Read a bundle's report, validating JSON and the bundle manifest."""

    root = Path(directory)
    report_path = root / REPORT_NAME
    if not report_path.is_file():
        raise CorpusError(f"{root} has no {REPORT_NAME}; it is not an evidence bundle")
    try:
        raw = report_path.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CorpusError(f"{report_path} is unreadable: {exc}") from exc
    if not isinstance(payload, dict):
        raise CorpusError(f"{report_path} must contain a JSON object")
    manifest_path = root / MANIFEST_NAME
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CorpusError(f"{manifest_path} is unreadable: {exc}") from exc
        entries = manifest.get("files") if isinstance(manifest, dict) else None
        if isinstance(entries, list):
            listed = {
                str(item.get("name")): str(item.get("sha256"))
                for item in entries
                if isinstance(item, dict) and item.get("name")
            }
            recorded = listed.get(REPORT_NAME)
            if recorded is not None and recorded != _sha256(raw):
                raise CorpusError(
                    f"{report_path} does not match its bundle manifest "
                    f"(recorded {recorded[:12]}…, found {_sha256(raw)[:12]}…)"
                )
    return payload


def evidence_sha256(directory: str | Path) -> str:
    """Stable identity of a bundle's scored evidence.

    The canonical JSON of ``report.json`` is used, so reformatting the file does
    not change identity while any change to the decision, criteria, checks or
    run details does.
    """

    return _sha256(_canonical(report_payload(directory)))


def task_id_from_report(payload: Mapping[str, Any], fallback: str) -> str:
    for key in ("task_id", "run_id"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return fallback


def discover_bundles(root: str | Path) -> list[Path]:
    """Find bundle directories under ``root`` (or ``root`` itself), deterministically."""

    base = Path(root)
    if not base.exists():
        raise CorpusError(f"{base} does not exist")
    if (base / REPORT_NAME).is_file():
        return [base]
    found = sorted(
        {path.parent for path in base.rglob(REPORT_NAME) if path.is_file()},
        key=lambda item: item.as_posix(),
    )
    return found


def _judgement_for(
    judgements: Mapping[str, Any], task_id: str
) -> dict[str, Any]:
    raw = judgements.get(task_id) or {}
    if not isinstance(raw, dict):
        raise CorpusError(f"judgement for {task_id!r} must be an object")
    return raw


def build_corpus(
    root: str | Path,
    *,
    name: str,
    judgements: Mapping[str, Any] | None = None,
    created_by: str = "maya eval corpus build",
    default_family: str = "unlabelled",
) -> RunCorpus:
    """Freeze every bundle under ``root`` into a corpus.

    ``judgements`` maps ``task_id`` to ``human_decision``, ``human_minutes``,
    ``family``, ``repo`` and ``notes``. A task without a judgement is recorded
    as ``NOT_REVIEWED`` with zero supervision minutes — never as accepted.
    """

    base = Path(root).expanduser().resolve()
    bundles = discover_bundles(base)
    if not bundles:
        raise CorpusError(f"no {REPORT_NAME} was found under {base}")
    labels = dict(judgements or {})
    entries: list[CorpusEntry] = []
    for bundle in bundles:
        payload = report_payload(bundle)
        task_id = task_id_from_report(payload, bundle.name)
        judgement = _judgement_for(labels, task_id)
        relative = bundle.relative_to(base) if bundle != base else Path(".")
        entries.append(
            CorpusEntry(
                task_id=task_id,
                bundle=relative.as_posix() or ".",
                evidence_sha256=_sha256(_canonical(payload)),
                family=str(judgement.get("family") or default_family),
                repo=str(judgement.get("repo") or "unlabelled"),
                human_minutes=float(judgement.get("human_minutes") or 0.0),
                human_decision=str(judgement.get("human_decision") or "NOT_REVIEWED"),
                notes=str(judgement.get("notes") or ""),
            )
        )
    corpus = RunCorpus(name=name, created_by=created_by, entries=tuple(entries))
    return corpus.model_copy(update={"corpus_hash": corpus.resolved_hash()})


@dataclass(frozen=True)
class CorpusIssue:
    task_id: str
    severity: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {
            "task_id": self.task_id,
            "severity": self.severity,
            "message": self.message,
        }


def validate_corpus(
    corpus: RunCorpus, *, base_dir: str | Path | None = None
) -> list[CorpusIssue]:
    """Check a corpus against the bundles it names, without mutating anything."""

    issues: list[CorpusIssue] = []
    base = Path(base_dir).expanduser().resolve() if base_dir is not None else None
    if not corpus.entries:
        issues.append(CorpusIssue("*", "error", "the corpus has no entries"))
    if corpus.schema_version != CORPUS_SCHEMA_VERSION:
        issues.append(
            CorpusIssue(
                "*",
                "error",
                f"schema_version {corpus.schema_version!r} is not {CORPUS_SCHEMA_VERSION!r}",
            )
        )
    for entry in corpus.entries:
        bundle = Path(entry.bundle)
        if not bundle.is_absolute() and base is not None:
            bundle = base / bundle
        if entry.bundle in ("", ".") and base is None:
            issues.append(
                CorpusIssue(
                    entry.task_id,
                    "error",
                    "the entry names the corpus directory itself; pass the corpus "
                    "file so relative bundle paths can be resolved",
                )
            )
            continue
        try:
            actual = evidence_sha256(bundle)
        except CorpusError as exc:
            issues.append(CorpusIssue(entry.task_id, "error", str(exc)))
            continue
        if actual != entry.evidence_sha256:
            issues.append(
                CorpusIssue(
                    entry.task_id,
                    "error",
                    "the bundle changed after the corpus was frozen "
                    f"(expected {entry.evidence_sha256[:12]}…, found {actual[:12]}…)",
                )
            )
        if entry.human_decision == "NOT_REVIEWED":
            issues.append(
                CorpusIssue(
                    entry.task_id,
                    "warning",
                    "no human judgement was recorded; the task is counted on the "
                    "agent's own evidence only",
                )
            )
    if corpus.corpus_hash and corpus.resolved_hash() != corpus.corpus_hash:
        issues.append(
            CorpusIssue(
                "*",
                "error",
                "corpus_hash does not match the entries; labels or evidence changed "
                "after the corpus was frozen",
            )
        )
    return issues


def corpus_errors(issues: Iterable[CorpusIssue]) -> list[CorpusIssue]:
    return [issue for issue in issues if issue.severity == "error"]


def load_corpus(path: str | Path) -> RunCorpus:
    """Load a corpus file; paths in it resolve relative to the file."""

    target = Path(path).expanduser().resolve()
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CorpusError(f"cannot read corpus {target}: {exc}") from exc
    try:
        corpus = RunCorpus.model_validate(payload)
    except ValueError as exc:  # pydantic ValidationError is a ValueError
        raise CorpusError(f"corpus {target} is invalid: {exc}") from exc
    if corpus.schema_version != CORPUS_SCHEMA_VERSION:
        raise CorpusError(
            f"corpus {target} uses schema {corpus.schema_version!r}, "
            f"expected {CORPUS_SCHEMA_VERSION!r}"
        )
    if not corpus.corpus_hash:
        raise CorpusError(
            f"corpus {target} has no corpus_hash; rebuild it with "
            "`maya eval corpus build`"
        )
    if corpus.resolved_hash() != corpus.corpus_hash:
        raise CorpusError(
            f"corpus {target} does not match its own corpus_hash; the file was edited "
            "after it was frozen"
        )
    return corpus


def save_corpus(corpus: RunCorpus, path: str | Path, *, base_dir: str | Path) -> Path:
    """Write a corpus, rebasing bundle paths relative to the output file."""

    target = Path(path).expanduser().resolve()
    base = Path(base_dir).expanduser().resolve()
    rebased: list[CorpusEntry] = []
    for entry in corpus.entries:
        bundle = Path(entry.bundle)
        absolute = bundle if bundle.is_absolute() else (base / bundle)
        relative = Path(os.path.relpath(absolute.resolve(), target.parent))
        rebased.append(entry.model_copy(update={"bundle": relative.as_posix()}))
    frozen = RunCorpus(
        name=corpus.name,
        created_by=corpus.created_by,
        entries=tuple(rebased),
    ).model_copy(update={"corpus_hash": ""})
    frozen = frozen.model_copy(update={"corpus_hash": frozen.resolved_hash()})
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(frozen.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return target


def load_judgements(path: str | Path) -> dict[str, Any]:
    """Read a judgements file: either ``{task_id: {...}}`` or ``{"judgements": {...}}``."""

    target = Path(path).expanduser().resolve()
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CorpusError(f"cannot read judgements {target}: {exc}") from exc
    if not isinstance(payload, dict):
        raise CorpusError(f"judgements {target} must be a JSON object")
    rows = payload.get("judgements") if "judgements" in payload else payload
    if not isinstance(rows, dict):
        raise CorpusError(f"judgements {target} must map task ids to objects")
    return {str(key): value for key, value in rows.items()}


__all__ = [
    "CORPUS_SCHEMA_VERSION",
    "HUMAN_DECISIONS",
    "CorpusEntry",
    "CorpusError",
    "CorpusIssue",
    "RunCorpus",
    "build_corpus",
    "corpus_errors",
    "discover_bundles",
    "evidence_sha256",
    "load_corpus",
    "load_judgements",
    "report_payload",
    "save_corpus",
    "validate_corpus",
]
