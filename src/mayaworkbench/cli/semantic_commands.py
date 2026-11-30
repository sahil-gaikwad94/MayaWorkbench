"""CLI for optional semantic adapters and cached neural embeddings."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def _add_provider_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--endpoint",
        required=True,
        help="OpenAI-compatible /embeddings URL (the key comes from the environment)",
    )
    parser.add_argument("--model", default="text-embedding-3-small")
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--batch-size", type=int, default=32)


def _provider(args: argparse.Namespace):  # type: ignore[no-untyped-def]
    from mayaworkbench.retrieval.semantic import ApiEmbeddingProvider

    return ApiEmbeddingProvider(
        endpoint=args.endpoint, model=args.model, timeout=args.timeout
    )


def _home(args: argparse.Namespace) -> str:
    return getattr(args, "home", None) or str(Path.home() / ".mayaworkbench")


def register_semantic_commands(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    semantic = sub.add_parser("semantic", help="Evaluate optional semantic retrieval adapters")
    subcommands = semantic.add_subparsers(dest="semantic_command", metavar="<action>")
    evaluate = subcommands.add_parser("evaluate", help="Compare baseline vs reranked Hit@k")
    evaluate.add_argument("cases", help="JSON file with query/candidates/relevant cases")
    evaluate.add_argument("--k", type=int, default=5)
    evaluate.set_defaults(func=cmd_semantic_evaluate)

    rank = subcommands.add_parser(
        "rank", help="Rank documents by cached neural embedding similarity"
    )
    rank.add_argument("--query", required=True)
    rank.add_argument(
        "--documents",
        required=True,
        help='JSON file: {"id": "text"} or [{"id": "...", "text": "..."}]',
    )
    rank.add_argument("--limit", type=int, default=20)
    _add_provider_arguments(rank)
    rank.set_defaults(func=cmd_semantic_rank)

    cache = subcommands.add_parser(
        "cache", help="Inspect or clear the content-addressed embedding cache"
    )
    cache_sub = cache.add_subparsers(dest="cache_command", metavar="<action>")
    status = cache_sub.add_parser("status", help="Report cache size and provider signature")
    _add_provider_arguments(status)
    status.set_defaults(func=cmd_semantic_cache_status)
    clear = cache_sub.add_parser("clear", help="Delete cached vectors for this provider")
    _add_provider_arguments(clear)
    clear.add_argument("--yes", action="store_true", help="Required confirmation")
    clear.set_defaults(func=cmd_semantic_cache_clear)


def cmd_semantic_evaluate(args: argparse.Namespace) -> int:
    from mayaworkbench.retrieval.semantic import evaluate_hybrid

    console = args.console
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    payload = evaluate_hybrid(cases, k=args.k)
    console.json(payload) if console.json_mode else console.print(json.dumps(payload, indent=2))
    return 0


def _load_documents(path: str) -> dict[str, str]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        documents = {str(key): str(value) for key, value in raw.items()}
    elif isinstance(raw, list):
        documents = {
            str(item["id"]): str(item["text"])
            for item in raw
            if isinstance(item, dict) and "id" in item and "text" in item
        }
    else:
        raise SystemExit("--documents must contain an object or a list of {id, text}")
    if not documents:
        raise SystemExit("--documents contained no usable documents")
    return documents


def cmd_semantic_rank(args: argparse.Namespace) -> int:
    from mayaworkbench.retrieval.neural import build_ranker

    console = args.console
    documents = _load_documents(args.documents)
    ranker = build_ranker(
        _provider(args),
        home=_home(args),
        batch_size=args.batch_size,
    )
    hits = ranker.rank(args.query, documents)[: max(1, args.limit)]
    payload = {
        "query": args.query,
        "documents": len(documents),
        "results": [hit.as_dict() for hit in hits],
        "provider": ranker.describe(),
        "note": "Scores are neural cosine similarities from the configured provider.",
    }
    console.json(payload) if console.json_mode else console.print(json.dumps(payload, indent=2))
    return 0


def cmd_semantic_cache_status(args: argparse.Namespace) -> int:
    from mayaworkbench.retrieval.neural import cache_status

    console = args.console
    payload = cache_status(_home(args), _provider(args))
    console.json(payload) if console.json_mode else console.print(json.dumps(payload, indent=2))
    return 0


def cmd_semantic_cache_clear(args: argparse.Namespace) -> int:
    from mayaworkbench.retrieval.neural import clear_cache

    console = args.console
    if not args.yes:
        console.print("Refusing to delete cached vectors without --yes.")
        return 2
    removed = clear_cache(_home(args), _provider(args))
    payload = {"cleared": removed, "provider": _provider(args).name}
    console.json(payload) if console.json_mode else console.print(json.dumps(payload, indent=2))
    return 0


__all__ = ["register_semantic_commands"]
