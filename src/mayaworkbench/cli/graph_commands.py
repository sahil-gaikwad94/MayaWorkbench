"""CLI commands for the engineering world model (WP2)."""

from __future__ import annotations

import argparse
import json
from typing import Any

from mayaworkbench.errors import UsageError


def _services(args):
    from mayaworkbench.cli.main import services

    return services(args)


def _resolve_target_snapshot(args, svc):
    from mayaworkbench.cli.main import resolve_target_snapshot

    return resolve_target_snapshot(args, svc)


def _dispatch(args: argparse.Namespace) -> int:
    console = getattr(args, "console", None)
    if console is None:
        from mayaworkbench.cli.console import Console

        console = Console(json_mode=bool(getattr(args, "json", False)))
    return _run(args, bool(getattr(args, "json", False)), console)


def _run(args: argparse.Namespace, json_mode: bool, console=None) -> int:
    svc = _services(args)
    project, _repository, snapshot = _resolve_target_snapshot(args, svc)
    project_id = project.id
    action = args.graph_command

    if action == "ingest":
        report = svc.graph_updater.ingest(project_id, snapshot.id)
        payload = {"snapshot_id": snapshot.id, "report": report.model_dump(mode="json")}
    elif action == "status":
        freshness = svc.graph_updater.freshness(project_id, snapshot.id)
        payload = {"snapshot_id": snapshot.id, "freshness": freshness.model_dump(mode="json")}
    elif action == "explain":
        query = args.query
        direction = getattr(args, "direction", None) or "DEPENDENTS"
        explanation = svc.graph_queries.explain(
            project_id, snapshot.id, query, direction=direction
        )
        payload = {"snapshot_id": snapshot.id, "explanation": explanation.model_dump(mode="json")}
    elif action == "impact":
        changed = list(getattr(args, "changed", []) or [])
        max_depth = int(getattr(args, "max_depth", 6) or 6)
        report = svc.graph_queries.impact(
            project_id, snapshot.id, changed, max_depth=max_depth
        )
        payload = {"snapshot_id": snapshot.id, "impact": report.model_dump(mode="json")}
    elif action == "stats":
        stats = svc.graph_store.stats(project_id, snapshot.id)
        payload = {"snapshot_id": snapshot.id, "stats": stats.model_dump(mode="json")}
    else:
        raise UsageError(
            f"Unknown graph action {action!r}",
            hint="Use ingest, status, explain, impact or stats.",
        )

    if json_mode:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    if console is not None:
        console.heading("World model")
        for key, value in payload.items():
            console.kv([(str(key), json.dumps(value, sort_keys=True))])
    return 0


def register_graph_commands(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    graph = sub.add_parser(
        "graph", help="Engineering world model queries"
    )
    graph.add_argument("--project", default=None)
    graph.add_argument("--repo", default=None)
    graph.add_argument("--snapshot", default=None)
    graph.add_argument("--json", action="store_true", default=None)

    g = graph.add_subparsers(dest="graph_command", metavar="<action>")

    for name, help_text in (
        ("ingest", "Ingest the world-model projections for a snapshot"),
        ("status", "Show graph freshness for a snapshot"),
        ("explain", "Explain how a node relates to the rest of the graph"),
        ("impact", "Files/tests/configs affected by a change"),
        ("stats", "Show graph row counts"),
    ):
        parser = g.add_parser(name, help=help_text)
        parser.set_defaults(func=_dispatch)
        if name == "explain":
            parser.add_argument("query")
            parser.add_argument("--direction", default="DEPENDENTS")
        if name == "impact":
            parser.add_argument("--changed", nargs="+", required=True)
            parser.add_argument("--max-depth", type=int, default=6)
