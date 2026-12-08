# Test matrix and release test summary

## 2026-12-08 — current record (WP0 layered matrix)

Roadmap: `MayaWorkbench_Next_Stage_Product_and_Implementation_Roadmap.md`
section 15. This section is current; the dated sections below it are historical.

### Declared environment

| Item | Value |
|---|---|
| Date | 2026-12-08 |
| Python | 3.12.3 (CPython, Linux x86_64) |
| Install | `python -m pip install -e ".[dev]" "pypdf>=4,<6"` |
| Runner | `python tools/test_matrix.py` (one pytest process and one JUnit report per file) |
| Host note | This Linux host has a local-memory `/dev/shm` but a 9p `/tmp`, so SQLite-backed layers use `/dev/shm` and the three files that execute a helper written into the temp dir use `/tmp` |

### Layers

| Layer | Files | tmpdir | Contents |
|---|---|---|---|
| core | 100 | `/dev/shm` | deterministic modules, DB-backed tests, CLI flows, worker flows |
| exec | 3 | `/tmp` | `test_execution_backends`, `test_container_sessions`, `test_lsp_client` |
| integration | 2 | `/dev/shm` | opt-in OCI and live-model harnesses; they skip without their gate |

### Recorded result

```
105 files, 1098 collected, 1091 passed, 0 failed, 0 errors, 7 skipped
```

Produced by the layered runner in two core shards plus the exec and integration
layers. The seven skips are explicit and none is a pass:

| Skip | Reason |
|---|---|
| 1 x `test_workbench_ui.py` | Playwright is not installed; the DOM-free assertions in the same file ran. Installing it was attempted: the bundled Chromium cannot launch because this host has no `libglib-2.0.so.0` and no root to install system libraries |
| 3 x `tests/integration/test_container_escape_live.py` | `MAYA_OCI_LIVE` is not set and this host has no rootless OCI runtime |
| 3 x `tests/integration/test_model_live.py` | `MAYA_LIVE_MODEL` is not set and no key or spend cap is configured |

### What this record does not establish

- **No live isolation run.** `maya --json runner doctor` reports no rootless OCI
  runtime (no `podman`/`docker`) and no writable cgroup v2 delegation. The
  `ROOTLESS_CONTAINER` profile is `PARTIAL` in `maya runner matrix`, the OCI live
  gate is skipped, and no kernel-isolation claim is licensed.
- **No live browser render.** The Playwright smoke test skipped. A Playwright install was attempted on 2026-12-08; `chrome-headless-shell` exits 127 with `libglib-2.0.so.0: cannot open shared object file`, and `sudo` is blocked by `no_new_privs`, so the system libraries cannot be installed here.
- **No live model run.** Provider quality remains unverified.

### CI

`.github/workflows/ci.yml` runs this matrix on Ubuntu and macOS for Python 3.11
and 3.12, uploads the JUnit reports and summary JSON, and keeps the OCI and live
model jobs behind explicit repository variables. The runner fails on any skip
that `EXPECTED_SKIPS` does not declare, so a skip can never be read as a pass.

## Declared baseline environment

| Item | Value |
|---|---|
| Date | 2026-11-23 (Trustworthy Runtime + Verification release) |
| Commit | Work tree on top of `f57fad1` (`git rev-parse HEAD` is recorded in `docs/reports/test-run-2026-11-23.json`) |
| Python | 3.12.3 (CPython, Linux x86_64, glibc 2.39) |
| pytest | 9.2.0 |
| pydantic | 2.14.4 |
| pypdf (optional PDF extra) | 7.1.1 |
| Git | available on PATH; real temporary repositories in tests |
| SQLite | interpreter build with WAL + FTS5 |
| Install command | `python -m pip install -e ".[dev]" "pypdf>=4,<6"` |
| Test command | `python -m pytest -q` |

Install the package (do not rely only on `PYTHONPATH=src`): the worker is a
separate OS process and must be able to import `mayaworkbench`. A missing
editable install makes `test_cli_full_flow_uses_a_separate_worker_process`
fail with `ModuleNotFoundError`, which is a setup error, not a product defect.

## Historical result (2026-12-08 unit sweep, superseded by the layered record above)

```
1044 collected, 1043 passed, 1 skipped, 0 failed, 0 errors
(python -m pytest -q, run file by file with one JUnit report per file, exit 0)
```

This is the 2026-12-08 unit sweep over the 99 files directly under `tests/`.
Six further probes in `tests/integration/` are env-gated (three OCI,
three live model) and were not enabled, which is why the product-level skip count
is seven rather than one. A skip never counts as a pass. `python -m compileall -q
src` also passes. The previous canonical report,
[`docs/reports/test-run-2026-11-23.json`](reports/test-run-2026-11-23.json), is
kept as history; the 2026-12-06 pass is recorded below.

The seven skips are explicit: three opt-in OCI live-harness tests
(`MAYA_OCI_LIVE` unset), three opt-in live-model tests (`MAYA_LIVE_MODEL` unset)
and one Playwright-dependent browser-render test (Playwright not installed). There are **no** optional-dependency skips any more:
the method-invariant "torch is absent" cases are hermetic (a `sitecustomize`
import blocker) and pass even on a host with PyTorch installed (MW-NEW-P1-03).
A skip never counts as a pass.

Build the release record from the real JUnit report and the adversarial harness
results with
`maya release evidence --pytest-report <junit.xml> --adversarial-dir <dir> --out <dir>`.

The slowest tests in this run were
`test_explicit_snapshot_disambiguates_multiple_repositories` (2.21 s),
`test_cli_full_flow_uses_a_separate_worker_process` (2.17 s) and
`test_child_environment_is_sanitized` (2.02 s); the full suite is well inside a
ten-minute CI budget.

The 2026-11-30 measured-alpha package added `tests/test_eval_corpus.py` (12
tests: corpus hash stability across locations, evidence drift and bundle-manifest
tamper refusal, edited-label refusal, duplicate task ids, interval and
group breakdown, human-vs-self-report separation, no fabricated zeroes, and the
CLI build → validate → score flow) and updated `tests/test_evaluation.py` for the
richer scorecard contract (supervision now counts failed work, and an empty
corpus reports `rate: null` rather than `0.0`).

The checker-registry and failure-localisation packages added `tests/test_checkers.py`
and `tests/test_failure_localization.py` (per-family exit-code semantics for
non-pytest checkers and conservative file:line localisation); cross-run
experience recall added `tests/test_cross_run_memory.py`. Counts above describe
the 2026-11-23 baseline run and are not restated for later additions. Collection grew from 782 (2026-11-22) to 834 after the provider hardening
pass. The 2026-11-23 package added
sanitized-snapshot and mount-policy tests, evidence-based probe tests (including
a runtime that silently ignores a flag), an injected-runtime in-loop check test,
baseline-parity tests, an unavailable-session-backend test, a local API security
contract suite, and the hermetic optional-dependency cases. Earlier growth:
runtime-workspace, cgroup, lockfile-environment, API-diff, broken-checker,
provider-wiring, native tool-call/SSE, MCP transport, pluggable-embedding, optional
Tree-sitter, four-tier reproduction-report and offline R2I-evaluation regressions.
The second 2026-11-23 pass added container-session lifecycle tests
(`tests/test_container_sessions.py`, 7), environment spec/provisioning tests
(`tests/test_environment_provisioning.py`, 9) and a shared fake OCI client
(`tests/fake_oci.py`) used by both backend suites. The model/provider hardening
pass added `tests/test_provider_adapters.py`: wire-shape assertions for OpenAI
strict schemas and parameter adaptation, Anthropic cache breakpoints and
`tool_result` merging, Gemini schema projection and function-response names,
bounded SSE, refusal/block/quota typing, incremental streaming, and gateway
attempt/key/input accounting.
Earlier growth included: 6 PDF fallback/parser-policy tests, 8
runner limit/trust-profile tests, 4 execution-capability CLI tests, 8
execution-backend/isolation tests, 5 task-capability grant tests, 6
process-session tests, 4 Engineering Workspace tests, 4 attestation tests,
4 multi-language indexing tests, 3 incremental-indexing tests, 5 experience-memory
tests, 3 context-provenance tests, 8 API control-plane tests, 21 model-platform tests,
5 role-orchestrator tests, 9 mutation-verification tests, 6 runner-bundle tests, 6 typed-claim/discovery tests, 8 advanced-connector tests,
6 skills tests, 6 advanced-tool tests, 5 agent-capability tests, 5 advanced-memory tests, 4 HMAC approval tests,
4 cgroup limiter tests, 4 method-invariant tests, 4 remote-runner tests,
3 evaluation tests, 1 task-scope test, 3 environment tests, 8 session/PTY tests,
7 proof/attestation tests, 3 experiment-adapter tests, 4 OCR tests, 4 semantic
retrieval tests, 3 named-engine tests, 4 remote-backend tests, 1 UI test, 1 positive-network-isolation regression test,
2 api_request tests, and related regression tests. The two
failures observed in the pre-fix baseline are resolved:

- `test_pdf_content_stream_over_budget_is_skipped_with_a_warning` — now passes
  through the controlled pypdf→builtin fallback (MW-P0-01).
- `test_background_child_is_terminated_when_leader_exits` — now passes because
  the unreliable `RLIMIT_NPROC` is no longer applied (MW-P0-02).

`test_process_limit_stops_a_fork_bomb` was replaced by a truthful test: process
count is reported `unsupported`, the supervisor kills the whole process tree,
and no child outlives the command. A test that merely asserted a claimed
`"rlimit"` string cannot detect enforcement failures and was removed.

## Coverage by layer

| Layer | Command | What it proves | CI job |
|---|---|---|---|
| Fast deterministic unit | `pytest -q tests/test_storage.py tests/test_indexing.py tests/test_search.py tests/test_retrieval.py tests/test_claims.py tests/test_mapping.py tests/test_memory.py` | contracts, hashing, retrieval, claims, mapping, memory; no external services | `unit` (short budget) |
| Scale/robustness guards | `pytest -q tests/test_scale_guards.py tests/test_robustness.py` | bounded indexing/parsing, hostile encodings, interrupted output | `unit` |
| Execution trust & limits | `pytest -q tests/test_runner_limits.py tests/test_runner_capabilities.py tests/test_tool_gateway_runner.py tests/test_workspace_policy_patch.py tests/test_worktree.py` | per-limit evidence, trust-profile fail-closed, path policy, process-group cleanup | `execution` (Linux) |
| Integration | `pytest -q tests/test_snapshots.py tests/test_verification.py tests/test_verification_evidence.py tests/test_experiments.py tests/test_experiment_stats.py tests/test_experiment_comparison.py` | real Git worktrees, SQLite, verification, experiment statistics | `integration` |
| Worker lifecycle | `pytest -q tests/test_task_workflow.py tests/test_task_cli.py tests/test_concurrency.py` | leases, approvals, CAS, separate worker process, cancellation, stale settlement | `worker` (allow 120 s) |
| Security / adversarial | `python artifacts/adversarial/harness{1..4}.py` | 82 scripted probes; separately maintained, not folded into unit-test count | `adversarial` (no real provider) |
| Evaluation integrity | `pytest -q tests/test_evaluation_integrity.py tests/test_method_invariants.py tests/test_constraints.py` | frozen-harness hash gate, four extra method probes, formal-constraint plugin boundary | `unit` |
| R2I evidence | `pytest -q tests/test_reproduction.py tests/test_reproduction_integration.py tests/test_evaluation_r2i.py` | four-tier report (adversarially reviewed over three cycles), offline gold-corpus evaluator | `unit` + `integration` |
| Release evidence | `maya release evidence --pytest-report … --adversarial-dir … --out …` | machine-readable record from real inputs; no guessed counts; redaction guard | `release` |
| Workbench UI | `pytest -q tests/test_workbench_ui.py` | four read-only run endpoints plus structured browser panels; DOM-free assertions and a Playwright-gated smoke test | `unit` + `ui` |
| Run-evidence corpus | `pytest -q tests/test_eval_corpus.py tests/test_evaluation.py` | frozen corpus hash and drift refusal, explicit human labels, Wilson intervals on every rate, per-family/per-repo splits, human judgement separated from self-report, CLI build/validate/score | `unit` |
| Neural + memory recall | `pytest -q tests/test_neural_memory.py` | content-addressed provider-scoped embedding cache (tamper/dimension/bound checks), typed provider failure, recall gates (stale/retracted/unconfirmed/expired), budget, redundancy, salience ordering, neural degradation, CLI pack | `unit` |
| Agentic environment + history | `pytest -q tests/test_environment_brief.py` | bounded brief from the environment spec, orientation injection, CLI surface, read-only `git_history` through the gateway (search, path filter, invalid limit) | `unit` |
| Research evidence quality | `pytest -q tests/test_research_evidence_quality.py` | version-bound citations, typed disagreements, paper status alerts, migration 0011 | `integration` |
| Signed run bundles | `pytest -q tests/test_runner_bundles.py tests/test_attestation.py` | sign/verify/import with named key, verify-time HMAC, swapped-envelope rejection | `unit` |
| Live-model benchmark | `pytest -q tests/test_eval_live.py` | 25-task internal seed corpus, offline dry-run, hard spend cap, evidence-based rates | `unit` |
| Parallel discovery | `pytest -q tests/test_role_orchestrator.py` | opt-in bounded parallel payloads with ordered sequential publication | `unit` |
| Model providers | `pytest -q tests/test_provider_adapters.py tests/test_model_platform.py tests/test_provider_wiring.py` | request/response wire shapes for all three adapters, structured-output degradation, cache and tool-result correctness, bounded SSE, typed refusals/blocks/quotas, streaming deltas, gateway accounting | `unit` (fake transports) |
| Real-model smoke | opt-in, protected job with low-privilege key and cost cap | real structured output and tool-call quality | `model-smoke` (manual approval) |
| Platform | Linux non-root first; Windows/macOS only if advertised | cross-platform behavior | `platform` (future) |

## Release artifact fields

A release summary must record: commit SHA, Python version, dependency lock,
exact test command, collection count, pass/fail/skip counts, and the CI run URL.
Never report "all tests pass" from a partial run. The internal adversarial
audit (`docs/audit-phase-6.md`) remains explicit that it used scripted models,
did not execute experiment runs, did not kill a worker mid-agent, and was not a
penetration test.

## Known unverified areas

- Real-model end-to-end task quality and prompt-injection resistance.
- Worker crash *during each workflow state* with resume/idempotency; DB
  durability under SIGKILL is tested, mid-agent termination is not.
- Non-Linux platforms and hosted multi-user deployment.
- cgroup-backed process/memory/CPU enforcement end-to-end in a task run: the worker
  now opts into a verified cgroup v2 pids scope and routes isolated profiles through
  a populated `RuntimeWorkspace` + `BackendCommandRunner`, but this host has no cgroup
  v2 delegation and no OCI runtime, so those paths are covered only by fake-root and
  fake-OCI unit tests.
- Real host-canary/secret isolation and limit read-back inside an actual rootless
  container. A bounded `MAYA_OCI_SMOKE=1` probe exists and the profile stays unavailable
  until it passes; it has not been run here.
- Neural embeddings were exercised only with a deterministic provider double, not a
  live embedding endpoint; the cache is content-addressed by text, so a provider
  that changes weights under the same model name keeps serving old vectors.
- Native provider adapters (OpenAI strict schema + SSE + tool calls, Anthropic
  `output_config` + cache breakpoints + SSE, Gemini `responseSchema` + function
  responses + SSE), pluggable embeddings/RRF, optional Tree-sitter parsing and MCP stdio
  transport are implemented and covered with fake transports; no live provider, OCI runtime or
  third-party MCP server was exercised. See `IMPLEMENTATION_STATUS.md`.

## 2026-11-30 end-to-end QA pass (partial, this VM)

The product was exercised through the CLI on an isolated local-filesystem home
with a fixture repository and the offline evaluation harness; live providers,
OCI and hosted paths were excluded. Defects fixed in that pass: evaluation temp
roots on shared filesystems, experiment approve/revoke attribute errors, task
approvals accepting only run ids, blocked runs exiting 0 without a summary,
attestation verification ignoring `MAYA_SIGNING_KEY`, signed-bundle sidecars
failing `check-bundle`, missing-path attestation/proof checks returning `ok`,
and unread POST bodies desyncing keep-alive error responses.

Focused regression command after the fixes:

```
TMPDIR=/dev/shm/maya-tmp python -m pytest -q \
  tests/test_attestation.py tests/test_verification.py \
  tests/test_verification_evidence.py tests/test_eval_live.py \
  tests/test_eval_corpus.py tests/test_experiments.py \
  tests/test_experiment_comparison.py tests/test_experiment_stats.py \
  tests/test_task_cli.py tests/test_task_workflow.py tests/test_task_budget.py \
  tests/test_cli.py tests/test_runner_bundles.py tests/test_evaluation_r2i.py \
  tests/test_research_cli.py
```

Result: 160 passed, 0 failed; `python -m compileall -q src` exit 0. That was a
partial run.

### Full-suite result after the second audit pass (2026-11-30)

```
971 collected, 964 passed, 7 skipped, 0 failed, 0 errors
```

The suite ran in 22 batches (the full suite OOMs in one process on this host).
The 96 DB-backed files used `TMPDIR=/dev/shm` (local tmpfs); the three files
that must execute a fake OCI client or an LSP binary —
`test_execution_backends`, `test_container_sessions`, `test_lsp_client` — used
`TMPDIR=/tmp`, because the workspace is a 9p mount the SQLite guard refuses and
`/dev/shm` is mounted `noexec`. Every batch exited 0 and the JUnit records were
summed. This split is an environment workaround, not a product setting. The
seven skips are the three opt-in OCI tests (`MAYA_OCI_LIVE` unset), three opt-in
live-model tests (`MAYA_LIVE_MODEL` unset) and the Playwright-gated browser
smoke test; a skip never counts as a pass. `python -m compileall -q src` also
exits 0.

The second audit pass added three regression tests there — malformed bundle
manifests fail closed, malformed attestation manifests are typed failures, and
JSON control-plane responses are secret-scrubbed with the full security
headers — and corrected the two process-containment assertions so an unreaped
zombie is reported as dead while a live descendant is still a failure. Details:
[docs/audit-2026-11-30-second-pass.md](audit-2026-11-30-second-pass.md).

## 2026-12-01 project genesis

New: `tests/test_genesis.py` (36 tests). It covers the deterministic analysis,
all six scaffold templates, path/containment refusal, out-of-order stage refusal,
`ASSUMED`-decision provenance, versioning, the real commit and snapshot pin, the
handoff contract, and the CLI end to end.

The strongest assertions are the ones that execute something: three tests run a
generated scaffold's own declared verification commands in a subprocess and
require exit 0, and the scaffold test re-reads `git rev-parse HEAD` and
`git status --porcelain` to prove the commit is real and the tree is clean.

```
python -m compileall -q src                  # exit 0
1004 collected, 1003 passed, 1 skipped, 0 failed
```

Run in batches, as before: DB-backed files on `TMPDIR=/dev/shm`, and the
exec-dependent files (`test_container_sessions`, `test_execution_backends`,
`test_lsp_client`) on `TMPDIR=/tmp`, because this VM's tmpfs is `noexec` while
its `/tmp` and workspace are 9p and the SQLite guard refuses a shared
filesystem. That split is an environment workaround, not a product setting. The
single skip is the Playwright-gated browser smoke test; a skip is never a pass.

Not exercised here: a live model proposing scaffold files (`MODEL` strategy), and
any container isolation. Neither is claimed.

## 2026-12-01 model-assisted scaffold strategy

New: `tests/test_genesis_model.py` (18 tests). It covers the proposal boundary
(unsafe, absolute, tool-directory, reserved, duplicate, over-count and
over-budget refusals; fenced-JSON and `structured` answers), the prompt and
closed schema, a provider wired through the **real** `ModelGateway` (invocation
recorded `SUCCEEDED`, and `FAILED` on a typed provider error), fail-closed
behaviour with no key (no provider request, no invocation row), and the service
pipeline: `MODEL` scaffolds, commits a real 40-character SHA, pins a snapshot,
records per-file `MODEL` provenance plus a hash-only `SCAFFOLD_PROPOSAL`
artifact, and blocks with `blocked_reason` without creating the target directory
when no proposer exists or the proposal is invalid.

```
python -m compileall -q src                  # exit 0
1028 collected, 1027 passed, 1 skipped, 0 failed   (99 top-level test files)
6 collected, 0 run, 6 skipped                      (tests/integration, gated)
```

Run in batches, as before: DB-backed files on `TMPDIR=/dev/shm`, and the
exec-dependent files (`test_container_sessions`, `test_execution_backends`,
`test_lsp_client`) on `TMPDIR=/tmp`, because this VM's tmpfs is `noexec` while
its `/tmp` and workspace are 9p and the SQLite guard refuses a shared
filesystem. Every batch exited 0. The single skip is the Playwright-gated
browser smoke test; the six integration skips are the opt-in OCI and live-model
harnesses. A skip is never a pass.

Not exercised here: a **live** provider proposing scaffold files. The tests use
a scripted provider through the real gateway, so the wire contract, refusal
path and accounting are verified, but model output quality is not. No spend was
incurred and no live-model claim is made.

## 2026-12-06 end-to-end product pass

Fresh-eyes audit of the whole product, driven through the real CLI on a fresh
`MAYA_HOME`, plus a source review of genesis analysis, change impact and the
first-run paths. Five user-visible defects were found and fixed; each has a
regression test.

```bash
# DB-backed files: local tmpfs, because this VM's workspace and /tmp are 9p
# and the SQLite guard refuses a shared filesystem.
TMPDIR=/dev/shm python -m pytest -q \
  --ignore=tests/test_execution_backends.py \
  --ignore=tests/test_lsp_client.py \
  --ignore=tests/test_container_sessions.py
# exec-dependent files: this VM's tmpfs is mounted noexec.
TMPDIR=/tmp python -m pytest -q \
  tests/test_execution_backends.py tests/test_lsp_client.py tests/test_container_sessions.py
```

Result (JUnit counts summed):

```
1040 collected, 1033 passed, 7 skipped, 0 failed, 0 errors
```

`python -m compileall -q src` exits 0. The seven skips are the opt-in OCI and
live-model harnesses and the Playwright-gated browser smoke test; a skip is never
a pass.

| Defect | Cause | Fix | Test |
|---|---|---|---|
| The README's first command failed on a fresh install | `genesis start` resolved a project before reading the idea, so a home with no project raised "No project exists yet" | `cli/genesis_commands.py::_project_for_start` creates the owning project only when none exists | `tests/test_genesis.py::test_cli_genesis_start_works_on_a_fresh_home` |
| A requirement after ", and ..." vanished from the spec | the fragment splitter left the conjunction attached, and "and ..." is not a behaviour verb | `_FRAGMENT_LEAD` strips a leading conjunction before classification; the verb lexicon gained the verbs it was missing (`print`, `compute`, `publish`, ...) | `tests/test_genesis.py::test_a_requirement_after_a_comma_and_conjunction_is_kept` |
| Generated prose was ungrammatical and titles truncated mid-phrase ("... And Prints A") | every word was title-cased and the title was cut at the character cap; requirements were interpolated verbatim | sentence-cased titles cut at a clause boundary; `verb_phrase`/`user_story` turn "Tracks expenses" into "track expenses" | `tests/test_genesis.py::test_requirements_are_phrased_as_grammatical_english` |
| `impact analyze --changed src` reported 0 affected files | only exact snapshot-relative file keys matched | a directory prefix expands to the indexed files beneath it, with a note; an exact file stays exact | `tests/test_impact.py` (3 tests) |
| The package version disagreed with `maya --version` | `pyproject.toml` hardcoded `0.1.0` while `version.py` said `0.5.0` | version is dynamic from `mayaworkbench.version.MAYA_VERSION` | verified with `importlib.metadata` |

Also corrected: a repository-map limitation string read "standard-library AST ;
every other language...", and `maya task run` now returns the same "run `maya
task start` first" hint that `status` and `approvals` already gave.

Not exercised here: a live model provider, rootless OCI isolation and hosted
tenancy. None is claimed.

## 2026-12-08 second end-to-end audit

A fresh read of the documentation and every module, plus a real-CLI walkthrough
on fresh `MAYA_HOME`s (init, the complete genesis pipeline, repository, snapshot,
index, inspect, issues, search, symbol, ask, impact, research/claims/mapping,
memo, memory, skills, connectors, workspace, experiments, evaluation, runner,
task/worker, API on loopback, doctor). All 178 argparse leaf commands were parsed
and invoked under a timeout; every error path sampled emitted the documented
`{"error","code","hint"}` envelope. Seven defects were fixed, each with a
regression test.

```bash
# Run per file with one JUnit report per file, because the full suite is memory
# heavy on this host. DB-backed files use tmpfs; exec-dependent files use /tmp.
TMPDIR=/dev/shm python -m pytest -q <file> --junitxml=<report>
TMPDIR=/tmp python -m pytest -q \
  tests/test_execution_backends.py tests/test_container_sessions.py \
  tests/test_lsp_client.py
```

Result over the 99 unit files (JUnit counts summed): **1044 collected, 1043
passed, 1 skipped, 0 failed, 0 errors**. Six env-gated integration probes (three
OCI, three live model) were not enabled; together with the Playwright-gated
browser smoke test they are the same seven skips as the previous pass.

| Defect | Cause | Fix | Test |
|---|---|---|---|
| Scaffolding `--overwrite` into an existing Git repository committed the user's untracked files, including a `secret.txt`, into "Initial scaffold from a project idea" | `git init` is a no-op in an existing repository and `_initial_commit` used `git add -A` over the whole tree | refuse a target containing `.git` before writing; repeat the check in `_initial_commit`, stage only the scaffold's paths and warn only about them | `tests/test_genesis.py::test_scaffold_refuses_to_commit_an_existing_repository`, `::test_scaffold_commit_stages_only_scaffold_files` |
| Kind detection matched signal substrings (`ui` in "builds", `spa` in "space", `api` in "capital") | plain substring test | word-boundary matching with plural/inflection affixes | `::test_kind_signals_match_words_not_substrings`, `::test_kind_signals_still_match_plurals_and_inflections` |
| `ask --budget 0` / `model route explain --token-budget 0` silently fell back to the default budget | `value or default` | `is not None`, with an explicit refusal for zero | `tests/test_qa.py::test_zero_token_budget_is_refused_rather_than_defaulted`, `tests/test_model_platform.py::test_route_explain_refuses_a_zero_token_budget` |
| `genesis start` input errors used `SystemExit(str)` and skipped the JSON error envelope | untyped error path, including file reads | `UsageError`, with the read wrapped | `::test_genesis_start_input_errors_use_the_json_error_envelope` |
| `scaffold --overwrite` chmod 0755 existing directories in the target | chmod loop walked the whole target | normalise only the root and newly created directories | `::test_overwrite_does_not_change_existing_directory_permissions` |
| `model list` showed the provider as "primary" instead of its family | `hasattr(spec, "provider")` fallback on a model with no such field | show `spec.mode`, drop the duplicate `mode` column | `tests/test_model_platform.py::test_model_list_shows_the_provider_family_not_its_name` |
| Generated `.gitignore` did not ignore `.env` | template omission | ignore `.env`/`.env.*`, keep `.env.example` | `::test_generated_gitignore_excludes_local_secret_files` |

Not exercised here: a live model provider, rootless OCI isolation and hosted
tenancy. None is claimed.
