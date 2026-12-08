"""CLI commands for project genesis: idea -> spec -> plan -> scaffold -> task.

Every subcommand maps to exactly one service call. The CLI never writes files,
never runs Git and never decides ordering; it renders what the service returned
and reports limitations honestly.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from mayaworkbench.domain.enums import GenesisStatus, ScaffoldStrategy
from mayaworkbench.errors import UsageError


def _services(args: argparse.Namespace):  # type: ignore[no-untyped-def]
    from mayaworkbench.cli.main import services

    return services(args)


def _read_idea(args: argparse.Namespace) -> str:
    """Read the idea from a positional argument, a file, or stdin."""

    if getattr(args, "idea_file", None):
        path = Path(args.idea_file).expanduser()
        if not path.is_file():
            raise UsageError(
                f"idea file does not exist: {path}",
                hint="Pass --from-file with an existing text file.",
            )
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise UsageError(
                f"cannot read idea file {path}: {exc}",
                hint="The file must be readable UTF-8 text.",
            ) from exc
    if getattr(args, "idea", None):
        return args.idea
    # No argument: read a piped idea, but never block waiting on a terminal.
    if not sys.stdin.isatty():
        piped = sys.stdin.read()
        if piped.strip():
            return piped
    # A typed UsageError, not SystemExit: with the global --json flag the
    # documented contract is a {"error", "code", "hint"} envelope and exit 2,
    # which SystemExit bypassed with plain text and exit 1.
    raise UsageError(
        "Provide an idea as text, with --from-file <path>, or pipe it on stdin.",
        hint='Example: maya genesis start "a CLI that renames photos by date"',
    )


def _project_for_start(args: argparse.Namespace, svc, idea: str):  # type: ignore[no-untyped-def]
    """The project this genesis belongs to, created when the home has none.

    ``maya genesis start`` is documented as the way to start a project from an
    idea, so it must work on a fresh install that has no project yet. Although
    every other command needs an existing project, requiring ``maya init``
    first made the first documented command fail with "No project exists yet".
    An existing project is still selected exactly as ``--project`` would; a
    new one is created only when none exists.
    """

    if getattr(args, "project", None):
        return svc.resolve_project(args.project)
    if svc.projects.list():
        return svc.resolve_project(None)
    from mayaworkbench.genesis.analysis import derive_title

    project = svc.create_project(
        derive_title(idea), "Created from an idea by project genesis"
    )
    args.console.print(f"Created project {project.slug} for this idea.")
    return project


def register_genesis_commands(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    genesis = sub.add_parser(
        "genesis",
        help="Turn an idea into a specified, scaffolded, pinnable project",
    )
    commands = genesis.add_subparsers(dest="genesis_command", metavar="<action>")

    start = commands.add_parser("start", help="Record an idea and derive its specification")
    start.add_argument("idea", nargs="?", help="The project idea, in one or two sentences")
    start.add_argument("--from-file", dest="idea_file", help="Read the idea from a file")
    start.add_argument("--project")
    start.add_argument("--title", help="Override the derived project title")
    start.add_argument("--slug", help="Override the derived slug")
    start.set_defaults(func=cmd_genesis_start)

    listing = commands.add_parser("list", help="List recorded ideas and their stage")
    listing.add_argument("--project")
    listing.add_argument(
        "--status",
        choices=[item.value for item in GenesisStatus],
        help="Only show geneses in this stage",
    )
    listing.set_defaults(func=cmd_genesis_list)

    show = commands.add_parser("show", help="Show one genesis, its questions and artefacts")
    show.add_argument("ref", help="Genesis id or slug")
    show.add_argument("--project")
    show.add_argument("--json-detail", action="store_true", help="Include every stored artefact")
    show.set_defaults(func=cmd_genesis_show)

    answer = commands.add_parser("answer", help="Answer a clarifying question")
    answer.add_argument("ref", help="Genesis id or slug")
    answer.add_argument("ordinal", nargs="?", type=int, help="Question number")
    answer.add_argument("--answer", help="The answer text")
    answer.add_argument(
        "--assume",
        help=(
            "Answer every open question with this stated assumption instead of "
            "inventing an answer"
        ),
    )
    answer.add_argument("--project")
    answer.set_defaults(func=cmd_genesis_answer)

    spec = commands.add_parser("spec", help="Derive and store the specification")
    spec.add_argument("ref", help="Genesis id or slug")
    spec.add_argument("--project")
    spec.add_argument("--show", action="store_true", help="Print the Markdown to stdout")
    spec.set_defaults(func=cmd_genesis_spec)

    plan = commands.add_parser("plan", help="Derive and store the implementation plan")
    plan.add_argument("ref", help="Genesis id or slug")
    plan.add_argument("--project")
    plan.add_argument("--show", action="store_true", help="Print the Markdown to stdout")
    plan.set_defaults(func=cmd_genesis_plan)

    scaffold = commands.add_parser(
        "scaffold", help="Write the scaffold, make the first commit, pin a snapshot"
    )
    scaffold.add_argument("ref", help="Genesis id or slug")
    scaffold.add_argument(
        "--path", required=True, help="Empty (or new) directory for the project"
    )
    scaffold.add_argument(
        "--strategy",
        choices=[item.value for item in ScaffoldStrategy],
        default=ScaffoldStrategy.TEMPLATE.value,
        help=(
            "EMPTY writes documents only; TEMPLATE writes a declared tree; "
            "MODEL asks a configured provider for the implementation files "
            "(validated against the same path and size budget)"
        ),
    )
    scaffold.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow writing into a non-empty directory (refused by default)",
    )
    scaffold.add_argument("--project")
    scaffold.set_defaults(func=cmd_genesis_scaffold)

    handoff = commands.add_parser(
        "handoff", help="Create a contracted, verifiable task for the scaffolded project"
    )
    handoff.add_argument("ref", help="Genesis id or slug")
    handoff.add_argument("--goal", help="Override the derived task goal")
    handoff.add_argument(
        "--path",
        dest="allowed_paths",
        action="append",
        help="Restrict the task scope (repeatable); defaults to the scaffold's top-level entries",
    )
    handoff.add_argument("--project")
    handoff.set_defaults(func=cmd_genesis_handoff)

    run = commands.add_parser(
        "run", help="Do every stage in order: spec, plan, scaffold, handoff"
    )
    run.add_argument("ref", help="Genesis id or slug")
    run.add_argument("--path", required=True, help="Empty (or new) directory for the project")
    run.add_argument(
        "--strategy",
        choices=[item.value for item in ScaffoldStrategy],
        default=ScaffoldStrategy.TEMPLATE.value,
    )
    run.add_argument(
        "--assume",
        help="Statement recorded for any question still open when the stages run",
    )
    run.add_argument("--no-handoff", action="store_true", help="Stop after scaffolding")
    run.add_argument("--project")
    run.set_defaults(func=cmd_genesis_run)


def cmd_genesis_start(args: argparse.Namespace) -> int:
    console = args.console
    svc = _services(args)
    idea = _read_idea(args)
    project = _project_for_start(args, svc, idea)
    outcome = svc.genesis_service.start(
        project, idea, title=args.title, slug=args.slug
    )
    genesis = outcome.genesis
    if console.json_mode:
        console.json(
            {
                "genesis": genesis.model_dump(mode="json"),
                "reused": outcome.reused,
                "questions": [item.model_dump(mode="json") for item in outcome.questions],
                "analysis": {
                    "kind": outcome.analysis.kind.value,
                    "kind_evidence": outcome.analysis.kind_evidence,
                    "features": [item.text for item in outcome.analysis.features],
                    "stack": [
                        {"key": item.key, "value": item.value, "source": item.source}
                        for item in outcome.analysis.stack
                    ],
                    "limitations": outcome.analysis.limitations,
                },
            }
        )
        return 0

    if outcome.reused:
        console.print(f"Resuming existing genesis {genesis.slug} ({genesis.id})")
    else:
        console.print(f"Recorded idea as genesis {genesis.slug} ({genesis.id})")
    console.kv(
        [
            ("title", genesis.title),
            ("detected kind", outcome.analysis.kind.value),
            ("kind evidence", ", ".join(outcome.analysis.kind_evidence) or "none (defaulted)"),
            ("stage", genesis.status.value),
        ]
    )
    console.section("Requirements read from the idea")
    for feature in outcome.analysis.features:
        console.bullet(feature.text)
    console.section("Stack (ASSUMED means it was not in your idea)")
    console.table(
        ["Decision", "Choice", "Source"],
        [[item.key, item.value, item.source] for item in outcome.analysis.stack],
    )
    if outcome.questions:
        console.section("Questions to answer before a specification can be written")
        for question in outcome.questions:
            console.print(f"  {question.ordinal}. {question.question}")
            if question.rationale:
                console.note(question.rationale)
        console.print()
        console.print(
            f"Answer with: maya genesis answer {genesis.slug} <n> --answer \"...\""
        )
        console.print(
            f"Or accept defaults: maya genesis answer {genesis.slug} --assume \"<statement>\""
        )
    return 0


def cmd_genesis_list(args: argparse.Namespace) -> int:
    console = args.console
    svc = _services(args)
    project = svc.resolve_project(args.project)
    status = GenesisStatus(args.status) if args.status else None
    items = svc.genesis_service.list(project, status=status)
    if console.json_mode:
        console.json({"geneses": [item.model_dump(mode="json") for item in items]})
        return 0
    if not items:
        console.print("No ideas recorded yet. Start one with `maya genesis start \"...\"`.")
        return 0
    console.table(
        ["Slug", "Title", "Stage", "Strategy", "Task"],
        [
            [
                item.slug,
                item.title[:40],
                item.status.value,
                item.strategy.value if item.strategy else "-",
                item.task_id or "-",
            ]
            for item in items
        ],
    )
    return 0


def cmd_genesis_show(args: argparse.Namespace) -> int:
    console = args.console
    svc = _services(args)
    project = svc.resolve_project(args.project)
    service = svc.genesis_service
    genesis = service.resolve(project, args.ref)
    questions = svc.genesis_store.questions(genesis.id)
    spec = svc.genesis_store.spec(genesis.spec_id) if genesis.spec_id else None
    plan = svc.genesis_store.plan(genesis.plan_id) if genesis.plan_id else None
    scaffold = (
        svc.genesis_store.scaffold(genesis.scaffold_id) if genesis.scaffold_id else None
    )
    if console.json_mode:
        payload = {
            "genesis": genesis.model_dump(mode="json"),
            "questions": [item.model_dump(mode="json") for item in questions],
            "spec": spec.model_dump(mode="json") if spec else None,
            "plan": plan.model_dump(mode="json") if plan else None,
            "scaffold": scaffold.model_dump(mode="json") if scaffold else None,
        }
        if not args.json_detail:
            payload = {key: value for key, value in payload.items() if value is not None}
        console.json(payload)
        return 0

    console.heading(f"{genesis.title}  [{genesis.slug}]")
    console.kv(
        [
            ("id", genesis.id),
            ("stage", genesis.status.value),
            ("kind", str(genesis.details.get("kind", "-"))),
            ("strategy", genesis.strategy.value if genesis.strategy else "-"),
            ("snapshot", genesis.snapshot_id or "-"),
            ("task", genesis.task_id or "-"),
        ]
    )
    console.section("Idea")
    console.print(genesis.idea)
    console.section("Questions")
    if not questions:
        console.print("  none")
    for question in questions:
        marker = "assumed" if question.assumed else ("answered" if question.resolved else "OPEN")
        console.print(f"  {question.ordinal}. [{marker}] {question.question}")
        if question.answer:
            console.note(f"-> {question.answer}")
    if spec is not None:
        console.section(f"Specification v{spec.version}")
        console.kv(
            [
                ("criteria", len(spec.acceptance_criteria)),
                ("assumptions", len(spec.assumptions)),
                ("sha256", spec.content_sha256[:16]),
            ]
        )
    if plan is not None:
        console.section(f"Plan v{plan.version}")
        console.kv(
            [
                ("modules", len(plan.modules)),
                ("milestones", len(plan.milestones)),
                ("checks", len(plan.verification_commands)),
            ]
        )
    if scaffold is not None:
        console.section("Scaffold")
        console.kv(
            [
                ("root", scaffold.root_path),
                ("files", len(scaffold.files)),
                ("bytes", scaffold.total_bytes),
                ("commit", (scaffold.commit_sha or "-")[:12]),
            ]
        )
        model_scaffold = genesis.details.get("model_scaffold") or {}
        if model_scaffold:
            console.kv(
                [
                    ("model provider", str(model_scaffold.get("provider", "-"))),
                    ("model", str(model_scaffold.get("model", "-"))),
                    ("model files", str(model_scaffold.get("files", "-"))),
                    ("proposal manifest", str(model_scaffold.get("manifest_artifact", "-"))),
                ]
            )
        for warning in scaffold.warnings:
            console.warning(warning)
    return 0


def cmd_genesis_answer(args: argparse.Namespace) -> int:
    console = args.console
    svc = _services(args)
    project = svc.resolve_project(args.project)
    service = svc.genesis_service
    genesis = service.resolve(project, args.ref)
    if args.assume:
        updated = service.answer_all(genesis, assumed_default=args.assume)
        if console.json_mode:
            console.json({"answered": [item.model_dump(mode="json") for item in updated]})
            return 0
        console.print(
            f"Recorded {len(updated)} assumption(s). They are listed in the specification."
        )
        return 0
    if args.ordinal is None or not args.answer:
        raise SystemExit("Provide a question number and --answer, or use --assume.")
    question = service.answer(genesis, ordinal=args.ordinal, answer=args.answer)
    if console.json_mode:
        console.json({"question": question.model_dump(mode="json")})
        return 0
    console.print(f"Answered question {question.ordinal}.")
    return 0


def cmd_genesis_spec(args: argparse.Namespace) -> int:
    console = args.console
    svc = _services(args)
    project = svc.resolve_project(args.project)
    service = svc.genesis_service
    genesis = service.resolve(project, args.ref)
    spec, markdown = service.write_spec(genesis)
    if console.json_mode:
        console.json({"spec": spec.model_dump(mode="json")})
        return 0
    console.print(f"Stored specification v{spec.version} ({spec.id})")
    console.kv(
        [
            ("criteria", len(spec.acceptance_criteria)),
            ("assumptions", len(spec.assumptions)),
            ("artifact", spec.artifact_id or "-"),
        ]
    )
    if args.show:
        console.rule()
        console.print(markdown)
    else:
        console.note("Add --show to print the Markdown, or run `maya genesis show`.")
    return 0


def cmd_genesis_plan(args: argparse.Namespace) -> int:
    console = args.console
    svc = _services(args)
    project = svc.resolve_project(args.project)
    service = svc.genesis_service
    genesis = service.resolve(project, args.ref)
    plan, markdown = service.write_plan(genesis)
    if console.json_mode:
        console.json({"plan": plan.model_dump(mode="json")})
        return 0
    console.print(f"Stored plan v{plan.version} ({plan.id})")
    console.kv(
        [
            ("modules", len(plan.modules)),
            ("milestones", len(plan.milestones)),
            ("checks", len(plan.verification_commands)),
        ]
    )
    if args.show:
        console.rule()
        console.print(markdown)
    else:
        console.note("Add --show to print the Markdown.")
    return 0


def cmd_genesis_scaffold(args: argparse.Namespace) -> int:
    console = args.console
    svc = _services(args)
    project = svc.resolve_project(args.project)
    service = svc.genesis_service
    genesis = service.resolve(project, args.ref)
    outcome = service.scaffold(
        genesis,
        args.path,
        strategy=ScaffoldStrategy(args.strategy),
        overwrite=args.overwrite,
    )
    scaffold = outcome.scaffold
    if console.json_mode:
        console.json(
            {
                "genesis": outcome.genesis.model_dump(mode="json"),
                "scaffold": scaffold.model_dump(mode="json"),
                "snapshot": outcome.snapshot.model_dump(mode="json")
                if outcome.snapshot
                else None,
            }
        )
        return 0
    console.print(f"Wrote {len(scaffold.files)} file(s) to {scaffold.root_path}")
    console.kv(
        [
            ("bytes", scaffold.total_bytes),
            ("commit", (scaffold.commit_sha or "-")[:12]),
            ("snapshot", scaffold.snapshot_id or "NOT PINNED"),
        ]
    )
    console.table(
        ["Path", "Origin", "Bytes"],
        [
            [item.path, item.origin.value, item.bytes_written]
            for item in scaffold.files
        ],
    )
    model_files = [item for item in scaffold.files if item.origin.value == "MODEL"]
    if model_files:
        details = outcome.genesis.details.get("model_scaffold") or {}
        console.note(
            f"{len(model_files)} file(s) were proposed by "
            f"{details.get('provider', 'a model')}/{details.get('model', 'unknown')}. "
            "They are unverified proposals: the task handoff runs the plan's "
            "declared checks against them."
        )
    for warning in scaffold.warnings:
        console.warning(warning)
    if scaffold.snapshot_id is None:
        console.note(
            "The scaffold was written but not pinned. Attach and snapshot it manually "
            "before handing off."
        )
    else:
        console.note(
            f"Next: maya genesis handoff {outcome.genesis.slug} to create a contracted task."
        )
    return 0


def cmd_genesis_handoff(args: argparse.Namespace) -> int:
    console = args.console
    svc = _services(args)
    project = svc.resolve_project(args.project)
    service = svc.genesis_service
    genesis = service.resolve(project, args.ref)
    task, contract = service.handoff(
        genesis, goal=args.goal, allowed_paths=args.allowed_paths
    )
    if console.json_mode:
        console.json(
            {
                "task": task.model_dump(mode="json"),
                "contract": contract.model_dump(mode="json"),
            }
        )
        return 0
    console.print(f"Created task {task.id} for {genesis.title}")
    console.kv(
        [
            ("contract", contract.id),
            ("checks", len(contract.verification_checks)),
            ("criteria", len(contract.acceptance_criteria)),
            ("scope", ", ".join(contract.scope.allowed_paths[:6])),
        ]
    )
    console.note(f"Next: maya task start {task.id}")
    return 0


def cmd_genesis_run(args: argparse.Namespace) -> int:
    """Run the whole pipeline, stopping at the first stage that cannot proceed."""

    console = args.console
    svc = _services(args)
    project = svc.resolve_project(args.project)
    service = svc.genesis_service
    genesis = service.resolve(project, args.ref)

    if genesis.spec_id is None:
        pending = [item for item in svc.genesis_store.questions(genesis.id) if not item.resolved]
        if pending and not args.assume:
            listed = ", ".join(str(item.ordinal) for item in pending)
            raise SystemExit(
                f"{len(pending)} question(s) are open ({listed}).\n"
                f'Answer them, or run again with --assume "<the default you accept>".'
            )
        if pending:
            service.answer_all(genesis, assumed_default=args.assume)
            genesis = service.get(genesis.id)
        service.write_spec(genesis)
        genesis = service.get(genesis.id)
    if genesis.plan_id is None:
        service.write_plan(genesis)
        genesis = service.get(genesis.id)
    if genesis.scaffold_id is None:
        outcome = service.scaffold(
            genesis, args.path, strategy=ScaffoldStrategy(args.strategy)
        )
        genesis = outcome.genesis
    if args.no_handoff:
        if console.json_mode:
            console.json({"genesis": genesis.model_dump(mode="json")})
        else:
            console.print(f"Scaffolded {genesis.slug}. Handoff skipped (--no-handoff).")
        return 0
    if genesis.task_id is None:
        task, contract = service.handoff(genesis)
    else:
        task = svc.task_store.get(genesis.task_id)
        contract = svc.contracts.latest(task.id)
    if console.json_mode:
        console.json(
            {
                "genesis": service.get(genesis.id).model_dump(mode="json"),
                "task": task.model_dump(mode="json"),
                "contract": contract.model_dump(mode="json"),
            }
        )
        return 0
    console.print(f"{genesis.title}: specified, planned, scaffolded and handed off.")
    console.kv(
        [
            ("snapshot", genesis.snapshot_id or "-"),
            ("task", task.id),
            ("checks", len(contract.verification_checks)),
        ]
    )
    console.note(f"Next: maya task start {task.id} && maya task run {task.id}")
    return 0
