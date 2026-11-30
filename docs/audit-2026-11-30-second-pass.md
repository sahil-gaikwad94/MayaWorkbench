# Second end-to-end audit (2026-11-30)

Fresh-eyes review of the whole product after the Phase 7/8 recovery: read the
specification, status matrix, release gates, threat model and the security-
critical modules; ran the deterministic suite and the scripted adversarial
harnesses; drove the real CLI end to end; and probed the evidence, API, storage,
execution and archive boundaries with malformed input.

This is a local, single-user product. Nothing here is a penetration test, and
the live OCI and live-model gates remain skipped (see `docs/release-gates.md`).

## Defects found and fixed

| # | Defect | Root cause | Fix | Regression test |
|---|---|---|---|---|
| 1 | `maya verify bundle` raised `TypeError`/`KeyError` on a tampered manifest instead of failing verification | the verifier indexed `files` entries before validating their type, name, digest and size | `_validate_entries` returns only well-formed entries plus named errors; unreadable listed files are reported, not raised | `tests/test_verification_evidence.py::test_malformed_bundle_manifests_fail_closed_instead_of_crashing` |
| 2 | Attestation/proof verification raised `UnicodeEncodeError` on a non-ASCII `root_sha256`, and `_root_hash` raised on malformed entries | an untrusted manifest root was encoded as ASCII and entries were trusted | `_manifest_root` validates a 64-hex root and every entry digest; signing/attesting refuses a malformed or internally inconsistent manifest; verification returns a typed error | `tests/test_attestation.py::test_malformed_manifest_is_a_typed_failure_not_a_crash` |
| 3 | The control plane never applied its last-line secret scrubber | `ControlPlaneHandler._send_json` was defined twice; the later definition did not call `scrub_secrets`, and the earlier one lacked `Referrer-Policy`/`Cross-Origin-Resource-Policy` | one implementation that scrubs the payload and sends the full header set | `tests/test_api_local_security.py::test_json_responses_scrub_secrets_and_send_security_headers` |
| 4 | The SQLite shared-filesystem guard could not be exercised by its own test and failed on a local host | `_assert_local_filesystem` called the public `filesystem_type` and bypassed the `_filesystem_type` seam the test patches | the guard uses the seam; the public helper remains for temp-root policy | `tests/test_scale_guards.py::test_database_refuses_a_shared_filesystem` |
| 5 | `cleanup_succeeded` reported a process leak after a successful kill when a child was an unreaped zombie | `killpg(pgid, 0)` succeeds for zombies, and PID 1 in containers often does not reap | `_group_alive` reads `/proc` member states and counts only executing members; the signal probe remains the fallback when `/proc` is unavailable | `test_runner_limits.py::test_fork_bomb_is_stopped_by_the_supervisor_and_reported_honestly`, `test_tool_gateway_runner.py::test_background_child_is_terminated_when_leader_exits` |
| 6 | `runtime_workspace.py` defined `_sha256`, `manifest` and `populate_overlay` twice; the first set and `_bounded_copy` were dead | merge artifact | removed the shadowed definitions; the effective behaviour is unchanged | existing `tests/test_runtime_workspace.py` |

Defect 3 is the most serious: it silently disabled a documented defence at the
HTTP boundary. Defects 1–2 matter because a verifier that crashes on hostile
input cannot report a verdict, which is exactly the case an attacker controls.

## What was exercised

- `python -m compileall -q src` — exit 0.
- Full deterministic suite — **971 collected, 964 passed, 7 skipped, 0 failed,
  0 errors** in 22 batches. The seven skips are the three opt-in OCI tests,
  three opt-in live-model tests and the Playwright-gated browser smoke test.
- Adversarial harnesses — **82/82 PASS** (31 + 20 + 23 + 8).
- Real CLI flow on a fixture Git repository with an isolated `MAYA_HOME`:
  `init`, `repo add`, `snapshot create`, `index`, `search`, `impact`,
  `memory add`, `memory context`, `runner doctor`.
- Source review of evidence bundles and attestation, the local API request
  boundary and secret scrubber, storage migration/DB guards, path policy and
  sanitizer, task runtime and runner cleanup, archive import (no extraction to
  disk; member types and paths are checked), and artifact-store paths.

## Test environment note

This VM mounts `/workspace` and `/tmp` as 9p (`v9fs`) and `/dev/shm` as
`noexec` with no reaper at PID 1. The suite therefore ran in two groups: the 96
DB-backed files with `TMPDIR=/dev/shm` (local tmpfs), and the three files that
must execute a fake OCI client or an LSP binary (`test_execution_backends`,
`test_container_sessions`, `test_lsp_client`) with `TMPDIR=/tmp`. Every batch
exited 0 and the JUnit records were summed. This split is an environment
workaround, not a product setting; it must not be described as a single-process
green run.

## Still unverified (unchanged by this pass)

- Real rootless-OCI isolation, cgroup readback and host-canary denial
  (`MAYA_OCI_LIVE=1` gate) — no verified runtime on this host.
- Real-provider structured output, tool calls and prompt-injection resistance
  (`MAYA_LIVE_MODEL=1` gate) — no key or spend cap.
- Expert-labelled held-out R2I corpus and hosted multi-user tenancy.
- `git-history`/remote-history access beyond the task worktree, and learned
  neural/reranker quality.

No claim in this document licenses any of those.
