# MayaWorkbench

**Repository intelligence you can audit.** MayaWorkbench pins an immutable
snapshot of a Git repository, builds a deterministic index of what it could and
could not understand, and then answers questions, maps research claims to code,
and runs bounded engineering tasks — with every claim traceable to a file, a
line range, and a quote that code has re-checked.

It is not another chat window bolted onto your repository. It is the layer that
decides what an AI is allowed to see, what it is allowed to do, and what it is
allowed to claim.

<p>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white">
  <img alt="1091 tests passing" src="https://img.shields.io/badge/tests-1091%20passed-brightgreen">
  <img alt="One runtime dependency" src="https://img.shields.io/badge/runtime%20deps-1%20%C2%B7%20pydantic-blue">
  <img alt="Alpha" src="https://img.shields.io/badge/status-alpha-orange">
  <img alt="Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-lightgrey">
</p>

Local-first · no account · no telemetry · one runtime dependency (`pydantic`) ·
Python 3.11+ · SQLite + Git

---

## The problem: agents grade their own homework

Coding agents routinely claim more than they can prove: *"I implemented X"*,
*"tests pass"*, *"this function is used here"*. The failure is structural, not a
prompting accident. The model is asked to do the work **and** grade it, using
context that was never pinned and evidence that was never checked.

MayaWorkbench makes the division of labour explicit:

| Job | Who does it |
| --- | --- |
| Decide what to read | Deterministic retrieval over a pinned snapshot |
| Decide what is true | Code: verified citations, declared checks, hash-bound evidence |
| Decide to ship | **You** |

Everything else in the product follows from that split.

## What makes it different

**1. Pinned, not "whatever is on disk now."**
Every answer, mapping and task run is bound to a resolved commit — or to an
explicitly captured working tree with a patch artifact and untracked-file
manifest. The identity is exact:
`"<commit[:12]>"` or `"<commit[:12]>+patch:<patch_hash[:12]>"`, where
`patch_hash = sha256(git diff bytes || 0x00 || untracked manifest JSON)`.
The same identity always describes the same bytes, and a stale worktree
snapshot is refused rather than silently re-read.

**2. Coverage is labelled — including failure.**
Python gets AST-level symbols, imports, calls, inheritance and decorators with
`FULL` coverage. JavaScript, TypeScript, Go, Rust and the C family get bounded
declaration/import/call discovery with `PARTIAL` coverage and `LOW`/`HEURISTIC`
provenance, upgraded to a real concrete syntax tree when the optional
Tree-sitter extras are installed. Everything else is honestly `LEXICAL_ONLY`.
Parse failures become `PARSE_ERROR` issues; secret-looking files, binaries,
oversized files and gitignored paths become visible `IndexIssue` rows. Nothing
is swallowed to make a coverage number look better.

**3. Citations are verified by code, not by vibes.**
A model answer is accepted only if **every** citation's path is in the retrieved
context, its line range lies inside a retrieved span, and its quote appears
verbatim in those lines. Otherwise the answer is withheld and recorded as
`CITATIONS_REJECTED`. The same authority re-verifies claim quotes, patch
contents and evidence bundles.

**4. The model proposes; the system disposes.**
Model output is a proposal. Tool calls travel through a single gateway with
typed capability grants, hash-bound single-use approvals, a closed path policy
and an argv-only command runner. Finish is a request, not a verdict: the
application runs the task's declared checks before a run may move to review, and
the model cannot add, skip or edit a check.

**5. Outcomes are measured, not demoed.**
A frozen corpus of real evidence bundles, labelled by a human, reports
verified-completion rate with a Wilson 95% interval, supervision minutes,
verified tasks per human hour, cost per verified task, per-family and per-repo
splits — with failures kept in the denominator and unmeasured values reported as
unmeasured.

## How it works

```mermaid
flowchart LR
  A[Git repository] --> B[Pinned snapshot]
  B --> C[Deterministic index<br/>coverage labelled]
  C --> D[Retrieval pack]
  D --> E{What you need}
  E --> F[Grounded answer]
  E --> G[Claim → code matrix]
  E --> H[Bounded task run]
  H --> I[Declared checks]
  F --> J[Verified citations]
  I --> K[Hash-bound evidence bundle]
  G --> K
  J --> K
  K --> L[Decision you own]
```

One project model runs through all of it: `project → repo → snapshot → index →
evidence → task → verification → bundle`. Research documents, claims, mappings,
task runs and scorecards all speak the same snapshot and evidence vocabulary, so
artifacts from one stage are usable as evidence in the next.

## A tour of the workbench

### Start a project from an idea

```bash
maya genesis start "a CLI that tracks expenses, stores them locally, and prints a monthly summary"
maya genesis answer <slug> 1 --answer "add, list, delete, summary"
maya genesis answer <slug> --assume "standard library only, no third-party dependencies"
maya genesis spec <slug> --show
maya genesis plan <slug> --show
maya genesis scaffold <slug> --path ./expenses
maya genesis handoff <slug>
```

Or the whole pipeline in one call:

```bash
maya genesis run <slug> --path ./expenses --assume "standard library only"
```

This is the greenfield counterpart to pinning an existing repository. A task needs
a snapshot, and a snapshot needs a commit — so a brand-new project needs something
to create the *first* commit. Genesis does exactly that and nothing more:

1. **Read the idea.** Deterministic analysis extracts requirements, detects the
   project kind (CLI, API, web app, library, automation, ML experiment), and
   records its evidence. No model required.
2. **Ask what the idea does not say.** Clarifying questions are generated from the
   gaps. A question you skip becomes an `ASSUMED` decision with a recorded
   rationale — never a fabricated requirement.
3. **Write a specification and a plan.** Versioned, hash-addressed, reviewable
   Markdown with numbered acceptance criteria (`AC1`, `AC2`, …).
4. **Scaffold a real tree.** A declared, standard-library-only skeleton plus
   `SPEC.md`, `PLAN.md` and a README, committed as a real 40-character commit and
   pinned as a snapshot.
5. **Hand off to the ordinary pipeline.** The result is a normal repository with a
   normal `TaskContract` whose verification checks are the plan's own commands.
   From that point on, generated code gets exactly the same scrutiny as
   hand-written code — no special path, no weaker gate.

The scaffold's central promise is falsifiable: its declared verification commands
must actually pass immediately after it is written, and the test suite runs them.
Six project kinds are covered; anything else scaffolds as a Python package.

If you have a model provider configured, `--strategy MODEL` asks it for the
implementation files instead of using the declared template:

```bash
maya model status                      # is a provider configured and callable?
maya genesis scaffold <slug> --path ./expenses --strategy MODEL
```

The provider only proposes file *bodies*. Paths are validated as normalised
relative paths, `README.md` / `SPEC.md` / `PLAN.md` / `.gitignore` stay locally
rendered, and the proposal must fit the same file and byte budget as a template.
An over-budget, unsafe or duplicate path blocks the scaffold with a recorded
reason and writes nothing; a missing provider blocks before any paid call. The
model's files are then committed, pinned and verified by the same pipeline as
hand-written code — being model-authored is not a verification shortcut.

### Pin the ground truth

```bash
maya init --project research
maya repo add /path/to/repository
maya snapshot create                    # pins the current commit
maya snapshot create --include-working-tree   # or freeze uncommitted work on purpose
```

Indexing reads the snapshot, never the live checkout. Your working tree is never
modified, and the patch is stored as a content-addressed artifact.

### Understand a repository — honestly

```bash
maya index
maya inspect                       # repository map, languages, coverage, issues
maya issues                        # what was skipped, truncated or failed to parse
maya search "attention mask"       # lexical, exact, regex or symbol search
maya symbol show CausalAttention.forward
maya impact analyze --changed src/attention.py   # files, tests and symbols affected
```

- BM25 lexical, exact and regex retrieval, plus symbol lookup and graph-aware
  context packing with a revision, exclusion list and token estimate.
- Optional damped Personalised PageRank and a deterministic submodular-coverage
  packer beside the greedy baseline.
- Content-hash incremental reindexing: unchanged files reuse prepared rows, and a
  re-index that fails leaves the previous index intact.

### Ask questions that cannot bluff

```bash
maya ask "Where is the causal mask applied?"
```

Without a model, `maya ask` returns a deterministic evidence digest
(`NO_MODEL`) with verified retrieval citations — useful, honest, and free. With
a model configured, the answer is synthesised but still citation-checked against
the retrieved spans; a failed citation withholds the answer rather than shipping
it with a footnote.

Every stored answer records the question, the snapshot, the retrieval pack, the
model invocation (provider, model, tokens, latency, cost basis — never the prompt
or the key), each citation's validation result and a final status:

| Status | Meaning |
| --- | --- |
| `ANSWERED` | Model answer, every citation verified |
| `ANSWERED_WITH_UNCERTAINTY` | Verified citations, but the model declared uncertainty |
| `NO_MODEL` | No model call; deterministic evidence digest only |
| `INSUFFICIENT_EVIDENCE` | Retrieval found nothing worth answering from |
| `CITATIONS_REJECTED` | Model answer withheld because a citation failed verification |
| `MODEL_UNAVAILABLE` | A model was requested but could not be used |
| `FAILED` | Provider error or schema-invalid output; nothing presented as an answer |

### Turn a paper into mapped, reviewed claims

```bash
maya research add paper.pdf --project research     # or .md/.txt, --url or --doi
maya research extract <document>                   # deterministic; --model is explicit
maya research claims --project research
maya map run --project research                    # claim-to-code matrix with verified spans
maya map matrix --project research
maya research memo --project research --out memo.md
```

- Document versions are immutable; URL and DOI fetches are SSRF-guarded and
  address-pinned.
- Extraction is deterministic by default. Passing `--model` is an explicit
  choice, and a model may only adjudicate among discovered code spans — invalid
  verdicts are refused.
- Every explicit claim quote is re-verified against the stored extracted text.
  `PRESENT` requires the claim's declared signals in executable code inside a
  definition-level span.
- Six typed claim kinds, a claim DAG with cycles and conflicts, typed
  cross-source disagreements with append-only resolution, and paper
  status/correction/retraction alerts.
- Reproducibility readiness is a multi-dimensional heuristic over six weighted
  factors that suppresses an overall value when too little is known.

### Run one bounded engineering task

```bash
maya task create --goal "Change count_tokens to a single split" \
  --allow-path utils.py --network ALLOW_WITH_APPROVAL
maya task start <task>
maya task approve <approval>
maya task run <task>
maya task diff <run>
maya verify run <run>
maya verify bundle <run> evidence/
maya verify check-bundle evidence/
maya task finish <run> --accept --reason "reviewed by me"
```

- An 18-state, backend-owned orchestrator with durable worker execution, leases,
  pause/resume/cancel and a fixed role DAG with typed handoffs.
- A detached worktree, scoped file tools, typed capability grants and an
  argv-only runner. `ALLOW_WITH_APPROVAL` is an explicit opt-in; the default
  `DENY_BY_DEFAULT` refuses to start a command on a host where a network
  namespace cannot be established and verified.
- Declare what must be executed at task creation — verification never invents a
  check:

  ```bash
  maya task create --goal "Add count_occurrences" --allow-path recipes.py \
    --acceptance "counts matching items" \
    --check 'python -m pytest tests/test_recipes.py -q' --check-criteria AC1 \
    --invariant 'forward_smoke:module=model,callable=Model,shape=1x4x32'
  ```

- When a check fails and repair budget remains, the model receives a typed
  `REPAIR_REQUIRED` payload with the check, exit code, failing test ids and
  bounded output. A broken checker produces a limitation, not a repair prompt.
- `task finish --accept` requires a verification report and refuses a
  `REJECTED`, `BLOCKED` or `INCONCLUSIVE` decision unless `--override` is passed
  with a reason — recorded as a limitation and an event. The report is never
  rewritten.

### Prove what happened

```bash
maya verify run <run>          # append-only attempt: baseline vs candidate
maya verify show <run>
maya verify report <run> --out report.md
maya verify attest evidence/            # HMAC key from MAYA_SIGNING_KEY
maya verify check-attestation evidence/
maya verify proof <run>        # .maya-proof.json envelope
maya verify mutation
maya verify security
```

- Declared checks, baseline comparison and regression classification over real
  executions on the same host and interpreter.
- Structural test-integrity checks that flag deleted/skipped tests, reduced
  assertions, tautologies, inflated tolerances and config weakening — as
  warnings with explicit blind spots, never as a semantic proof.
- Mutation probes, method-scoped mathematical property invariants and a
  deterministic security report.
- Hash-verified evidence bundles that an independent `check-bundle` re-computes;
  optional HMAC-SHA256 attestation with a user key, and `.maya-proof.json`
  envelopes with an explicit CI identity.
- `maya release evidence --pytest-report … --adversarial-dir …` assembles a
  release record from real inputs — never guessed counts.

### Measure outcomes instead of vibes

```bash
maya eval corpus build runs/ --out corpus.json --name alpha-runs \
  --judgements labels.json          # task_id -> human_decision, human_minutes, family, repo
maya eval corpus validate corpus.json
maya eval score --corpus corpus.json --out scorecard/
```

A scorecard reports verified-completion rate with a Wilson 95% interval,
supervision minutes, verified tasks per human hour, median and per-verified-task
cost, human agreement with the system's own verdict, and a separate rate for
every family and repository. A bundle that changed since the corpus was frozen is
an error, not a newer result. Human labels come from a judgements file — the tool
measures them, it does not sense them.

For causal claims rather than descriptive ones, the experiment lab supports
pre-registered, content-hashed protocols, paired and Welch tests, Hedges' *g*,
Holm correction, sample-size/power planning and reproduction bundles. The
internal benchmark corpus, provider profiles, safety seed corpus and R2I
evaluation are measurements of this system — not a claim about model quality.

### Keep execution claims falsifiable

```bash
maya runner doctor       # what this host can actually enforce, per limit
maya runner profiles     # trust profiles and their availability
```

Limit enforcement is reported **per limit**, with the mechanism and the
requested/observed values: `wall_time`, `cpu_time`, `cpu_quota`, `memory`,
`process_count`, `file_size`, `open_files`. Host rlimits are applied inside the
child and read back with `getrlimit`; the container backend reads effective
cgroup values back from inside the task container. The aggregate
`limits_enforcement` is derived from those results. Controller names alone are
never reported as enforcement. `RLIMIT_NPROC` is deliberately not used, so the
base runner reports `process_count: unsupported` unless a writable cgroup v2
scope is created and read back, or a probe-verified rootless container applies
`pids.max`.

### Supervise locally, not in the cloud

```bash
maya api serve                     # loopback JSON control plane + event stream
maya api health
```

A stdlib HTTP server on `127.0.0.1` exposes a thin, read-mostly truth surface: a
durable NDJSON event stream, task controls, plan and approval review, a
verification/evidence view, a diff view and an experiment comparator. It has no
authentication and no multi-tenancy — it is a local supervision surface, and it
must never be exposed to a network.

## Quickstart

Python 3.11+ and Git are required.

```bash
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/maya --version
```

Then, in an existing repository:

```bash
maya init --project research
maya repo add .
maya snapshot create
maya index
maya inspect
maya ask "Where is the causal mask applied?"
maya issues
```

Optional extras, each a real capability and never a hidden requirement:

| Extra | Install | What it adds |
| --- | --- | --- |
| Better PDFs | `pip install -e ".[pdf]"` | `pypdf` font/`ToUnicode` handling; the builtin parser stays the fallback |
| Real CST parsing | `pip install -e ".[treesitter]"` | Tree-sitter grammars for JS/TS/Go/Rust, `HIGH` confidence instead of regex heuristics |
| Dense vectors | `pip install -e ".[embeddings]"` | Numerical acceleration for provider-backed embeddings; the deterministic hashing adapter needs nothing |

## Bring your own model

Nothing is sent anywhere until you configure a provider. Keys are read from the
environment, never stored in `config.json`, never logged, and never forwarded to
another provider.

```bash
maya config set data_policy=BYOK_REMOTE_MODEL
maya config set model.provider=openai_compatible
maya config set model.model=gpt-4.1-mini
maya config set model.base_url=https://api.openai.com/v1
export MAYA_MODEL_API_KEY=...      # stays in your environment
maya model status                  # whether calls are permitted, and why
```

| `model.provider` | Key from environment | Works with |
| --- | --- | --- |
| `openai_compatible` | `MAYA_MODEL_API_KEY` | OpenAI, vLLM, llama.cpp, Ollama, LM Studio and compatible gateways |
| `anthropic` | `MAYA_ANTHROPIC_API_KEY` | Anthropic Messages API |
| `gemini` | `MAYA_GEMINI_API_KEY` | Google Gemini API |
| `local_openai_compatible` | optional | A keyless loopback endpoint under `LOCAL_ONLY` |

All adapters support native tool calling, structured output and streaming —
buffered via `generate(stream=True)` and incrementally via `provider.stream`.
They degrade structured output one step at a time when a model rejects a schema,
honour a bounded `Retry-After`, distinguish authentication, quota, context-length,
content-filter and refusal outcomes, and never present a refusal or blocked
response as an answer. Token accounting separates cached prompt and reasoning
tokens; cost caveats are stated rather than invented.

Model output remains a proposal. The tool gateway, runner and evidence system are
the authority.

## Execution trust profiles

Command execution always runs under an explicit trust profile. There is no
implicit fallback from a strong profile to a weak one.

| Profile | Status | What it actually does |
| --- | --- | --- |
| `LOCAL_TRUSTED` | Shipped | Runs project code with your OS privileges. **Not a sandbox.** |
| `READ_ONLY_ANALYSIS` | Shipped | Masks the tool gateway to read-only tools and refuses every command before spawn — no OS sandbox needed. |
| `ROOTLESS_CONTAINER` | Experimental | Immutable sanitized source at `/src`, a populated writable overlay at `/work`, cgroup args, no home/socket/secrets. Stays unavailable until a live probe passes, and blocks the task if any control cannot be observed. |
| `REMOTE_MICROVM` | Adapter | Allowlisted endpoint/executor, fail-closed provisioning, no secret forwarding. Needs user-owned infrastructure. |
| `GPU_RUNNER` | Adapter | Same contract, user-provided runner. |

Persistent sessions are container-owned when the container profile is active: the
host runs only the OCI client, and termination signals only that session's
processes. PTY sessions are refused inside a container rather than simulated.
The wall-clock supervisor kills the whole process group in every profile.

`LOCAL_TRUSTED` being honest about itself is the point: the product never calls
host-user privilege a sandbox.

## Where your data lives

Everything is under `$MAYA_HOME` (default `~/.mayaworkbench`):

```
maya.db                  SQLite (WAL, FTS5) — records, indexes, events
config.json              non-secret settings
artifacts/ab/cd/<sha>    content-addressed blobs, verified on read
logs/                    optional structured logs
```

- No telemetry, no cloud account, no hosted backend.
- The database refuses known network filesystems (NFS, SMB, 9p, …) instead of
  pretending WAL locking is safe there.
- Migrations are checksummed, append-only `NNNN_name.sql` files.
- Every persisted record is a strict Pydantic record with `extra="forbid"` and a
  ULID id; `maya schemas export` publishes the versioned JSON Schemas.

## Command reference

Every command supports the global `--json` flag (before the subcommand) for
stable machine-readable output. Errors go to stderr as `{"error", "code",
"hint"}` with stable codes (`USAGE_ERROR`, `NOT_FOUND`, `SNAPSHOT_ERROR`, …) and
exit codes: `2` invalid input, `3` policy refusal, `1` other typed failure,
`130` interrupted.

**Setup, repository and questions**

| Command | Purpose |
| --- | --- |
| `maya init` | Create `$MAYA_HOME`, migrate the database, create a project |
| `maya genesis start\|list\|show` | Record an idea, derive its requirements and clarifying questions |
| `maya genesis answer` | Answer a question, or `--assume` a stated default for every open one |
| `maya genesis spec\|plan` | Store a versioned, hash-addressed specification or implementation plan |
| `maya genesis scaffold` | Write a declared tree, make the first commit, pin a snapshot (`--strategy EMPTY\|TEMPLATE\|MODEL`) |
| `maya genesis handoff` | Turn a scaffolded project into a contracted, verifiable task |
| `maya genesis run` | Do spec → plan → scaffold → handoff in one call |
| `maya doctor` | Check Python, Git, SQLite/FTS5, paths, policy and model config |
| `maya project create\|list\|show` | Manage projects |
| `maya repo add\|list` | Attach local Git repositories |
| `maya snapshot create\|list\|show` | Pin committed or worktree snapshots |
| `maya index` | Index the latest (or a named) snapshot |
| `maya inspect` | Deterministic repository map, coverage and languages |
| `maya issues` | Index issues filtered by kind or severity |
| `maya search` | `--mode auto\|lexical\|exact\|regex`, `--path`, `--symbols` |
| `maya symbol show` | Source, signature, docstring and relationships |
| `maya impact analyze` | Files, tests and symbols affected by a change |
| `maya ask` | Grounded answer or evidence digest; `--no-model`, `--budget`, `--selection` |
| `maya qa list\|show` | Stored question/answer records and citations |
| `maya inspect lsp-definition\|lsp-references\|lsp-hover` | Optional, fail-closed LSP queries |
| `maya env detect\|plan\|doctor\|brief\|spec\|provision` | Detect ecosystems, render argv-only plans, brief the agent, or provision inside a verified runtime |
| `maya events` | Append-only workflow event log |
| `maya config show\|defaults\|set` | Inspect or change configuration |
| `maya model status\|list\|route\|health` | Provider, policy, key presence, callability, routing and health |
| `maya schemas export` | Versioned JSON Schemas for persisted contracts |
| `maya db migrate\|info` | Apply migrations; inspect schema and row counts |

**Research to implementation**

| Command | Purpose |
| --- | --- |
| `maya research add` | Register a file, URL or DOI as an immutable document version |
| `maya research extract` | Deterministic claim extraction; `--model`, `--section`, `--force` |
| `maya research documents\|show\|claims\|claim` | Inspect documents, passages, extracted and authored claims |
| `maya research search\|versions` | Literature metadata search and immutable source versions with status alerts |
| `maya research ocr` | Explicit opt-in OCR into a separate `SOURCE_OCR` artifact |
| `maya research memo` | Source-linked memo and readiness; `--out`, `--deviations` |
| `maya research reproduction` | Four-tier reproducibility report computed from recorded evidence |
| `maya map run\|matrix\|claim` | Map claims to code evidence and inspect the matrix |
| `maya semantic evaluate\|rank\|cache status\|cache clear` | Measure the reranker, rank by cached neural embeddings, inspect the cache |

**Bounded engineering**

| Command | Purpose |
| --- | --- |
| `maya task create\|list\|show\|plan\|roles` | Create a contract; inspect tasks, runs, plans and the role DAG |
| `maya task start\|approve\|deny\|approvals` | Plan the task and grant or refuse single-use approvals |
| `maya task run\|status\|pause\|resume\|cancel` | Execute in the worker and control the run |
| `maya task diff\|review\|finish` | Capture the patch, structurally review it, accept or reject |
| `maya task reliability\|explain-params` | Tool-call reliability and model/routing parameters for a run |
| `maya task cleanup\|export` | Remove the worktree or export a run bundle |
| `maya worker [--once] [--run-id]` | Run the durable task worker process |
| `maya workspace create\|list\|show\|attach\|environment\|graph` | Multi-resource workspace with typed attachments and environment specs |
| `maya skill list\|show\|add\|enable\|disable\|promote\|export\|import\|seed\|run` | Versioned, user-governed reusable skills |
| `maya connector test\|list\|approve\|invoke\|revoke\|mlflow-link` | Read-only external connectors with hash-bound consent |
| `maya runner doctor\|profiles\|export\|import` | Reported runtime enforcement, trust profiles, portable runner bundles |

**Verification, evidence and measurement**

| Command | Purpose |
| --- | --- |
| `maya verify checks\|plan` | List built-in checks; inspect or suggest declared checks |
| `maya verify run\|show\|report` | Run an append-only attempt; inspect or write the report |
| `maya verify bundle\|check-bundle` | Export and independently re-verify an evidence bundle |
| `maya verify attest\|check-attestation` | HMAC-sign a bundle and verify its signature |
| `maya verify proof\|check-proof` | Write and verify `.maya-proof.json` attestation envelopes |
| `maya verify mutation\|security` | Mutation probes and the deterministic security report |
| `maya eval corpus build\|validate\|show` | Freeze real evidence bundles into a hash-pinned, labelled corpus |
| `maya eval score` | Score a frozen corpus with intervals, per-family splits and cost per verified task |
| `maya eval r2i` | Offline claim-extraction and claim-to-code evaluation |
| `maya eval tasks\|run\|providers\|safety\|compare` | Benchmark corpus, gated live run, provider profiles, safety seed corpus, assisted-vs-control |
| `maya experiment create\|list\|show\|plan\|approve\|revoke\|run\|record\|ingest` | Pre-registered experiments and external run ingestion |
| `maya experiment compare\|comparisons\|show-comparison\|bundle\|verify-bundle` | Fixed statistics, reproduction bundles and verification |
| `maya experiment power\|export-adapter` | Sample-size planning and MLflow/TensorBoard export |
| `maya memory add\|list\|show\|confirm\|retract\|delete\|stale\|export` | Provenance-aware, user-confirmed project memory |
| `maya memory audit\|reconcile\|retention\|export-bundle\|import-bundle\|context` | Conflict reports, advisory reconciliation, retention, portable bundles and a budgeted recall pack |
| `maya experience record\|suggest` | Record failed attempts and recall confirmed prior attempts as advice |
| `maya release evidence` | Machine-readable release record from real JUnit and probe inputs |
| `maya api serve\|health` | Local loopback JSON control plane and its health probe |

## Honest limits

These are properties of the current implementation, not TODOs dressed up as
features. The full feature → code → test truth table is
[IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md); these are the headlines.

- **Genesis is a scaffold, not an author.** It produces a specification, a plan
  and a small tree that builds; the acceptance criteria are derived from your
  sentence by keyword and clause heuristics, not by understanding the domain.
  Anything marked `ASSUMED` was not stated by you. The generated project is a
  starting point for verified tasks, not a finished or secure application.
- **Static analysis only.** Dynamic dispatch, `getattr`, string-based imports,
  monkeypatching and framework magic are not resolved; such edges are unresolved
  or `LOW` confidence. Impact analysis is a lower bound, not a proof.
- **Python-first depth.** Full AST coverage is Python. JS/TS/Go/Rust/C-family
  coverage is partial unless Tree-sitter extras are installed; every other
  language is lexical-only and says so in the map.
- **Single-user, local-only.** There is no hosted, multi-tenant or remotely
  exposed service and no authentication. The control plane and UI bind loopback
  and must never be exposed.
- **A non-sandbox is labelled a non-sandbox.** `LOCAL_TRUSTED` is host-user
  privilege. Container isolation is experimental and fail-closed until a live
  probe passes on the host; remote microVM and GPU runners need infrastructure
  you provide.
- **Verification proves only what a declared check exercised.** With no
  functional check declared, the decision is `INCONCLUSIVE`. Baseline comparison
  runs on the same host and interpreter; if the base revision cannot run the
  check, the report says `BASELINE_UNAVAILABLE`.
- **Heuristics are named as heuristics.** Token estimates use
  `chars / 3.6 + 8` unless a provider tokenizer exists. Readiness is a weighted
  heuristic, not a probability. Test integrity is structural, not semantic. The
  independent reviewer is advisory, needs a model, and can never turn a failure
  into a pass.
- **Mapping is snapshot-scoped.** `ABSENT` means "not found in the inspected
  scope" and is downgraded to `UNCERTAIN` when parser coverage or discovery is
  incomplete.
- **Secret handling is best-effort.** Filename patterns and content scans catch
  common cases; they are not secret management. Skipped files are reported,
  never silently dropped.
- **Scorecard labels are supplied, not sensed.** Supervision minutes and human
  decisions come from a judgements file. One corpus measures one arm; a fair
  comparison is a paired run over a shared corpus hash.
- **Neural retrieval is opt-in plumbing.** The dependency-free default is lexical
  hashing; a provider-backed embedding cache is available and content-addressed.
  No learned local model is shipped or claimed.
- **PDF text needs a text layer.** Scanned pages are reported as missing; the
  opt-in Tesseract adapter adds separate `SOURCE_OCR` provenance and OCR text is
  never treated as an exact quotation without human confirmation.
- **Reads are bounded and lossy reads are labelled.** Oversized files and lines
  are truncated with explicit issues; non-UTF-8 files can be read lossily for
  orientation, but `apply_patch` refuses them so edits never corrupt an encoding.

## Documentation

| Document | What it covers |
| --- | --- |
| [Implementation status](IMPLEMENTATION_STATUS.md) | Feature → code → test truth table with `SHIPPED`/`PARTIAL`/`SPEC_ONLY`/`NOT_STARTED` |
| [Test matrix](docs/test-matrix.md) | Declared test environment, latest full-suite result, unverified areas |
| [Release gates](docs/release-gates.md) | What each gate licenses and what a skip means |
| [Threat model](docs/threat-model.md) | Trust boundaries, assets, and what is deliberately out of scope |
| [Architecture](docs/architecture.md) | Layers, composition root, dependency rules |
| [Data model](docs/data-model.md) | Records, migrations, artifact layout |
| [Event and contract schemas](docs/event-and-contract-schemas.md) | Append-only events and versioned contracts |
| [CLI and UI flow](docs/ui-flow.md) | Operator journey and supervision surfaces |
| [API control plane](docs/api-control-plane.md) | Loopback endpoints and streaming contract |
| [Evaluation plan](docs/evaluation-plan.md) | How outcomes are measured, and what a measurement licenses |
| [Implementation gap analysis](docs/implementation-gap-analysis.md) | What is designed but deliberately not stubbed |
| [Product freeze](docs/00-product-freeze.md) | The original v2.1 scope and rejected directions |

Phase reports: [1](docs/phase-1-report.md) · [2](docs/phase-2-report.md) ·
[3](docs/phase-3-report.md) · [4](docs/phase-4-report.md) ·
[5](docs/phase-5-report.md) · [6](docs/phase-6-report.md) ·
[7 — measured alpha](docs/phase-7-report.md) · [8 — recall and
environment awareness](docs/phase-8-report.md)

Audits: [end-to-end](docs/audit-end-to-end.md) · [Phase 6 adversarial,
82 probes](docs/audit-phase-6.md) · [2026-11-30 second pass: full suite, six
defects fixed](docs/audit-2026-11-30-second-pass.md)

Architecture decisions: [ADR 0001](docs/adr/0001-local-first-sqlite-and-artifacts.md)
through [ADR 0017](docs/adr/0017-model-provider-hardening.md) — snapshot
identity, retrieval before embeddings, provider neutrality, controlled agents,
verification and evidence, execution trust, incremental indexing, multi-language
adapters, container-owned sessions, provider hardening.

## Repository layout

```
src/mayaworkbench/
  config.py            strict settings, env overrides, no secrets on disk
  domain/              enums and strict persisted models (no I/O)
  storage/             SQLite, checksummed migrations, stores, artifact store
  repositories/        Git adapter, discovery/exclusions, snapshot capture
  indexing/            Python AST parser, language adapters, edges, impact, map
  retrieval/           lexical/exact/regex/symbol search, packing, semantic modes
  models/              provider-neutral gateway, adapters, connectors
  qa/                  prompts, citation validation, answer pipeline
  research/            documents, passages, claims, DAG, discovery, readiness, memos
  mapping/             signals, evidence discovery, rules, adjudication
  tasks/               contracts, plans, approvals, agent loop, roles, checkers
  workspace/           path policy, patches, runner, tool gateway, worktrees, sessions
  verification/        checks, integrity, reviewer, report, bundles, attestation
  experiments/         protocols, runner, statistics, power, bundles, adapters
  memory/              scoped statements, confirmation, recall, experience
  skills/              versioned procedures with bounded rendering
  evaluation/          metrics, frozen corpus, live benchmark, gold seeds
  app/container.py     composition root
  cli/                 argparse CLI and human/JSON renderers
tests/                 pytest suite — real Git repos, real SQLite, real CLI
docs/                  contracts, phase reports, audits, ADRs
```

## Development

```bash
python -m compileall -q src
python -m pytest -q
```

The suite builds real temporary Git repositories — committed history, dirty
worktrees, secrets, binaries, gitignored files, broken Python, hostile
encodings — and exercises the CLI end to end. It asserts behaviour that matters:
uncommitted edits stay out of committed snapshots, stale worktrees are refused, a
failed reindex leaves the previous index intact, invalid citations withhold the
answer, `LOCAL_ONLY` refuses remote model calls, and a failed check cannot be
talked into a pass.

**Latest recorded full suite (2026-12-08, WP0 layered matrix):** 1098 collected,
1091 passed, 0 failed, 0 errors and 7 recorded skips across 105 test files. The
layers were run by `python tools/test_matrix.py` (one pytest process and one JUnit
report per file) on a host with a local `/dev/shm` and a 9p `/tmp`; the split and
every skip reason are in [the test matrix](docs/test-matrix.md#2026-12-08--current-record-wp0-layered-matrix).
The seven skips are one Playwright browser render (Playwright not installed) and
six opt-in harness probes (three OCI, three live model). A skip never counts as a
pass, and the matrix runner fails on a skip it did not declare in
`EXPECTED_SKIPS`. Run `maya runner matrix` for the current capability truth.

## License

Apache-2.0, as declared in [`pyproject.toml`](pyproject.toml).
