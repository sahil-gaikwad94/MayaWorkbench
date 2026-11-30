# Phase 8 report — associative recall, cached neural retrieval, environment awareness, and history access

Phase 7 made the north-star metric computable from real run evidence. The next
block of work is about what the agent *knows* while it works: which memories
reach the prompt, which retrieval scores are actually neural, what the
environment is, and what project history it can read without leaving the
read-only boundary.

Four areas were in scope: **neural**, **memory**, **agentic environment** and
**more access**. Each one is delivered through the repo's layers (module →
service wiring → CLI → tests → status), and each one is deliberately bounded.

## 1. Neural: cached embeddings, not a relabelled lexical score

`retrieval/semantic.py` already shipped an optional, fail-closed
OpenAI-compatible embedding provider, but using it in a loop had three
practical gaps: every query re-embedded every document, a different model could
silently read another model's vectors, and a provider failure had no typed
contract.

`src/mayaworkbench/retrieval/neural.py` adds:

| Piece | Behaviour |
| --- | --- |
| `EmbeddingCache` | Content-addressed (`sha256(text)`), provider-scoped, atomic writes, dimension-checked reads, bounded by entry count with oldest-first pruning. A tampered or truncated record is a cache miss, never a vector. |
| `provider_signature()` | Namespace derived from the provider's own `describe()` (name, model, dimension, mode). Two models cannot share vectors; a provider that misreports its model gets its own namespace too. |
| `NeuralRanker` | Batched embedding with cache lookups (deduplicated texts), cosine ranking, and a typed `NeuralUnavailable` on provider failure. |
| `build_ranker`, `cache_status`, `clear_cache` | Cache rooted at `<home>/cache/embeddings/<signature>/`. |

CLI: `maya semantic rank --query … --documents docs.json --endpoint …` and
`maya semantic cache status|clear` (clearing requires `--yes`). The key is read
from the environment by the existing provider and is never printed.

What this is **not**: a local trained model. The dependency-free default stays
`HashingEmbeddingModel`, which describes itself as lexical hashing. Neural
scores require a configured provider, and the payload records the provider that
produced them.

## 2. Memory: a budgeted recall pack instead of a dump

Storing memory was already governed (confirmation, staleness, retention,
near-duplicate reports). What was missing is the read path: which items deserve
the prompt budget, and what was left out.

`src/mayaworkbench/memory/recall.py` builds a `RecallPack`:

- **Gates.** `RETRACTED` and `STALE` never appear; `UNCONFIRMED` requires
  `include_unconfirmed=True`; expired items (`details.expires_at`) are excluded.
  Every exclusion is listed with its reason and id.
- **Ranking.** Lexical Jaccard over goal and statement is always available;
  an optional neural ranker contributes cosine similarity (default weight 0.6).
  A neural failure degrades to lexical ranking and records the failure — recall
  never fails a run.
- **Salience.** `0.5 × confirmation + 0.3 × recency (90-day half-life) +
  0.1 × provenance breadth + 0.1 × recorded reuse`. An unconfirmed item can
  never outrank a confirmed one at equal recency.
- **Diversity.** Maximal-marginal-relevance style redundancy check; near-copies
  are down-weighted or excluded rather than filling the budget.
- **Budget.** Selection stops at `budget_tokens`; the estimator is
  `ceil(characters / 4)`, named in `method` rather than implied.
- **Identity.** `pack_sha256` covers the selected ids, statements and scores.

CLI: `maya memory context --goal … --budget-tokens … [--include-unconfirmed]
[--neural-endpoint …]`. JSON mode returns the full pack, including exclusions;
human mode prints the prompt-ready text.

## 3. Agentic environment: the agent is told what the environment is

The agent previously had an `env_detect` tool but no reason to call it first,
so its first attempts could guess the wrong test runner or attempt a network
install the contract refuses.

`src/mayaworkbench/tasks/environment_context.py` resolves the same immutable
`EnvironmentSpec` the provisioner uses and renders a bounded brief:
ecosystems, package managers, argv per provisioning step, lockfile presence and
absence, install steps that need explicit network approval, and declared
services (which this release still does not start). The worker now injects that
text into orientation before the first model call; it is detection, never
permission, and the rendered text says so.

CLI: `maya env brief <path>` shows exactly what the agent receives.

## 4. More access: read-only project history

`git_status` and `git_diff` showed the present; the agent could not search the
past. `git_history` is a new typed gateway tool (`AgentTool`, capability
`file.read`, member of `READ_ONLY_TOOLS` and the `READ_ONLY_ANALYSIS` mask) that
runs a bounded `git log` with an optional case-insensitive message search and an
optional path filter, returns commit hash/date/author/subject, and reports an
empty repository as zero commits rather than an error.

It grants no write, no subprocess and no network: the same read-only boundary as
`git_diff`, with the same audited invocation and redaction path.

## 5. Validation

| Check | Result |
| --- | --- |
| `python -m compileall -q src` | passes |
| `tests/test_neural_memory.py` + `tests/test_environment_brief.py` | 18 passed (13 + 5) |
| New tests + `test_semantic_retrieval.py`, `test_memory.py`, `test_memory_advanced.py`, `test_memory_reconcile.py` | 44 passed |
| `test_cli.py`, `test_role_orchestrator.py` | 21 passed |
| `test_agent_intelligence.py`, `test_task_workflow.py`, `test_tool_gateway_runner.py`, `test_isolation_contract.py` | green except the pre-existing `test_background_child_is_terminated_when_leader_exits`, which needs process-signalling this VM refuses (documented environment limit, not a Phase 8 change) |

The full suite is **968 collected**. It was not executed as one process here:
the workspace is a 9p mount that the SQLite guard refuses (tests run from
tmpfs), and the writable tmpfs is `noexec`, so the OCI/LSP/process-group tests
that failed before this package still cannot run. Those 14 tests are unrelated
to Phase 8 and were previously recorded as environment-only failures.

## 6. What remains weak

1. **Cache invalidation is content-based, not server-side.** If a provider
   silently changes model weights behind the same name, cached vectors survive.
   The signature protects against configured model changes only.
2. **Recall relevance is lexical by default.** Neural relevance needs a
   provider; without one the pack is a strong keyword-ranked selection, not a
   semantic one.
3. **No learned salience.** The weights are declared constants, not fitted to
   outcomes; they are auditable, not optimal.
4. **Diversity is token overlap.** Paraphrases with different vocabulary can
   still both be selected.
5. **Environment briefs describe the base worktree.** They are computed once at
   orientation; an install performed mid-run is not re-detected.
6. **`git_history` is bounded by the contract's read scope.** It searches the
   task worktree, not the upstream remote, and returns subjects rather than
   diffs.

## 7. Reproduce

```bash
.venv/bin/python -m compileall -q src
.venv/bin/pytest -q tests/test_neural_memory.py tests/test_environment_brief.py

.venv/bin/maya --home /tmp/maya-phase8 init --project phase8
.venv/bin/maya --home /tmp/maya-phase8 memory add --kind FACT \
  --title "Tokenizer" --statement "The tokenizer splits on whitespace."
.venv/bin/maya --home /tmp/maya-phase8 --json memory context \
  --goal "how does the tokenizer split" --budget-tokens 200
.venv/bin/maya --home /tmp/maya-phase8 env brief .
```
