"""Frozen run-evidence corpus: hashing, drift detection, and honest scoring."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mayaworkbench.cli.main import main
from mayaworkbench.evaluation.corpus import (
    CorpusError,
    RunCorpus,
    build_corpus,
    corpus_errors,
    load_corpus,
    load_judgements,
    save_corpus,
    validate_corpus,
)
from mayaworkbench.evaluation.metrics import (
    TaskOutcome,
    outcome_from_bundle,
    score,
)


def _bundle(
    root: Path,
    name: str,
    decision: str = "ACCEPTED",
    *,
    status: str = "PASSED",
    cost: float | None = 0.25,
    tool_calls: int = 12,
    tokens: int = 5000,
    manifest: bool = False,
) -> Path:
    bundle = root / name
    bundle.mkdir(parents=True)
    details = {"tool_calls": tool_calls, "tokens": tokens}
    if cost is not None:
        details["cost_usd"] = cost
    report = {
        "task_id": name,
        "decision": decision,
        "criteria": [{"id": "AC1", "status": status}],
        "evidence_links": [{"relation": "SUPPORTS"}],
        "run_details": details,
    }
    raw = json.dumps(report, indent=2).encode("utf-8")
    (bundle / "report.json").write_bytes(raw)
    if manifest:
        import hashlib

        (bundle / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "files": [
                        {
                            "name": "report.json",
                            "sha256": hashlib.sha256(raw).hexdigest(),
                            "bytes": len(raw),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
    return bundle


def _judgements(path: Path, rows: dict) -> Path:
    path.write_text(json.dumps({"judgements": rows}), encoding="utf-8")
    return path


def test_corpus_hash_is_stable_across_locations(tmp_path):
    first = tmp_path / "a"
    second = tmp_path / "b"
    for root in (first, second):
        _bundle(root, "task-one")
        _bundle(root, "task-two", "REJECTED")
    labels = {"task-one": {"human_minutes": 20, "human_decision": "ACCEPTED"}}
    one = build_corpus(first, name="alpha", judgements=labels)
    two = build_corpus(second, name="alpha", judgements=labels)
    assert one.corpus_hash == two.corpus_hash
    assert one.resolved_hash() == one.corpus_hash


def test_corpus_detects_evidence_drift(tmp_path):
    bundle = _bundle(tmp_path / "corpus", "task-one")
    corpus = build_corpus(tmp_path / "corpus", name="alpha")
    assert corpus_errors(validate_corpus(corpus, base_dir=tmp_path / "corpus")) == []
    payload = json.loads((bundle / "report.json").read_text(encoding="utf-8"))
    payload["decision"] = "ACCEPTED"
    payload["criteria"] = [{"id": "AC1", "status": "UNVERIFIED"}]
    (bundle / "report.json").write_text(json.dumps(payload), encoding="utf-8")
    errors = corpus_errors(validate_corpus(corpus, base_dir=tmp_path / "corpus"))
    assert errors and "changed after the corpus was frozen" in errors[0].message


def test_corpus_manifest_tamper_is_detected(tmp_path):
    bundle = _bundle(tmp_path / "corpus", "task-one", manifest=True)
    corpus = build_corpus(tmp_path / "corpus", name="alpha")
    payload = json.loads((bundle / "report.json").read_text(encoding="utf-8"))
    payload["decision"] = "REJECTED"
    (bundle / "report.json").write_text(json.dumps(payload), encoding="utf-8")
    issues = validate_corpus(corpus, base_dir=tmp_path / "corpus")
    assert any("does not match its bundle manifest" in issue.message for issue in issues)
    with pytest.raises(CorpusError, match="does not match its bundle manifest"):
        from mayaworkbench.evaluation.corpus import evidence_sha256

        evidence_sha256(bundle)


def test_load_refuses_a_corpus_whose_labels_were_edited(tmp_path):
    _bundle(tmp_path / "corpus", "task-one")
    corpus = build_corpus(tmp_path / "corpus", name="alpha")
    target = save_corpus(corpus, tmp_path / "corpus.json", base_dir=tmp_path / "corpus")
    payload = json.loads(target.read_text(encoding="utf-8"))
    payload["entries"][0]["human_minutes"] = 90
    target.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(CorpusError, match="does not match its own corpus_hash"):
        load_corpus(target)


def test_duplicate_task_ids_are_refused():
    entry = {
        "task_id": "same",
        "bundle": ".",
        "evidence_sha256": "a" * 64,
    }
    with pytest.raises(ValueError, match="duplicate task_id"):
        RunCorpus(name="bad", entries=(entry, entry))


def test_score_reports_intervals_and_per_family_breakdown(tmp_path):
    root = tmp_path / "runs"
    good = outcome_from_bundle(
        _bundle(root, "good"), human_minutes=30, family="bugfix", human_decision="ACCEPTED"
    )
    bad = outcome_from_bundle(
        _bundle(root, "bad", "REJECTED"), human_minutes=10, family="bugfix"
    )
    other = outcome_from_bundle(
        _bundle(root, "other"), human_minutes=20, family="feature", repo="web"
    )
    result = score([good, bad, other])
    assert result["tasks"] == 3 and result["verified"] == 2
    assert result["rate"] == 0.667
    lo, hi = result["rate_ci"]
    assert lo < 0.667 < hi
    assert result["by_family"]["bugfix"]["tasks"] == 2
    assert result["by_family"]["bugfix"]["verified"] == 1
    assert result["by_family"]["feature"]["rate"] == 1.0
    assert result["by_repo"]["web"]["verified"] == 1
    assert result["p90_tool_calls"] is not None


def test_score_separates_human_judgement_from_self_report(tmp_path):
    overstated = outcome_from_bundle(
        _bundle(tmp_path / "r", "overstated"), human_decision="REJECTED", human_minutes=5
    )
    assert overstated.verified is True  # the bundle's own evidence is complete
    assert overstated.human_agreed is False
    result = score([overstated, outcome_from_bundle(_bundle(tmp_path / "r", "unseen"))])
    assert result["human_reviewed"] == 1
    assert result["human_agreement_rate"] == 0.0
    assert result["human_disagreement_rate"] == 1.0
    assert result["verified"] == 2  # self-reported verification stays visible
    assert result["human_disagreement_rate"] == 1.0


def test_score_never_fabricates_a_zero_for_unknowns(tmp_path):
    bare = outcome_from_bundle(_bundle(tmp_path / "r", "bare", cost=None))
    result = score([bare])
    assert result["median_cost_usd"] is None
    assert result["cost_per_verified_task_usd"] is None
    assert result["verified_per_human_hour"] is None
    assert result["human_agreement_rate"] is None
    assert result["insufficient_data"]


def test_empty_corpus_is_honest():
    result = score([])
    assert result["tasks"] == 0
    assert result["rate"] is None  # not 0.0: nothing was measured
    assert result["rate_ci"] == [0.0, 0.0]
    assert result["insufficient_data"] == ["no tasks in the corpus"]


def test_corpus_cli_build_validate_and_score(tmp_path, capsys):
    runs = tmp_path / "runs"
    _bundle(runs, "fix-parser", "ACCEPTED", cost=0.50)
    _bundle(runs, "add-feature", "REJECTED", cost=0.30)
    labels = _judgements(
        tmp_path / "labels.json",
        {
            "fix-parser": {
                "human_minutes": 40,
                "human_decision": "ACCEPTED",
                "family": "bugfix",
                "repo": "core",
            },
            "add-feature": {
                "human_minutes": 20,
                "human_decision": "REJECTED",
                "family": "feature",
                "repo": "core",
            },
        },
    )
    home = tmp_path / "home"
    base = ["--home", str(home), "--json"]
    assert main(base + ["init", "--project", "eval"]) == 0
    capsys.readouterr()

    corpus_path = tmp_path / "corpus.json"
    code = main(
        base
        + [
            "eval",
            "corpus",
            "build",
            str(runs),
            "--out",
            str(corpus_path),
            "--name",
            "alpha-runs",
            "--judgements",
            str(labels),
        ]
    )
    build_payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert build_payload["tasks"] == 2
    assert build_payload["reviewed"] == 2
    assert load_judgements(labels)["fix-parser"]["human_minutes"] == 40

    code = main(base + ["eval", "corpus", "validate", str(corpus_path)])
    validation = json.loads(capsys.readouterr().out)
    assert code == 0 and validation["valid"] is True

    out = tmp_path / "scorecard"
    code = main(
        base + ["eval", "score", "--corpus", str(corpus_path), "--out", str(out)]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["tasks"] == 2 and payload["verified"] == 1
    assert payload["corpus"]["corpus_hash"] == build_payload["corpus_hash"]
    assert payload["by_family"]["bugfix"]["verified"] == 1
    assert payload["human_agreement_rate"] == 1.0
    assert (out / "scorecard.json").is_file()
    assert "verified completion" in (out / "scorecard.md").read_text(encoding="utf-8")


def test_corpus_cli_refuses_a_drifted_bundle(tmp_path, capsys):
    runs = tmp_path / "runs"
    bundle = _bundle(runs, "fix-parser")
    corpus_path = tmp_path / "corpus.json"
    corpus = build_corpus(runs, name="alpha")
    save_corpus(corpus, corpus_path, base_dir=runs)
    payload = json.loads((bundle / "report.json").read_text(encoding="utf-8"))
    payload["criteria"] = [{"id": "AC1", "status": "UNVERIFIED"}]
    (bundle / "report.json").write_text(json.dumps(payload), encoding="utf-8")
    base = ["--home", str(tmp_path / "home"), "--json"]
    assert main(base + ["init", "--project", "eval"]) == 0
    capsys.readouterr()
    code = main(base + ["eval", "score", "--corpus", str(corpus_path)])
    captured = capsys.readouterr()
    assert code == 2
    assert "cannot be scored as frozen" in captured.err


def test_task_outcome_defaults_keep_older_callers_working(tmp_path):
    outcome = outcome_from_bundle(_bundle(tmp_path / "r", "legacy"), human_minutes=60)
    assert outcome.family == "unlabelled"
    assert outcome.human_decision == "NOT_REVIEWED"
    assert isinstance(outcome, TaskOutcome)
