# MayaWorkbench wiki

Dated decisions and tribal knowledge. This is a historical record, not a claim about
current code; each code claim cites the commit or date it was true.

- [Build history](build-history.md) — upgrade packages implemented 2026-11-21, what was
  verified, and what remains deliberately absent.
- [Execution trust decisions](execution-trust.md) — why `RLIMIT_NPROC` was removed, why
  isolated profiles fail closed, and what a container backend does and does not prove.
- [Performance measurements](performance.md) — cold vs warm incremental indexing numbers
  and the cache invalidation strategy.
- [Engineering Workbench refined direction](../ideas/engineering-workbench.md) — 2026-11-21
  sharpened full-product scope, assumptions, and explicit "Not Doing" list.
- ADRs 0012–0014 in `../adr/` — dated decisions on execution trust, the index cache, and
  multi-language adapters.
- [Rigorous end-to-end audit](../audit-end-to-end.md) — 2026-11-21 fresh-eyes review,
  seven defects found and fixed, 82/82 adversarial probes, mid-repository flow.
- [2026-11-22 audit remediation](audit-2026-11-22-remediation.md) — working plan and
  dated decisions for the two 2026-11-21/22 audit fix packages and the R2I evidence package.
- [R2I evidence package spec](../spec-r2i-evidence-package.md) — four-tier reproducibility
  reporting and offline evaluation design, shipped 2026-11-22.
- [Launch-readiness spec](../spec-launch-readiness.md) and [release gates](../release-gates.md)
  — release evidence and opt-in live integration harnesses (2026-11-22).
- [Evaluation-integrity spec](../spec-evaluation-integrity.md) — frozen harness,
  extra method probes and the formal-constraint plugin boundary (2026-11-22).
- [Workbench UI spec](../spec-workbench-ui.md), [Research evidence quality spec](../spec-research-evidence-quality.md),
  [Signed run bundles spec](../spec-signed-run-bundles.md), [Real-model eval spec](../spec-real-model-eval.md),
  [Parallel discovery spec](../spec-parallel-discovery.md), [LSP client spec](../spec-lsp-client.md),
  [MLflow connector spec](../spec-mlflow-connector.md) — final audit packages (2026-11-22).
- [2026-11-23 audit remediation](audit-2026-11-23-remediation.md) — per-finding status,
  evidence and remaining work for the Trustworthy Runtime + Verification package
  (sanitized snapshot, evidence-based capability probe, one runtime for the whole
  lifecycle, baseline parity, CPU split, hermetic tests, local API contract).
- [ADR 0015](../adr/0015-trustworthy-runtime-and-verification-release.md) — the dated
  decision record for that package and the product-freeze reconciliation.
- [ADR 0016](../adr/0016-container-owned-sessions-and-environment-provisioning.md) —
  container-owned sessions (retained container, per-session marker, generated
  terminator) and the immutable environment spec/provisioner with its network gate
  and truthful inventory.
- [ADR 0017](../adr/0017-model-provider-hardening.md) — provider-correct structured
  output, parameter adaptation, cache/tool semantics, hybrid streaming and honest
  failure/usage accounting for the OpenAI-compatible, Anthropic and Gemini adapters.
- [Phase 7 report — measured alpha](../phase-7-report.md) — a frozen, hash-pinned
  corpus of real run evidence and an honest scorecard (Wilson intervals,
  per-family splits, supervision and cost per verified task).
- [Phase 8 report — associative recall, cached neural retrieval, environment
  awareness and history access](../phase-8-report.md) — provider-scoped
  embedding cache with fail-closed ranking, budgeted memory recall with explicit
  exclusions, an environment brief injected into orientation, and a read-only
  `git_history` tool.
- [Release evidence 2026-11-23](../reports/test-run-2026-11-23.json) — machine-readable
  full-suite record (834 collected, 827 passed, 7 skipped, 0 failed) with the JUnit XML
  beside it.
- [Second end-to-end audit 2026-11-30](../audit-2026-11-30-second-pass.md) — six
  defects found and fixed at the evidence, API, storage, execution and merge
  boundaries, with the full-suite count (971 collected, 964 passed, 7 skipped,
  0 failed) and the environment split used to obtain it.
- [2026-12-06 end-to-end product pass](../test-matrix.md#2026-12-06-end-to-end-product-pass) —
  fresh-install genesis, generated-spec prose, directory change-impact and the
  single-sourced package version, found by driving the real CLI (1040 collected,
  1033 passed, 7 skipped, 0 failed).

### 2026-12-01 — greenfield genesis, as a bridge rather than a second pipeline

**Decision.** Add project genesis (idea -> specification -> plan -> scaffold ->
pinned snapshot -> contracted task), and make the scaffold end by producing a
real commit and an *ordinary* task contract.

**Why not a bespoke generator.** The workbench's value is that a change is
verified against declared checks. A generator that produced files and declared
itself successful would be the exact failure mode this product exists to remove.
So genesis only supplies the thing the pipeline structurally lacked — a first
commit — and then reuses every existing gate.

**Why the deterministic path is primary.** A spec that exists only inside a model
response cannot be reproduced, diffed or audited, and a machine with no provider
key would get nothing. `genesis/analysis.py` is model-free and pure, so the same
idea yields the same specification twice. A model is an optional enrichment, not
a dependency.

**Why unanswered questions become assumptions.** Proceeding silently produces a
specification that looks complete and is not. `GenesisDecision` refuses to
construct an `ASSUMED` decision without a rationale, so the gap is durable and
visible.

**Why scaffold commands must pass immediately.** The first handoff declares the
plan's commands as its verification checks. If the scaffold did not already
satisfy them, the very first verification claim in a new project would be false.
Tests execute those commands rather than asserting they exist.

**Consequence.** Greenfield projects are now indistinguishable from existing ones
after handoff: same contract, same approvals, same tool gateway, same evidence
bundles. No new trust boundary was introduced.

### 2026-12-01 — the MODEL scaffold strategy: bodies, never authority

**Decision.** Wire a real provider into `--strategy MODEL` instead of leaving the
strategy as rails with no producer.

**Boundary.** The provider supplies file *bodies* only. Paths are validated as
normalised repository-relative paths, the four provenance documents
(`README.md`, `SPEC.md`, `PLAN.md`, `.gitignore`) are always rendered locally, and
the proposal must fit the template path's file-count and byte budgets. A
proposal that breaks any of those is refused whole; it is never truncated or
silently repaired.

**Why fail before spending.** The proposer reads `gateway.status()` first. A
machine with no provider key blocks the genesis with a recorded reason and makes
no call, so a missing key can never become a failed run that looks like a model
quality problem.

**Why prove the producer, not the label.** The tests drive a scripted provider
through the real `ModelGateway`, so the closed schema, the invocation accounting
and the refusal path are exercised. Model output quality is explicitly not
claimed: no live call is made in this environment. The scaffold records per-file
`MODEL` origin plus a `SCAFFOLD_PROPOSAL` artifact of path/bytes/sha256, so the
provenance survives even when the bodies are later edited.
