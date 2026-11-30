# Phase 7 report — measured alpha: a frozen corpus of real runs

Phase 6 in the master specification is "design partners and public alpha", and its
exit criterion is that *measured value is demonstrated against a fair same-model
baseline*. The engineering half of that phase shipped (finish gate, bounded
repair, orientation, durable ledger, robustness). The measurement half was open
in a specific, code-visible way: the north-star metric "verified task completion
per unit of human supervision and cost" could be computed for the **internal
simulated benchmark**, but not for the **runs a user actually supervises**.

`maya eval score <bundle>` existed and was thin. It applied one `--human-minutes`
value to every bundle, reported a single blended rate with no interval, had no
group breakdown, no distribution, and a field named `unsupported` that returned
the first outcome's dataclass when nothing verified. A rate without a
denominator, an interval or a per-family split is not a measurement, and a
corpus that cannot detect its own evidence changing is not evidence.

This phase closes that gap end to end: domain contract → service → CLI → tests →
documentation.

## 1. What was added

### 1.1 Frozen corpus (`evaluation/corpus.py`)

A `RunCorpus` is a labelled set of real evidence bundles with a deterministic
`corpus_hash`. It is the unit a design partner ships and a release can cite.

| Rule | How it is enforced |
| --- | --- |
| The corpus is pinned, not listed | Each entry stores `evidence_sha256` = SHA-256 of the canonical JSON of `report.json`; `load_corpus` recomputes it and refuses a file whose labels or hashes were edited after freezing |
| A bundle is self-consistent | If `manifest.json` is present, its recorded hash for `report.json` must match the file, so editing the report after export is detected |
| Drift is an error, not a newer result | `validate_corpus` reports a changed bundle as an error with both hashes; `maya eval score --corpus` refuses to score it |
| Labels are data | `human_decision` (`ACCEPTED`/`REJECTED`/`NOT_REVIEWED`), `human_minutes`, `family` and `repo` come from an explicit judgements file; an unreviewed bundle is never assumed accepted |
| Paths travel | Bundle paths are stored relative to the corpus file, so a corpus and its evidence can be shipped together |
| No silent duplicates | Duplicate `task_id`s are rejected by the model validator |

`corpus_hash` covers `task_id`, family, repo, supervision minutes, human
decision, notes and `evidence_sha256`, sorted by task id. It deliberately does
*not* cover file paths, so the same evidence frozen in two directories hashes
identically (tested).

### 1.2 Honest scorecard (`evaluation/metrics.py`)

`score()` now separates the questions a leaderboard conflates:

- **self-reported verification** — `decision ∈ {ACCEPTED, COMPLETED_WITH_LIMITATIONS}`,
  a verification report exists, and every criterion is evidenced;
- **human judgement** — `human_agreement_rate` / `human_disagreement_rate` with a
  Wilson interval, computed only over reviewed runs;
- **cost of supervision** — `verified_per_human_hour` divides verified tasks by
  *all* supervision minutes recorded, including time spent on failed work;
  `cost_per_verified_task_usd` divides spend on verified runs by verified runs.

Every rate carries a Wilson 95% interval (the existing, previously
scorecard-unused helper). Distributions are reported (`median_`, `p90_`), and
groups are never collapsed: `by_family`, `by_repo`, `by_decision`. An absent
value is `None` plus a stated reason in `insufficient_data`; `score([])` returns
`rate: None`, not `0.0`. `unsupported_outcomes()` lists every non-verified run
with the reason it did not count, so failures stay in the report and in the
denominator.

### 1.3 CLI

```bash
maya eval corpus build runs/ --out corpus.json --name alpha-runs \
  --judgements labels.json
maya eval corpus validate corpus.json
maya eval corpus show corpus.json
maya eval score --corpus corpus.json --out scorecard/
```

`eval score` also keeps accepting bare bundle directories. Output is a Markdown
scorecard by default (`scorecard.json` + `scorecard.md` with `--out`) with a
summary, a per-family table and a per-task table including the human decision.

## 2. Why this design

The evaluation literature is unambiguous about the failure modes this avoids:

- a single pass/fail percentage hides sample size; Wilson intervals are
  preferred to Wald near 0 or 1 and at modest n, and a zero success count still
  has an upper bound (NIST binomial guidance; standard agent-eval practice);
- benchmark variance is real even at temperature 0, so a 2–3 point difference
  between two arms may be noise — tool-mediated agent evaluations should report
  uncertainty and use power analysis before claiming improvement;
- quality without cost is not a product metric: cost-normalized solve rate
  (tasks solved per dollar) and supervision-normalized completion are the
  operational numbers;
- failures must stay in the denominator, and contamination/held-out status must
  be stated, not implied.

This package therefore reports intervals and denominators, keeps every failure
visible, measures supervision as the user experienced it, and pins the corpus by
content. It does **not** claim statistical significance from one arm; paired
same-model comparison remains `maya eval run --control` on the benchmark corpus.

## 3. Validation

| Check | Result |
| --- | --- |
| `python -m compileall -q src` | passes |
| `tests/test_eval_corpus.py` | 12 passed |
| `tests/test_evaluation.py` (updated contract) | 3 passed |
| `tests/test_eval_live.py`, `tests/test_cli.py` | 27 passed |
| Real CLI run (2 bundles, labels, build → validate → score) | corpus hash stable, scorecard renders rates with intervals, per-family split, human agreement |

The manual run produced: 2 tasks, 1 verified, `50.0% (95% CI 9.4%–90.5%)`,
45 supervision minutes total, 1.33 verified per human hour, cost per verified
task $0.42, human agreement `100.0% (95% CI 34.2%–100.0%)` — and the rejected
`feature` task visible at `0.0% (95% CI 0.0%–79.3%)` rather than averaged away.

The full suite is 950 collected tests. It was executed here in eleven batches
(not one process: the host is memory-constrained). Every batch exited 0 except
14 tests that cannot run in this sandbox and are unrelated to this change:
seven container-session setup tests and one execution-backend probe need an OCI
runtime, four LSP tests need to execute a fixture binary (the only writable
tmpfs here is mounted `noexec`), and two process-group cleanup tests need
signalling this VM refuses. The workspace is a 9p mount, which the SQLite guard
correctly refuses, so `TMPDIR` had to point at tmpfs; that is a property of the
verification host, not of the product.

## 4. What remains weak

1. **Labels are human-supplied.** Supervision minutes and human decisions are
   recorded, not measured. A user can under-report supervision; the scorecard
   cannot detect it and does not pretend to.
2. **One corpus is one arm.** This package measures a system, it does not
   compare two systems. The fair comparison stays the pre-registered
   `eval run --control` path with a shared corpus hash.
3. **No automatic ledger of supervision.** Time is not inferred from events;
   inferring it would be a guess dressed as data.
4. **The corpus is local files.** There is no hosted corpus registry, and no
   cross-user aggregation; that is Phase 7 (hosted) work and is still
   deliberately out of scope.
5. **Wilson intervals assume independent tasks.** Runs of the same task are
   clustered; the corpus currently stores one bundle per task id, so repeated
   attempts must be separate entries with distinct ids (`task@seed`), which the
   user must name.
6. **No held-out guarantee.** The corpus is whatever the user froze; it makes no
   claim about contamination or benchmark representativeness.

## 5. Reproduce

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest -q tests/test_eval_corpus.py tests/test_evaluation.py

# with real evidence bundles exported by `maya verify bundle <run> --out ...`:
.venv/bin/maya eval corpus build bundles/ --out corpus.json --name alpha-runs \
  --judgements labels.json
.venv/bin/maya eval corpus validate corpus.json
.venv/bin/maya eval score --corpus corpus.json --out scorecard/
```
