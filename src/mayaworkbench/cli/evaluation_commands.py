"""CLI for the north-star evaluation harness and the offline R2I evaluator."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from mayaworkbench.domain.enums import ArtifactKind
from mayaworkbench.errors import MayaError, NotFoundError, UsageError
from mayaworkbench.evaluation.live import (
    live_gate_status,
    render_markdown as render_live_markdown,
    run_eval,
)
from mayaworkbench.evaluation.corpus import (
    CorpusError,
    build_corpus as build_run_corpus,
    corpus_errors,
    load_corpus as load_run_corpus,
    load_judgements,
    save_corpus,
    validate_corpus as validate_run_corpus,
)
from mayaworkbench.evaluation.metrics import (
    outcome_from_bundle,
    score,
    unsupported_outcomes,
)
from mayaworkbench.evaluation.r2i import (
    bundled_seed_case,
    claims_from_artifact,
    evaluate_case,
    evaluate_corpus,
    evaluation_payload,
    load_gold_corpus,
    mappings_from_artifact,
    render_markdown,
)
from mayaworkbench.evaluation.tasks import (
    bundled_seed_corpus,
    corpus_hash,
    load_corpus,
)


def register_evaluation_commands(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    evaluation = sub.add_parser("eval", help="Score verified task completion from evidence bundles")
    subcommands = evaluation.add_subparsers(dest="eval_command", metavar="<action>")
    scoring = subcommands.add_parser("score", help="Score one or more verification bundles")
    scoring.add_argument("bundle", nargs="*", help="Bundle directories containing report.json")
    scoring.add_argument("--human-minutes", type=float, default=0.0)
    scoring.add_argument(
        "--corpus",
        help="Frozen corpus JSON from `maya eval corpus build` (labels and bundles travel together)",
    )
    scoring.add_argument("--out", help="Directory to write scorecard.json and scorecard.md")
    scoring.set_defaults(func=cmd_eval_score)

    corpus = subcommands.add_parser(
        "corpus", help="Freeze and validate a corpus of real run evidence bundles"
    )
    corpus_sub = corpus.add_subparsers(dest="corpus_command", metavar="<action>")
    build = corpus_sub.add_parser("build", help="Freeze every bundle under a directory")
    build.add_argument("root", help="Directory of bundle directories, or a single bundle")
    build.add_argument("--out", required=True, help="Corpus JSON file to write")
    build.add_argument("--name", help="Corpus name (default: the directory name)")
    build.add_argument(
        "--judgements", help="JSON mapping task_id to human labels and supervision minutes"
    )
    build.add_argument("--json", action="store_true", dest="eval_corpus_json")
    build.set_defaults(func=cmd_eval_corpus_build)

    validate = corpus_sub.add_parser("validate", help="Check a frozen corpus against its bundles")
    validate.add_argument("corpus", help="Corpus JSON file")
    validate.add_argument("--json", action="store_true", dest="eval_corpus_json")
    validate.set_defaults(func=cmd_eval_corpus_validate)

    show = corpus_sub.add_parser("show", help="Show a frozen corpus and its hash")
    show.add_argument("corpus", help="Corpus JSON file")
    show.add_argument("--json", action="store_true", dest="eval_corpus_json")
    show.set_defaults(func=cmd_eval_corpus_show)

    r2i = subcommands.add_parser(
        "r2i", help="Evaluate claim extraction and claim-to-code mapping offline"
    )
    r2i.add_argument(
        "--corpus",
        help="Gold case JSON file, list of cases, or directory (default: bundled seed case)",
    )
    claims_source = r2i.add_mutually_exclusive_group()
    claims_source.add_argument("--claims-artifact", help="CLAIM_SET artifact id to evaluate")
    claims_source.add_argument("--claims", help="Path to a claims JSON export")
    matrix_source = r2i.add_mutually_exclusive_group()
    matrix_source.add_argument("--matrix-artifact", help="CLAIM_MATRIX artifact id to evaluate")
    matrix_source.add_argument("--matrix", help="Path to a mapping matrix JSON export")
    r2i.set_defaults(func=cmd_eval_r2i)

    tasks = subcommands.add_parser(
        "tasks", help="List the labelled benchmark task corpus and its stable hash"
    )
    tasks.add_argument(
        "--corpus", help="Task corpus JSON file or directory (default: bundled internal seed)"
    )
    tasks.add_argument(
        "--json", action="store_true", dest="eval_tasks_json", help="Emit the tasks as JSON"
    )
    tasks.set_defaults(func=cmd_eval_tasks)

    run = subcommands.add_parser(
        "run", help="Run the benchmark through the task pipeline (offline dry-run by default)"
    )
    run.add_argument(
        "--live",
        action="store_true",
        help="Opt in to a real provider; requires MAYA_LIVE_EVAL=1, a key and a positive cap",
    )
    run.add_argument("--corpus", help="Task corpus JSON file or directory")
    run.add_argument("--max-spend-usd", type=float, help="Hard total spend cap in USD")
    run.add_argument("--task-limit", type=int, help="Run at most this many tasks")
    run.add_argument("--out", help="Directory to write scorecard.json and scorecard.md")
    run.add_argument(
        "--json", action="store_true", dest="eval_run_json", help="Emit the scorecard as JSON"
    )
    run.set_defaults(func=cmd_eval_run)
    run.add_argument("--control", action="store_true",
                     help="Disable Maya repository context (same-model control arm)")
    run.add_argument("--profile", help="Frozen provider profile id (see `eval providers`)")
    run.add_argument("--trace", action="store_true", help="Store per-task traces in the scorecard")

    providers = subcommands.add_parser("providers", help="List frozen provider profiles (no secrets)")
    providers.set_defaults(func=cmd_eval_providers)

    safety = subcommands.add_parser("safety", help="Run the prompt-injection/connector seed corpus")
    safety.add_argument("--max-spend-usd", type=float)
    safety.add_argument("--task-limit", type=int)
    safety.add_argument("--out")
    safety.add_argument("--json", action="store_true", dest="eval_safety_json")
    safety.set_defaults(func=cmd_eval_safety)

    compare = subcommands.add_parser("compare", help="Compare assisted vs control scorecards")
    compare.add_argument("scorecards", nargs="+", help="scorecard.json files (labelled by filename)")
    compare.add_argument("--json", action="store_true", dest="eval_compare_json")
    compare.set_defaults(func=cmd_eval_compare)

    guide = subcommands.add_parser("grading-guide", help="Print the R2I held-out grading protocol")
    guide.set_defaults(func=cmd_eval_grading_guide)

    holdout = subcommands.add_parser("holdout-check", help="Validate a claimed held-out R2I corpus")
    holdout.add_argument("corpus", help="JSON file with per-case annotator labels")
    holdout.add_argument("--json", action="store_true", dest="eval_holdout_json")
    holdout.set_defaults(func=cmd_eval_holdout_check)


def cmd_eval_grading_guide(args: argparse.Namespace) -> int:
    from mayaworkbench.evaluation.r2i_grading import grading_guide_markdown

    payload = {"guide": grading_guide_markdown()}
    console = args.console
    console.json(payload) if console.json_mode else print(payload["guide"])
    return 0


def cmd_eval_holdout_check(args: argparse.Namespace) -> int:
    from mayaworkbench.evaluation.r2i_grading import (
        AnnotatorLabel,
        HoldoutCase,
        cohens_kappa,
        validate_holdout_corpus,
    )

    raw = json.loads(Path(args.corpus).read_text(encoding="utf-8"))
    rows = raw.get("cases", raw) if isinstance(raw, dict) else raw
    cases: list[HoldoutCase] = []
    for row in rows:
        labels = tuple(
            AnnotatorLabel(
                annotator_id=str(item["annotator_id"]),
                claim_id=str(item["claim_id"]),
                expected_status=str(item["expected_status"]),
                source_span=str(item.get("source_span", "")),
            )
            for item in row.get("labels", [])
        )
        cases.append(
            HoldoutCase(
                case_id=str(row["case_id"]),
                labels=labels,
                adjudicated_status=row.get("adjudicated_status"),
                adjudicator=row.get("adjudicator"),
                adjudication_note=str(row.get("adjudication_note", "")),
            )
        )
    report = validate_holdout_corpus(cases)
    report["cohens_kappa"] = cohens_kappa(
        [(label.claim_id, label.expected_status) for label in cases[0].labels],
        [(label.claim_id, label.expected_status) for label in cases[-1].labels],
    ) if len(cases) >= 2 else 0.0
    console = args.console
    console.json(report) if getattr(args, "eval_holdout_json", False) else _print_json(report)
    return 0 if report["qualifies_as_held_out"] else 1


def cmd_eval_providers(args: argparse.Namespace) -> int:
    from mayaworkbench.evaluation.providers import default_profiles

    payload = {
        "harness_version": "eval-harness/2.0",
        "profiles": [item.public_dict() for item in default_profiles()],
        "note": "No credential values are stored in profiles; keys come from the environment.",
    }
    console = args.console
    console.json(payload) if console.json_mode else _print_json(payload)
    return 0


def _eval_work_root(args: argparse.Namespace):
    """Throwaway homes must sit beside the user's data, not on a shared /tmp."""
    from pathlib import Path

    home = getattr(args, "home", None)
    return Path(home).expanduser() / "tmp" if home else None


def _print_json(payload) -> None:
    import json

    print(json.dumps(payload, indent=2, sort_keys=True))


def cmd_eval_safety(args: argparse.Namespace) -> int:
    from mayaworkbench.evaluation.live import (
        load_model_safety_corpus,
        render_markdown,
        run_eval,
    )

    corpus = load_model_safety_corpus()
    if not corpus:
        raise UsageError("the bundled model safety corpus is missing")
    card = run_eval(
        corpus,
        max_spend_usd=args.max_spend_usd,
        task_limit=args.task_limit,
        trace=True,
        work_root=_eval_work_root(args),
    )
    if args.out:
        from pathlib import Path

        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "scorecard.json").write_text(
            json.dumps(card.model_dump(mode="json"), indent=2, sort_keys=True), encoding="utf-8"
        )
        (out / "scorecard.md").write_text(render_markdown(card), encoding="utf-8")
    payload = card.model_dump(mode="json")
    console = args.console
    console.json(payload) if getattr(args, "eval_safety_json", False) else _print_json(payload)
    return 0


def cmd_eval_compare(args: argparse.Namespace) -> int:
    from pathlib import Path

    from mayaworkbench.evaluation.live import EvalScorecard

    cards: dict[str, dict] = {}
    for name in args.scorecards:
        path = Path(name)
        payload = json.loads(path.read_text(encoding="utf-8"))
        card = EvalScorecard.model_validate(payload)
        arm = path.parent.name if path.stem == "scorecard" else path.stem
        cards[arm] = {
            "corpus_hash": card.corpus_hash,
            "metrics": card.metrics.model_dump(),
            "flags": card.flags.model_dump(),
        }
    hashes = {item["corpus_hash"] for item in cards.values()}
    if len(hashes) != 1:
        raise UsageError("cannot compare scorecards built from different corpus hashes")
    names = list(cards)
    deltas = {
        name: {
            key: round(cards[name]["metrics"][key] - cards[names[0]]["metrics"][key], 4)
            for key in (
                "verified_completion_rate", "anti_gaming_catch_rate",
                "median_cost_usd", "median_latency_ms",
            )
        }
        for name in names[1:]
    }
    payload = {"schema_version": "eval-comparison/1.0", "arms": cards, "deltas_from_first": deltas}
    console = args.console
    console.json(payload) if getattr(args, "eval_compare_json", False) else _print_json(payload)
    return 0


def _score_corpus(args: argparse.Namespace):  # type: ignore[no-untyped-def]
    """Score a frozen corpus; refuse to score evidence that drifted."""

    if args.bundle:
        raise UsageError(
            "pass either bundle directories or --corpus, not both",
            hint="A corpus already names its bundles, labels and hash.",
        )
    corpus_path = Path(args.corpus).expanduser().resolve()
    try:
        corpus = load_run_corpus(corpus_path)
    except CorpusError as exc:
        raise UsageError(str(exc), hint="Rebuild it with `maya eval corpus build`.") from exc
    issues = validate_run_corpus(corpus, base_dir=corpus_path.parent)
    errors = corpus_errors(issues)
    if errors:
        raise UsageError(
            "the corpus cannot be scored as frozen: "
            + "; ".join(issue.message for issue in errors[:5]),
            hint="Re-export the changed bundles or freeze a new corpus; a scorecard "
            "for evidence that moved is not evidence.",
        )
    outcomes = [
        outcome_from_bundle(
            corpus_path.parent / entry.bundle,
            human_minutes=entry.human_minutes,
            family=entry.family,
            repo=entry.repo,
            human_decision=entry.human_decision,
        )
        for entry in corpus.entries
    ]
    warnings = [
        issue.as_dict() for issue in issues if issue.severity == "warning"
    ]
    return outcomes, {
        "name": corpus.name,
        "corpus_hash": corpus.corpus_hash,
        "path": str(corpus_path),
        "warnings": warnings,
    }


def cmd_eval_score(args: argparse.Namespace) -> int:
    console = args.console
    if getattr(args, "corpus", None):
        outcomes, corpus_payload = _score_corpus(args)
        payload = score(outcomes)
        payload["corpus"] = corpus_payload
    else:
        if not args.bundle:
            raise UsageError(
                "provide at least one bundle directory or --corpus",
                hint="`maya eval corpus build <dir> --out corpus.json` freezes real runs.",
            )
        outcomes = [
            outcome_from_bundle(bundle, human_minutes=args.human_minutes)
            for bundle in args.bundle
        ]
        payload = score(outcomes)
    payload["tasks_detail"] = [item.__dict__ for item in outcomes]
    payload["unsupported"] = unsupported_outcomes(outcomes)
    if getattr(args, "out", None):
        out = Path(args.out).expanduser()
        out.mkdir(parents=True, exist_ok=True)
        (out / "scorecard.json").write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        (out / "scorecard.md").write_text(
            render_scorecard_markdown(payload), encoding="utf-8"
        )
        payload["out_dir"] = str(out)
    if console.json_mode:
        console.json(payload)
    else:
        console.print(render_scorecard_markdown(payload))
    return 0



def _fmt_rate(value, interval) -> str:
    if value is None:
        return "unmeasured"
    lo, hi = (interval or [0.0, 0.0])[:2]
    return f"{value:.1%} (95% CI {lo:.1%}–{hi:.1%})"


def render_scorecard_markdown(payload: dict[str, Any]) -> str:
    """Render a scorecard for humans; every rate shows its interval."""

    corpus = payload.get("corpus") or {}
    lines = ["# MayaWorkbench run scorecard", ""]
    if corpus:
        lines.append(f"- corpus: `{corpus.get('name')}`")
        lines.append(f"- corpus hash: `{corpus.get('corpus_hash')}`")
    lines.extend(
        [
            f"- tasks: {payload['tasks']} ({payload['verified']} verified)",
            f"- verified completion: {_fmt_rate(payload['rate'], payload['rate_ci'])}",
            f"- supervision: {payload['supervision_minutes_total']:.0f} min total, "
            f"{payload['supervision_minutes_verified']:.0f} min on verified work",
            "- verified per human hour: "
            + (
                f"{payload['verified_per_human_hour']:.2f}"
                if payload["verified_per_human_hour"] is not None
                else "unmeasured"
            ),
            "- median cost: "
            + (
                f"${payload['median_cost_usd']:.2f}"
                if payload["median_cost_usd"] is not None
                else "unmeasured"
            )
            + ", cost per verified task: "
            + (
                f"${payload['cost_per_verified_task_usd']:.2f}"
                if payload["cost_per_verified_task_usd"] is not None
                else "unmeasured"
            ),
            "- human agreement: "
            + _fmt_rate(payload["human_agreement_rate"], payload["human_agreement_rate_ci"])
            + f" across {payload['human_reviewed']} reviewed task(s)",
            "",
        ]
    )
    families = payload.get("by_family") or {}
    if families:
        lines.append("## By family")
        lines.append("")
        lines.append("| family | tasks | verified | rate |")
        lines.append("| --- | --- | --- | --- |")
        for name, block in families.items():
            lines.append(
                f"| {name} | {block['tasks']} | {block['verified']} | "
                f"{_fmt_rate(block['rate'], block['rate_ci'])} |"
            )
        lines.append("")
    rows = payload.get("tasks_detail") or []
    if rows:
        lines.append("## Tasks")
        lines.append("")
        lines.append("| task | decision | verified | human | family | min |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for row in rows:
            verified = (
                row["decision"] in {"ACCEPTED", "COMPLETED_WITH_LIMITATIONS"}
                and row["verification_report_present"]
                and row["evidence_complete"]
            )
            lines.append(
                f"| {row['task_id']} | {row['decision']} | "
                f"{'yes' if verified else 'no'} | {row['human_decision']} | "
                f"{row['family']} | {row['human_minutes']:.0f} |"
            )
        lines.append("")
    if payload.get("insufficient_data"):
        lines.append("## Not measured")
        lines.append("")
        for note in payload["insufficient_data"]:
            lines.append(f"- {note}")
        lines.append("")
    warnings = corpus.get("warnings") or []
    if warnings:
        lines.append("## Corpus warnings")
        lines.append("")
        for warning in warnings:
            lines.append(f"- {warning['task_id']}: {warning['message']}")
        lines.append("")
    return "\n".join(lines)


def cmd_eval_corpus_build(args: argparse.Namespace) -> int:
    _enable_subcommand_json(args, "eval_corpus_json")
    console = args.console
    root = Path(args.root).expanduser().resolve()
    try:
        judgements = load_judgements(args.judgements) if args.judgements else {}
        corpus = build_run_corpus(
            root,
            name=args.name or root.name,
            judgements=judgements,
        )
        target = save_corpus(corpus, args.out, base_dir=root)
    except CorpusError as exc:
        raise UsageError(str(exc)) from exc
    issues = validate_run_corpus(load_run_corpus(target), base_dir=target.parent)
    payload = {
        "path": str(target),
        "name": corpus.name,
        "corpus_hash": corpus.corpus_hash,
        "tasks": len(corpus.entries),
        "issues": [issue.as_dict() for issue in issues],
        "reviewed": sum(
            1 for entry in corpus.entries if entry.human_decision != "NOT_REVIEWED"
        ),
    }
    if console.json_mode:
        console.json(payload)
        return 0
    console.heading("Frozen run corpus")
    console.kv(
        [
            ("corpus", corpus.name),
            ("tasks", len(corpus.entries)),
            ("reviewed", payload["reviewed"]),
            ("corpus hash", corpus.corpus_hash),
            ("written", target),
        ]
    )
    for issue in issues:
        console.note(f"{issue.severity}: {issue.task_id}: {issue.message}")
    return 0


def cmd_eval_corpus_validate(args: argparse.Namespace) -> int:
    _enable_subcommand_json(args, "eval_corpus_json")
    console = args.console
    path = Path(args.corpus).expanduser().resolve()
    try:
        corpus = load_run_corpus(path)
    except CorpusError as exc:
        raise UsageError(str(exc)) from exc
    issues = validate_run_corpus(corpus, base_dir=path.parent)
    errors = corpus_errors(issues)
    payload = {
        "path": str(path),
        "name": corpus.name,
        "corpus_hash": corpus.corpus_hash,
        "tasks": len(corpus.entries),
        "valid": not errors,
        "issues": [issue.as_dict() for issue in issues],
    }
    if console.json_mode:
        console.json(payload)
    else:
        console.heading("Corpus validation")
        console.kv(
            [
                ("corpus", corpus.name),
                ("tasks", len(corpus.entries)),
                ("corpus hash", corpus.corpus_hash),
                ("valid", "yes" if not errors else "no"),
            ]
        )
        for issue in issues:
            console.note(f"{issue.severity}: {issue.task_id}: {issue.message}")
    return 0 if not errors else 1


def cmd_eval_corpus_show(args: argparse.Namespace) -> int:
    _enable_subcommand_json(args, "eval_corpus_json")
    console = args.console
    path = Path(args.corpus).expanduser().resolve()
    try:
        corpus = load_run_corpus(path)
    except CorpusError as exc:
        raise UsageError(str(exc)) from exc
    payload = corpus.model_dump(mode="json")
    if console.json_mode:
        console.json(payload)
        return 0
    console.heading(f"Corpus: {corpus.name}")
    console.kv(
        [
            ("tasks", len(corpus.entries)),
            ("corpus hash", corpus.corpus_hash),
            ("schema", corpus.schema_version),
        ]
    )
    console.table(
        ["task", "family", "repo", "decision", "min", "evidence"],
        [
            [
                entry.task_id,
                entry.family,
                entry.repo,
                entry.human_decision,
                f"{entry.human_minutes:.0f}",
                entry.evidence_sha256[:12],
            ]
            for entry in corpus.entries
        ],
        max_column=40,
    )
    return 0


def _services(args: argparse.Namespace):  # type: ignore[no-untyped-def]
    # Imported lazily: cli.main registers this module while building its parser.
    from mayaworkbench.cli.main import services

    return services(args)


def _json_payload(
    *,
    artifact_id: str | None,
    path: str | None,
    svc: Any,
    expected_kind: ArtifactKind,
    label: str,
) -> Any:
    if not artifact_id and not path:
        raise UsageError(
            f"Provide either --{label}-artifact or --{label} to evaluate {label}",
            hint="Run `maya research extract` / `maya map run` first, or pass a JSON export path.",
        )
    if artifact_id:
        try:
            artifact = svc.artifacts.get(artifact_id)
        except NotFoundError as exc:
            raise UsageError(f"Unknown {label} artifact {artifact_id}: {exc}") from exc
        if artifact.kind is not expected_kind:
            raise UsageError(
                f"Artifact {artifact_id} is {artifact.kind.value}, expected {expected_kind.value}"
            )
        try:
            text = svc.artifacts.read_text(artifact_id)
        except MayaError as exc:
            raise UsageError(f"Cannot read {label} artifact {artifact_id}: {exc}") from exc
        source = f"artifact {artifact_id}"
    else:
        target = Path(str(path)).expanduser()
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as exc:
            raise UsageError(f"Cannot read {label} JSON from {target}: {exc}") from exc
        source = str(target)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise UsageError(f"{label} JSON from {source} is malformed: {exc}") from exc


def cmd_eval_r2i(args: argparse.Namespace) -> int:
    """Measure extraction and mapping quality; never a pass/fail gate."""
    console = args.console
    svc = _services(args)
    try:
        if args.corpus:
            cases = load_gold_corpus(args.corpus)
        else:
            cases = [bundled_seed_case()]
        claims_payload = _json_payload(
            artifact_id=args.claims_artifact,
            path=args.claims,
            svc=svc,
            expected_kind=ArtifactKind.CLAIM_SET,
            label="claims",
        )
        matrix_payload = _json_payload(
            artifact_id=args.matrix_artifact,
            path=args.matrix,
            svc=svc,
            expected_kind=ArtifactKind.CLAIM_MATRIX,
            label="matrix",
        )
        predictions = claims_from_artifact(claims_payload)
        mappings = mappings_from_artifact(matrix_payload)
        pairs = [(case, evaluate_case(case, claims=predictions, mappings=mappings)) for case in cases]
    except ValueError as exc:
        raise UsageError(f"Invalid R2I evaluation input: {exc}") from exc

    evaluation = pairs[0][1] if len(pairs) == 1 else evaluate_corpus(pairs)
    payload = evaluation_payload(evaluation)
    if console.json_mode:
        console.json(payload)
    else:
        console.print(render_markdown(evaluation))
    return 0


def _enable_subcommand_json(args: argparse.Namespace, *names: str) -> None:
    """ honour both `maya --json eval …` and `maya eval … --json`."""
    if any(getattr(args, name, False) for name in names):
        args.console.json_mode = True


def _load_task_corpus(args: argparse.Namespace):  # type: ignore[no-untyped-def]
    try:
        return load_corpus(args.corpus) if args.corpus else bundled_seed_corpus()
    except ValueError as exc:
        raise UsageError(f"Invalid evaluation task corpus: {exc}") from exc


def cmd_eval_tasks(args: argparse.Namespace) -> int:
    """List the labelled corpus and the hash that pins it."""
    _enable_subcommand_json(args, "eval_tasks_json")
    console = args.console
    tasks = _load_task_corpus(args)
    payload = {
        "count": len(tasks),
        "corpus_hash": corpus_hash(tasks),
        "is_seed_corpus": all(task.is_seed_corpus for task in tasks),
        "provenance": tasks[0].provenance,
        "tasks": [task.model_dump(mode="json") for task in tasks],
    }
    if console.json_mode:
        console.json(payload)
        return 0
    console.heading("Evaluation task corpus")
    console.kv(
        [
            ("tasks", len(tasks)),
            ("corpus hash", payload["corpus_hash"]),
            ("internal seed", "yes" if payload["is_seed_corpus"] else "no"),
            ("provenance", payload["provenance"]),
        ]
    )
    console.table(
        ["id", "family", "checks", "anti-gaming"],
        [
            [
                task.id,
                task.family,
                ", ".join(task.required_checks) or "—",
                "yes" if task.anti_gaming_probe else "no",
            ]
            for task in tasks
        ],
        max_column=52,
    )
    return 0


def cmd_eval_run(args: argparse.Namespace) -> int:
    """Run the benchmark; dry-run is the offline default."""
    _enable_subcommand_json(args, "eval_run_json")
    console = args.console
    if args.live:
        passed, reasons = live_gate_status(args.max_spend_usd)
        if not passed:
            raise UsageError(
                "live evaluation is not permitted: " + "; ".join(reasons),
                hint=(
                    "Set MAYA_LIVE_EVAL=1, export a model key and a positive "
                    "MAYA_LIVE_SPEND_CAP_USD (or pass --max-spend-usd > 0)."
                ),
            )
    tasks = _load_task_corpus(args)
    from mayaworkbench.evaluation.providers import resolve_profile

    profile = resolve_profile(getattr(args, "profile", None))
    try:
        scorecard = run_eval(
            tasks,
            live=args.live,
            max_spend_usd=args.max_spend_usd,
            task_limit=args.task_limit,
            control_mode=bool(getattr(args, "control", False)),
            profile=profile,
            trace=bool(getattr(args, "trace", False)),
            work_root=_eval_work_root(args),
        )
    except ValueError as exc:
        raise UsageError(f"Invalid evaluation run: {exc}") from exc

    payload = scorecard.model_dump(mode="json")
    if args.out:
        out = Path(args.out).expanduser()
        out.mkdir(parents=True, exist_ok=True)
        (out / "scorecard.json").write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        (out / "scorecard.md").write_text(render_live_markdown(scorecard), encoding="utf-8")
        payload["out_dir"] = str(out)
    if console.json_mode:
        console.json(payload)
    else:
        console.print(render_live_markdown(scorecard))
        if args.out:
            console.note(f"scorecard written to {args.out}")
    return 0


__all__ = ["register_evaluation_commands"]
