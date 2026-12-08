"""The project genesis pipeline: idea -> specification -> plan -> scaffold -> task.

This service is the application layer for greenfield work. It owns the durable
records and the ordering, and it is deliberately strict about what a stage may
assume:

* **A spec cannot be written while a blocking question is unanswered.** The
  caller must either answer the question or mark it assumed. An assumed answer
  is stored as an ``ASSUMED`` decision with a rationale, so the specification
  never presents a guess as a requirement.
* **A plan requires a spec.** A scaffold requires a plan. A handoff requires a
  scaffold. The domain model enforces this too; the service gives the user a
  usable error first.
* **Nothing here executes project code.** Scaffolding writes files and makes one
  commit. Verification of anything the scaffold contains happens later, through
  the ordinary task contract and verification pipeline, so generated code gets
  exactly the same scrutiny as hand-written code.

The pipeline never silently degrades. If the requested strategy cannot run (no
model configured for ``MODEL``), the genesis blocks with a recorded reason
rather than falling back to a different strategy behind the user's back.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mayaworkbench.clock import utcnow
from mayaworkbench.domain.enums import (
    ActorKind,
    ArtifactKind,
    CheckKind,
    EventType,
    GenesisDecisionKind,
    GenesisStatus,
    ScaffoldStrategy,
    TaskType,
    VerificationGate,
)
from mayaworkbench.domain.models import (
    CheckSpec,
    GenesisDecision,
    GenesisPlan,
    GenesisQuestion,
    GenesisScaffold,
    GenesisScaffoldFile,
    GenesisSpec,
    GenesisStackChoice,
    Project,
    ProjectGenesis,
    RepositorySnapshot,
    Task,
    TaskContract,
    WorkflowEvent,
)
from mayaworkbench.errors import ConflictError, GenesisError, NotFoundError
from mayaworkbench.genesis.analysis import (
    IdeaAnalysis,
    analyze_idea,
    slugify_title,
    user_story,
)
from mayaworkbench.genesis.model_scaffold import (
    ScaffoldProposal,
    ScaffoldProposalError,
    ScaffoldProposer,
)
from mayaworkbench.genesis.scaffold import (
    ScaffoldError,
    ScaffoldRequest,
    ScaffoldResult,
    render_scaffold,
    write_scaffold,
)
from mayaworkbench.ids import new_ulid
from mayaworkbench.storage.artifacts import ArtifactStore
from mayaworkbench.storage.db import Database
from mayaworkbench.storage.stores import EventStore, GenesisStore

#: Directories a scaffold will never be written into implicitly.
_SENSITIVE_TARGETS = {"", "/", ".", ".."}


@dataclass
class GenesisStart:
    genesis: ProjectGenesis
    analysis: IdeaAnalysis
    questions: list[GenesisQuestion]
    reused: bool = False


@dataclass
class ScaffoldOutcome:
    genesis: ProjectGenesis
    scaffold: GenesisScaffold
    result: ScaffoldResult
    snapshot: RepositorySnapshot | None


def _sha256_json(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def spec_markdown(spec: GenesisSpec, analysis: IdeaAnalysis) -> str:
    """Render a stored spec back to Markdown, from the record (not the analysis)."""

    def bullets(values: list[str]) -> str:
        return "\n".join(f"- {item}" for item in values) or "- None recorded."

    criteria = "\n".join(
        f"- **AC{index}** {item}" for index, item in enumerate(spec.acceptance_criteria, start=1)
    )
    stories = "\n".join(
        f"{index}. {item}" for index, item in enumerate(spec.user_stories, start=1)
    )
    return f"""# Specification: {spec.title}

> Version {spec.version}. Derived from the recorded idea; anything marked
> ASSUMED was not stated by the user and must be reviewed before building.

## Idea (verbatim)

{analysis.idea}

## Problem

{spec.problem}

## Users

{bullets(spec.users)}

## User stories

{stories}

## Acceptance criteria

{criteria}

## Non-goals

{bullets(spec.non_goals)}

## Constraints

{bullets(spec.constraints)}

## Assumptions

{bullets(spec.assumptions)}

## Open questions

{bullets(spec.open_questions)}

## Limitations of this specification

{bullets(analysis.limitations)}
"""


def plan_markdown(plan: GenesisPlan) -> str:
    stack = "\n".join(
        f"- **{choice.key}**: {choice.value} — {choice.rationale} ({choice.kind.value})"
        for choice in plan.stack
    )
    modules = "\n".join(f"- `{item}`" for item in plan.modules)
    milestones = "\n".join(
        f"{index}. {item}" for index, item in enumerate(plan.milestones, start=1)
    )
    commands = "\n".join(f"- `{' '.join(argv)}`" for argv in plan.verification_commands)
    return f"""# Implementation plan: {plan.summary.splitlines()[0][:120]}

## Summary

{plan.summary}

## Stack

{stack}

## Files to create

{modules}

## Milestones

{milestones}

## Verification

These commands are the only basis for claiming the scaffold builds. They are
executed as argv arrays, never through a shell.

{commands}
"""


class GenesisService:
    """Owns the greenfield pipeline. Holds no model dependency by design."""

    def __init__(
        self,
        *,
        db: Database,
        geneses: GenesisStore,
        events: EventStore,
        artifacts: ArtifactStore,
        projects: Any,
        repository_service: Any,
        indexer: Any,
        task_service: Any,
        scaffold_proposer: ScaffoldProposer | None = None,
    ) -> None:
        self.db = db
        self.geneses = geneses
        self.events = events
        self.artifacts = artifacts
        self.projects = projects
        self.repository_service = repository_service
        self.indexer = indexer
        self.task_service = task_service
        # Optional by design: the TEMPLATE strategy needs no provider at all,
        # and a host with no model configured must still be able to scaffold.
        self.scaffold_proposer = scaffold_proposer

    # ---------------------------------------------------------------- helpers
    def _unique_slug(self, project_id: str, base: str) -> str:
        """Suffix a slug until it identifies one idea, rather than merging two."""

        candidate = base
        suffix = 2
        while self.geneses.find(project_id, candidate) is not None:
            trimmed = base[: max(1, 48 - len(str(suffix)) - 1)].rstrip("-")
            candidate = f"{trimmed}-{suffix}"
            suffix += 1
            if suffix > 99:
                raise ConflictError(
                    f"Too many ideas share the slug {base!r}",
                    hint="Pass an explicit --slug to disambiguate.",
                )
        return candidate

    def _event(
        self,
        event_type: EventType,
        genesis: ProjectGenesis,
        *,
        payload: dict[str, Any] | None = None,
        entity_type: str = "genesis",
        entity_id: str | None = None,
    ) -> None:
        self.events.append(
            WorkflowEvent(
                event_id="evt_" + new_ulid(),
                event_type=event_type,
                project_id=genesis.project_id,
                repository_id=genesis.repository_id,
                snapshot_id=genesis.snapshot_id,
                entity_type=entity_type,
                entity_id=entity_id or genesis.id,
                actor_kind=ActorKind.USER,
                actor_name="local-user",
                payload=payload or {},
            )
        )

    def get(self, genesis_id: str) -> ProjectGenesis:
        return self.geneses.get(genesis_id)

    def resolve(self, project: Project, ref: str) -> ProjectGenesis:
        """Resolve a genesis by id or slug within a project."""

        if ref.startswith("gen_"):
            genesis = self.geneses.get(ref)
            if genesis.project_id != project.id:
                raise GenesisError("The genesis belongs to a different project")
            return genesis
        found = self.geneses.find(project.id, ref)
        if found is None:
            raise NotFoundError(
                f"No genesis {ref!r} in project {project.slug}",
                hint="Run `maya genesis list` to see recorded ideas.",
            )
        return found

    def list(self, project: Project, *, status: GenesisStatus | None = None) -> list[ProjectGenesis]:
        return self.geneses.list(project_id=project.id, status=status)

    # ------------------------------------------------------------------ start
    def start(
        self,
        project: Project,
        idea: str,
        *,
        title: str | None = None,
        slug: str | None = None,
    ) -> GenesisStart:
        """Record an idea and derive its specification skeleton.

        Re-running with the same slug resumes the existing genesis instead of
        forking a second pipeline, so a user who mistypes a path does not end up
        with two half-built projects.
        """

        analysis = analyze_idea(idea)
        chosen_title = (title or analysis.title).strip()
        chosen_slug = slugify_title(slug or chosen_title or analysis.slug)
        existing = self.geneses.find(project.id, chosen_slug)
        if existing is not None:
            # Only resume when this really is the same idea. A shortened slug can
            # collide across different sentences, and silently attaching a new
            # idea to an old pipeline would corrupt both.
            if existing.idea.strip() == analysis.idea:
                return GenesisStart(
                    genesis=existing,
                    analysis=analysis,
                    questions=self.geneses.questions(existing.id),
                    reused=True,
                )
            chosen_slug = self._unique_slug(project.id, chosen_slug)

        genesis = ProjectGenesis(
            id="gen_" + new_ulid(),
            project_id=project.id,
            idea=analysis.idea,
            title=chosen_title,
            slug=chosen_slug,
            status=GenesisStatus.NEEDS_CLARIFICATION,
            details={
                "kind": analysis.kind.value,
                "kind_evidence": analysis.kind_evidence,
                "template": analysis.template,
                "analysis_sha256": _sha256_json(
                    {
                        "idea": analysis.idea,
                        "features": [item.text for item in analysis.features],
                        "stack": [(item.key, item.value) for item in analysis.stack],
                    }
                ),
                "limitations": analysis.limitations,
            },
        )
        questions = [
            GenesisQuestion(
                id="gq_" + new_ulid(),
                genesis_id=genesis.id,
                ordinal=index,
                question=item.text,
                rationale=item.rationale,
            )
            for index, item in enumerate(analysis.questions, start=1)
        ]
        with self.db.transaction():
            self.geneses.create(genesis)
            for question in questions:
                self.geneses.add_question(question)
            for choice in analysis.stack:
                if choice.source == "STATED":
                    self.geneses.add_decision(
                        GenesisDecision(
                            id="gd_" + new_ulid(),
                            genesis_id=genesis.id,
                            key=choice.key,
                            kind=GenesisDecisionKind.STATED,
                            statement=f"{choice.key}: {choice.value}",
                            rationale=choice.rationale,
                        )
                    )
            self._event(
                EventType.GENESIS_CREATED,
                genesis,
                payload={
                    "title": genesis.title,
                    "slug": genesis.slug,
                    "kind": analysis.kind.value,
                    "questions": len(questions),
                },
            )
            self._event(
                EventType.GENESIS_CLARIFICATION_REQUESTED,
                genesis,
                payload={"questions": [item.question for item in questions]},
            )
        return GenesisStart(genesis=genesis, analysis=analysis, questions=questions)

    # --------------------------------------------------------------- answers
    def answer(
        self, genesis: ProjectGenesis, *, ordinal: int, answer: str, assumed: bool = False
    ) -> GenesisQuestion:
        questions = self.geneses.questions(genesis.id)
        match = next((item for item in questions if item.ordinal == ordinal), None)
        if match is None:
            raise NotFoundError(
                f"No question {ordinal} in genesis {genesis.slug}",
                hint=f"Questions are numbered 1-{len(questions)}.",
            )
        text = " ".join(answer.split())
        if not text:
            raise GenesisError("An answer must contain visible text")
        if match.answered_at is not None and not assumed:
            raise ConflictError(
                f"Question {ordinal} was already answered",
                hint="Answers are append-only so the specification stays traceable.",
            )
        with self.db.transaction():
            updated = self.geneses.answer_question(
                match, answer=text, assumed=assumed, answered_by="local-user"
            )
            self._event(
                EventType.GENESIS_ANSWERED,
                genesis,
                entity_type="genesis_question",
                entity_id=match.id,
                payload={"ordinal": ordinal, "assumed": assumed},
            )
        return updated

    def answer_all(self, genesis: ProjectGenesis, *, assumed_default: str | None = None) -> list[GenesisQuestion]:
        """Answer every open question as assumed, with a recorded rationale.

        This is what makes the pipeline usable in one shot: the user can proceed
        without inventing answers, and every skipped question becomes an explicit
        assumption in the spec instead of an invisible gap.
        """

        if not (assumed_default or "").strip():
            raise GenesisError(
                "Proceeding without answers requires an explicit assumption statement",
                hint="Pass --assume '<the default you are accepting>' so the spec can record it.",
            )
        pending = [item for item in self.geneses.questions(genesis.id) if not item.resolved]
        updated: list[GenesisQuestion] = []
        with self.db.transaction():
            for question in pending:
                updated.append(
                    self.geneses.answer_question(
                        question,
                        answer=assumed_default.strip(),
                        assumed=True,
                        answered_by="local-user",
                    )
                )
                self.geneses.add_decision(
                    GenesisDecision(
                        id="gd_" + new_ulid(),
                        genesis_id=genesis.id,
                        key=f"assumption.q{question.ordinal}",
                        kind=GenesisDecisionKind.ASSUMED,
                        statement=f"{question.question} -> {assumed_default.strip()}",
                        rationale=(
                            "No answer was supplied; the pipeline proceeded with a stated "
                            "default so the gap is visible in the specification."
                        ),
                        source_question_id=question.id,
                    )
                )
            self._event(
                EventType.GENESIS_ANSWERED,
                genesis,
                payload={"assumed": len(updated), "statement": assumed_default.strip()},
            )
        return updated

    # ------------------------------------------------------------------- spec
    def write_spec(self, genesis: ProjectGenesis) -> tuple[GenesisSpec, str]:
        """Derive and store the specification once every question is resolved."""

        questions = self.geneses.questions(genesis.id)
        unresolved = [item for item in questions if not item.resolved]
        if unresolved:
            listed = ", ".join(str(item.ordinal) for item in unresolved)
            raise GenesisError(
                f"{len(unresolved)} question(s) are still open: {listed}",
                hint=(
                    "Answer them with `maya genesis answer <ref> <n> --answer ...`, or "
                    "accept defaults with `maya genesis answer <ref> --assume ...`."
                ),
            )
        analysis = analyze_idea(genesis.idea)
        assumptions = [
            item.question + " -> " + (item.answer or "")
            for item in questions
            if item.assumed
        ]
        stories = [user_story(item.text) for item in analysis.features]
        payload = {
            "title": genesis.title,
            "problem": analysis.summary,
            "users": analysis.users,
            "stories": stories,
            "criteria": analysis.criteria,
            "non_goals": analysis.non_goals,
            "constraints": analysis.constraints,
            "assumptions": assumptions,
            "open_questions": [],
        }
        spec = GenesisSpec(
            id="gsp_" + new_ulid(),
            genesis_id=genesis.id,
            version=self.geneses.next_spec_version(genesis.id),
            title=genesis.title,
            problem=analysis.summary,
            users=analysis.users,
            user_stories=stories,
            acceptance_criteria=analysis.criteria,
            non_goals=analysis.non_goals,
            constraints=analysis.constraints,
            assumptions=assumptions,
            open_questions=[],
            content_sha256=_sha256_json(payload),
        )
        markdown = spec_markdown(spec, analysis)
        artifact = self.artifacts.put_text(
            markdown,
            kind=ArtifactKind.IMPLEMENTATION_PLAN,
            media_type="text/markdown; charset=utf-8",
            created_by="genesis",
        )
        spec.artifact_id = artifact.id
        with self.db.transaction():
            self.geneses.add_spec(spec)
            genesis.spec_id = spec.id
            genesis.status = GenesisStatus.SPECIFIED
            self.geneses.update(genesis)
            self._event(
                EventType.GENESIS_SPEC_SAVED,
                genesis,
                entity_type="genesis_spec",
                entity_id=spec.id,
                payload={"version": spec.version, "criteria": len(spec.acceptance_criteria)},
            )
        return spec, markdown

    # ------------------------------------------------------------------- plan
    def write_plan(self, genesis: ProjectGenesis, *, spec: GenesisSpec | None = None) -> tuple[GenesisPlan, str]:
        """Derive and store the implementation plan for the current spec."""

        if genesis.spec_id is None:
            raise GenesisError(
                "A plan requires a specification",
                hint=f"Run `maya genesis spec {genesis.slug}` first.",
            )
        stored = spec or self.geneses.spec(genesis.spec_id)
        analysis = analyze_idea(genesis.idea)
        stack = [
            GenesisStackChoice(
                key=choice.key,
                value=choice.value,
                rationale=choice.rationale,
                kind=(
                    GenesisDecisionKind.STATED
                    if choice.source == "STATED"
                    else GenesisDecisionKind.ASSUMED
                ),
            )
            for choice in analysis.stack
        ]
        payload = {
            "summary": analysis.summary,
            "stack": [(item.key, item.value) for item in stack],
            "modules": analysis.modules,
            "milestones": analysis.milestones,
            "commands": analysis.verification_commands,
        }
        plan = GenesisPlan(
            id="gpl_" + new_ulid(),
            genesis_id=genesis.id,
            spec_id=stored.id,
            version=self.geneses.next_plan_version(genesis.id),
            summary=analysis.summary,
            stack=stack,
            modules=analysis.modules,
            milestones=analysis.milestones,
            risks=[
                "The scaffold is a starting point, not a finished product.",
                "Assumed stack choices may not match the user's real constraints.",
            ],
            verification_commands=analysis.verification_commands,
            content_sha256=_sha256_json(payload),
        )
        markdown = plan_markdown(plan)
        artifact = self.artifacts.put_text(
            markdown,
            kind=ArtifactKind.IMPLEMENTATION_PLAN,
            media_type="text/markdown; charset=utf-8",
            created_by="genesis",
        )
        plan.artifact_id = artifact.id
        with self.db.transaction():
            self.geneses.add_plan(plan)
            genesis.plan_id = plan.id
            genesis.status = GenesisStatus.PLANNED
            self.geneses.update(genesis)
            self._event(
                EventType.GENESIS_PLAN_SAVED,
                genesis,
                entity_type="genesis_plan",
                entity_id=plan.id,
                payload={"version": plan.version, "modules": len(plan.modules)},
            )
        return plan, markdown

    # --------------------------------------------------------------- scaffold
    def scaffold(
        self,
        genesis: ProjectGenesis,
        target: str | Path,
        *,
        strategy: ScaffoldStrategy = ScaffoldStrategy.TEMPLATE,
        overwrite: bool = False,
    ) -> ScaffoldOutcome:
        """Write the scaffold, make the first commit, attach and pin it.

        The commit is created with an explicit identity so it works on a host
        with no global Git configuration, and the resulting repository is then
        treated exactly like a hand-made one.
        """

        if genesis.plan_id is None:
            raise GenesisError(
                "A scaffold requires an implementation plan",
                hint=f"Run `maya genesis plan {genesis.slug}` first.",
            )
        plan = self.geneses.plan(genesis.plan_id)
        analysis = analyze_idea(genesis.idea)
        spec = self.geneses.spec(genesis.spec_id) if genesis.spec_id else None
        spec_md = spec_markdown(spec, analysis) if spec else ""
        plan_md = plan_markdown(plan)

        resolved_target = Path(target).expanduser()
        if str(resolved_target).strip() in _SENSITIVE_TARGETS:
            raise GenesisError(f"Refusing to scaffold into {resolved_target!s}")
        # A scaffold owns the project's first commit. Scaffolding into an
        # existing repository would `git init` (a no-op), then stage the tree,
        # committing the user's existing work — including any secret file — as
        # "Initial scaffold from a project idea". That is never what they asked
        # for, so it is refused before a single byte is written.
        if resolved_target.is_dir() and (resolved_target / ".git").exists():
            raise GenesisError(
                f"Refusing to scaffold into the existing Git repository {resolved_target}",
                hint=(
                    "Choose a new or empty directory. Genesis creates the project's first "
                    "commit and must not commit existing work or history."
                ),
            )

        proposal: ScaffoldProposal | None = None
        try:
            if strategy is ScaffoldStrategy.MODEL:
                proposal = self._propose(genesis, analysis, spec_md, plan_md)
            files = render_scaffold(
                ScaffoldRequest(
                    analysis=analysis,
                    strategy=strategy,
                    spec_markdown=spec_md,
                    plan_markdown=plan_md,
                    extra_files=proposal.files if proposal else (),
                )
            )
            result = write_scaffold(resolved_target, files, overwrite=overwrite)
        except ScaffoldError as exc:
            genesis.status = GenesisStatus.BLOCKED
            genesis.details = {**genesis.details, "blocked_reason": str(exc)}
            self.geneses.update(genesis)
            self._event(
                EventType.GENESIS_BLOCKED,
                genesis,
                payload={"reason": str(exc), "strategy": strategy.value},
            )
            raise GenesisError(str(exc), hint=getattr(exc, "hint", None)) from exc

        # Provenance for a model proposal is a manifest of hashes, never a copy
        # of the bodies: the bodies already live in the pinned commit.
        proposal_artifact_id: str | None = None
        if proposal is not None:
            manifest = {
                "provider": proposal.provider,
                "model": proposal.model,
                "strategy": strategy.value,
                "files": [
                    {
                        "path": path,
                        "bytes": len(content.encode("utf-8")),
                        "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    }
                    for path, content in proposal.files
                ],
            }
            artifact = self.artifacts.put_text(
                json.dumps(manifest, indent=2, sort_keys=True),
                kind=ArtifactKind.SCAFFOLD_PROPOSAL,
                media_type="application/json",
                created_by="genesis",
            )
            proposal_artifact_id = artifact.id

        root = result.root
        commit_sha, warnings = self._initial_commit(
            root, [item.path for item in result.files]
        )
        scaffold = GenesisScaffold(
            id="gsc_" + new_ulid(),
            genesis_id=genesis.id,
            plan_id=plan.id,
            strategy=strategy,
            root_path=str(root),
            files=[
                GenesisScaffoldFile(
                    path=item.path,
                    origin=item.origin,
                    bytes_written=item.size,
                    sha256=item.sha256,
                )
                for item in result.files
            ],
            total_bytes=result.total_bytes,
            warnings=warnings,
            commit_sha=commit_sha,
        )
        with self.db.transaction():
            self.geneses.add_scaffold(scaffold)
            genesis.scaffold_id = scaffold.id
            genesis.strategy = strategy
            genesis.status = GenesisStatus.SCAFFOLDED
            genesis.details = {
                **genesis.details,
                "scaffold_root": str(root),
                "scaffold_files": len(result.files),
                "scaffold_bytes": result.total_bytes,
            }
            if proposal is not None:
                genesis.details["model_scaffold"] = {
                    "provider": proposal.provider,
                    "model": proposal.model,
                    "files": len(proposal.files),
                    "manifest_artifact": proposal_artifact_id,
                }
            self.geneses.update(genesis)
            self._event(
                EventType.GENESIS_SCAFFOLDED,
                genesis,
                entity_type="genesis_scaffold",
                entity_id=scaffold.id,
                payload={
                    "strategy": strategy.value,
                    "files": len(result.files),
                    "bytes": result.total_bytes,
                    "commit": commit_sha,
                    **(
                        {
                            "model_provider": proposal.provider,
                            "model": proposal.model,
                            "model_files": len(proposal.files),
                        }
                        if proposal
                        else {}
                    ),
                },
            )

        # Attach + pin. A scaffold without a snapshot is not handoff-ready, but
        # it is still a valid scaffold: the caller can attach manually if the
        # repository service is unavailable for some reason.
        snapshot: RepositorySnapshot | None = None
        try:
            attached = self.repository_service.attach(
                self.projects.get(genesis.project_id), root, name=genesis.title
            )
            outcome = self.repository_service.create_snapshot(attached.repository)
            snapshot = outcome.snapshot
            scaffold.repository_id = attached.repository.id
            scaffold.snapshot_id = snapshot.id
            genesis.repository_id = attached.repository.id
            genesis.snapshot_id = snapshot.id
            with self.db.transaction():
                self.db.execute(
                    "UPDATE genesis_scaffolds SET repository_id = ?, snapshot_id = ? WHERE id = ?",
                    (scaffold.repository_id, scaffold.snapshot_id, scaffold.id),
                )
                self.geneses.update(genesis)
                self._event(
                    EventType.SNAPSHOT_PINNED,
                    genesis,
                    entity_type="repository_snapshot",
                    entity_id=snapshot.id,
                    payload={"commit_sha": snapshot.commit_sha, "scaffold": scaffold.id},
                )
        except Exception as exc:  # noqa: BLE001 - reported, never swallowed silently
            scaffold.warnings.append(
                f"Scaffold written but could not be pinned automatically: {exc}"
            )
            genesis.details = {
                **genesis.details,
                "pin_error": str(exc),
            }
            self.geneses.update(genesis)

        return ScaffoldOutcome(
            genesis=genesis, scaffold=scaffold, result=result, snapshot=snapshot
        )

    def _propose(
        self,
        genesis: ProjectGenesis,
        analysis: IdeaAnalysis,
        spec_md: str,
        plan_md: str,
    ) -> ScaffoldProposal:
        """Obtain a validated proposal, or refuse with a typed reason.

        A missing proposer is a configuration problem, not a bug: the pipeline
        records it as a blocked genesis so `maya genesis show` explains why the
        MODEL strategy could not run.
        """

        if self.scaffold_proposer is None:
            raise ScaffoldProposalError(
                "the MODEL scaffold strategy needs a configured model provider, "
                "and none is wired into this workbench",
                hint=(
                    "Run `maya model status`, set a provider and its key, or use "
                    "--strategy TEMPLATE (the deterministic default)."
                ),
            )
        return self.scaffold_proposer.propose(
            project_id=genesis.project_id,
            analysis=analysis,
            spec_markdown=spec_md,
            plan_markdown=plan_md,
        )

    def _initial_commit(
        self, root: Path, scaffold_paths: list[str]
    ) -> tuple[str, list[str]]:
        """Create the first commit with a pinned identity. Returns (sha, warnings).

        Only ``scaffold_paths`` are staged. ``git add -A`` would commit files
        that predate the scaffold when ``--overwrite`` wrote into a non-empty
        directory, silently mixing the user's work into the generated commit.
        """

        warnings: list[str] = []
        env = {
            "GIT_AUTHOR_NAME": "MayaWorkbench",
            "GIT_AUTHOR_EMAIL": "genesis@mayaworkbench.local",
            "GIT_COMMITTER_NAME": "MayaWorkbench",
            "GIT_COMMITTER_EMAIL": "genesis@mayaworkbench.local",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
        }
        environment = {**os.environ, **env}

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["git", *args],
                cwd=root,
                env=environment,
                capture_output=True,
                text=True,
                timeout=120,
            )

        if (root / ".git").exists():
            # Defence in depth: the service refuses this earlier, but a direct
            # caller must not be able to commit an existing history either.
            raise GenesisError(
                f"Refusing to create a first commit in the existing repository {root}",
                hint="Scaffold into a new directory instead.",
            )
        init = run("init", "-q", "-b", "main")
        if init.returncode != 0:
            # Older Git has no -b flag; retry and rename the branch explicitly.
            init = run("init", "-q")
            if init.returncode == 0:
                run("symbolic-ref", "HEAD", "refs/heads/main")
        if init.returncode != 0:
            raise GenesisError(
                f"git init failed in {root}: {init.stderr.strip()[:400]}",
                hint="A scaffold needs Git to create the first commit.",
            )
        added = run("add", "--", *scaffold_paths)
        if added.returncode != 0:
            raise GenesisError(f"git add failed: {added.stderr.strip()[:400]}")
        committed = run("commit", "-q", "-m", "Initial scaffold from a project idea")
        if committed.returncode != 0:
            raise GenesisError(
                f"git commit failed: {committed.stderr.strip()[:400]}",
                hint="Check that the scaffold directory is writable and Git is installed.",
            )
        head = run("rev-parse", "HEAD")
        if head.returncode != 0:
            raise GenesisError(f"could not read the new commit: {head.stderr.strip()[:400]}")
        sha = head.stdout.strip()
        if len(sha) != 40:
            raise GenesisError(f"git returned an unexpected commit id: {sha!r}")
        if run("status", "--porcelain", "--", *scaffold_paths).stdout.strip():
            warnings.append("The scaffold commit is not clean; check generated file modes.")
        return sha, warnings

    # --------------------------------------------------------------- handoff
    def handoff(
        self,
        genesis: ProjectGenesis,
        *,
        goal: str | None = None,
        allowed_paths: list[str] | None = None,
    ) -> tuple[Task, TaskContract]:
        """Turn a scaffolded genesis into an ordinary, contracted task.

        This is the whole point of the pipeline: after handoff there is nothing
        special about a generated project. It is a repository with a pinned
        snapshot, so it goes through the same contract, approval, tool-gateway
        and verification machinery as any other repository.
        """

        if genesis.scaffold_id is None or genesis.snapshot_id is None:
            raise GenesisError(
                "A handoff requires a scaffolded, pinned project",
                hint=(
                    f"Run `maya genesis scaffold {genesis.slug} --path <dir>` first, and "
                    "check that it reported a pinned snapshot."
                ),
            )
        scaffold = self.geneses.scaffold(genesis.scaffold_id)
        spec = self.geneses.spec(genesis.spec_id) if genesis.spec_id else None
        plan = self.geneses.plan(genesis.plan_id) if genesis.plan_id else None
        if spec is None or plan is None:
            raise GenesisError("The genesis is missing its specification or plan")

        task_goal = goal or (
            f"Implement the first working version of {genesis.title}: {spec.problem}"
        )
        paths = allowed_paths or sorted({item.path.split("/")[0] for item in scaffold.files})
        if not paths:
            paths = ["."]
        # A handoff task's checks are the plan's declared commands, so the
        # first thing the project can claim is that its own scaffold builds.
        checks = [
            CheckSpec(
                key=f"plan_check_{index}",
                gate=VerificationGate.FUNCTIONAL,
                kind=CheckKind.COMMAND,
                title=f"Declared plan check {index}: {' '.join(argv)}",
                argv=list(argv),
                timeout_seconds=300,
                criteria=[f"AC{index}" if index <= len(spec.acceptance_criteria) else "AC1"],
            )
            for index, argv in enumerate(plan.verification_commands, start=1)
        ]
        task, contract = self.task_service.create_task(
            project_id=genesis.project_id,
            title=f"Implement {genesis.title}",
            goal=task_goal,
            task_type=TaskType.ENGINEERING_CHANGE,
            snapshot_id=genesis.snapshot_id,
            allowed_paths=paths,
            acceptance_criteria=list(spec.acceptance_criteria),
            verification_checks=checks,
        )
        genesis.task_id = task.id
        genesis.status = GenesisStatus.HANDED_OFF
        with self.db.transaction():
            self.geneses.update(genesis)
            self._event(
                EventType.GENESIS_HANDED_OFF,
                genesis,
                entity_type="task",
                entity_id=task.id,
                payload={"contract": contract.id, "checks": len(checks)},
            )
        return task, contract


__all__ = [
    "GenesisService",
    "GenesisStart",
    "ScaffoldOutcome",
    "plan_markdown",
    "spec_markdown",
]
