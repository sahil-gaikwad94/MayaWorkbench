"""Project genesis: idea -> specification -> plan -> scaffold -> pinned task.

The emphasis here is that a genesis produces *real* things, not plausible
strings:

* the scaffold's own declared verification commands are actually executed and
  must pass, because the feature's central claim is that the first handoff
  starts from a tree that builds;
* the first commit is a real 40-character Git commit and the snapshot is pinned
  from it;
* the handoff produces an ordinary ``TaskContract`` whose checks are the plan's
  commands, so generated projects inherit every existing guarantee;
* unsafe targets, unsafe paths and out-of-order stages are refused rather than
  silently repaired.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from mayaworkbench.cli.main import main
from mayaworkbench.domain.enums import (
    GenesisDecisionKind,
    GenesisStatus,
    ScaffoldStrategy,
)
from mayaworkbench.errors import ConflictError, GenesisError, NotFoundError
from mayaworkbench.genesis.analysis import (
    ProjectKind,
    analyze_idea,
    clean_text,
    derive_package_name,
    derive_title,
    slugify_title,
    user_story,
)
from mayaworkbench.genesis.scaffold import (
    ScaffoldError,
    ScaffoldRequest,
    render_scaffold,
    validate_relative_path,
    write_scaffold,
)


# --------------------------------------------------------------------- analysis
def test_idea_analysis_is_deterministic():
    idea = "Build a CLI that tracks expenses and prints a monthly summary"
    first = analyze_idea(idea)
    second = analyze_idea(idea)
    assert first.title == second.title
    assert first.slug == second.slug
    assert [item.text for item in first.features] == [item.text for item in second.features]
    assert first.stack == second.stack


def test_idea_analysis_records_kind_evidence():
    cli = analyze_idea("a CLI tool with subcommands for renaming files")
    api = analyze_idea("an API with endpoints to create and list todos")
    assert cli.kind == ProjectKind.CLI_TOOL
    assert "cli" in cli.kind_evidence
    assert api.kind == ProjectKind.API_SERVICE
    assert api.kind_evidence


def test_kind_signals_match_words_not_substrings():
    """A short signal must not fire inside an unrelated word.

    Substring matching turned "builds" into the web signal ``ui`` and "space"
    into ``spa``, so a Rust build tool and a physics library were scaffolded as
    static web pages instead of an application and a library.
    """

    rust = analyze_idea("a tool that builds Rust binaries for embedded devices")
    assert rust.kind == ProjectKind.APPLICATION
    assert "ui" not in rust.kind_evidence

    physics = analyze_idea("a space simulation library for physics students")
    assert physics.kind == ProjectKind.LIBRARY
    assert "spa" not in physics.kind_evidence

    capital = analyze_idea("a capital markets report generator")
    assert capital.kind != ProjectKind.API_SERVICE


def test_kind_signals_still_match_plurals_and_inflections():
    assert analyze_idea("a CLI that trains models").kind == ProjectKind.ML_EXPERIMENT
    assert analyze_idea("an API with two endpoints").kind == ProjectKind.API_SERVICE
    assert analyze_idea("a tool for processing web apps").kind == ProjectKind.WEB_APP


def test_analysis_marks_stack_as_assumed_not_stated():
    analysis = analyze_idea("a library for parsing CSV files")
    assert analysis.stack
    # Nothing in the sentence named Python, so claiming it as stated would be a lie.
    assert all(item.source == "ASSUMED" for item in analysis.stack)
    assert analysis.assumptions


def test_criteria_are_unique_and_observable():
    analysis = analyze_idea("a CLI that converts images and reports progress")
    assert analysis.criteria
    assert len(set(analysis.criteria)) == len(analysis.criteria)
    assert any("builds without errors" in item for item in analysis.criteria)


def test_title_never_truncates_mid_word():
    idea = (
        "Build a CLI that tracks expenses, stores them in a local file, "
        "and prints a monthly summary"
    )
    title = derive_title(idea)
    assert not title.endswith(" P")
    assert len(title) <= 60
    # Every word of the title appears in the idea.
    for word in title.lower().replace(",", " ").split():
        assert word in idea.lower()


def test_slug_is_bounded_and_readable():
    slug = slugify_title("CLI That Tracks Expenses, Stores Them In A Local File")
    assert slug == "cli-tracks-expenses-stores-them"
    assert len(slug) <= 48


def test_package_name_is_a_valid_short_identifier():
    import re

    name = derive_package_name("cli-that-tracks-expenses-stores-them-in-a-local-file")
    assert re.fullmatch(r"[a-z][a-z0-9_]*", name), name
    assert len(name) <= 32


def test_clean_text_strips_control_characters_and_bounds_length():
    assert clean_text("hello\x00\x07world\n\n next") == "hello world next"
    assert len(clean_text("a" * 50_000)) == 20_000


def test_empty_idea_is_refused():
    with pytest.raises(ValueError):
        analyze_idea("   \n\t  ")


def test_unicode_idea_does_not_crash_analysis():
    analysis = analyze_idea("a CLI that säubert Daten und prüft Berichte — 日本語も")
    assert analysis.title
    assert analysis.slug


# --------------------------------------------------------------------- scaffold
def test_expand_all_kinds_produce_a_rendered_tree():
    ideas = [
        "a CLI that renames photos by date",
        "an API with endpoints to create and list todos",
        "a website landing page for a bakery",
        "a library for parsing CSV files",
        "an automation bot that syncs files on a schedule",
        "a machine learning experiment that trains a classifier",
    ]
    for idea in ideas:
        analysis = analyze_idea(idea)
        files = render_scaffold(ScaffoldRequest(analysis=analysis))
        paths = {item.path for item in files}
        assert "README.md" in paths
        assert "SPEC.md" in paths
        assert "PLAN.md" in paths
        assert ".gitignore" in paths
        assert len(files) == len(paths)


def test_default_template_declares_commands_that_actually_pass(tmp_path: Path):
    """The central claim: a scaffold builds, verified by running its own checks."""

    analysis = analyze_idea("a CLI that tracks expenses and prints a summary")
    files = render_scaffold(ScaffoldRequest(analysis=analysis))
    result = write_scaffold(tmp_path / "expense", files)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    for argv in analysis.verification_commands:
        completed = subprocess.run(
            argv,
            cwd=result.root,
            capture_output=True,
            text=True,
            timeout=180,
            env=env,
        )
        assert completed.returncode == 0, (
            f"{' '.join(argv)} failed in the scaffold:\n"
            f"{completed.stdout}\n{completed.stderr}"
        )


def test_api_template_declares_commands_that_actually_pass(tmp_path: Path):
    analysis = analyze_idea("an API with endpoints to create and list todos")
    files = render_scaffold(ScaffoldRequest(analysis=analysis))
    result = write_scaffold(tmp_path / "api", files)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    for argv in analysis.verification_commands:
        completed = subprocess.run(
            argv, cwd=result.root, capture_output=True, text=True, timeout=180, env=env
        )
        assert completed.returncode == 0, completed.stderr


def test_scaffold_refuses_unsafe_paths():
    for bad in [
        "../escape.py",
        "/absolute.py",
        ".git/config",
        "a/../../b.py",
        "node_modules/x.js",
        ".venv/bin/python",
        "a\\b.py",
        "",
    ]:
        with pytest.raises(ScaffoldError):
            validate_relative_path(bad)


def test_scaffold_refuses_a_non_empty_target(tmp_path: Path):
    target = tmp_path / "occupied"
    target.mkdir()
    (target / "important.txt").write_text("keep me", encoding="utf-8")
    analysis = analyze_idea("a CLI for notes")
    files = render_scaffold(ScaffoldRequest(analysis=analysis))
    with pytest.raises(ScaffoldError):
        write_scaffold(target, files)
    assert (target / "important.txt").read_text(encoding="utf-8") == "keep me"


def test_scaffold_refuses_to_overwrite_an_existing_file(tmp_path: Path):
    analysis = analyze_idea("a CLI for notes")
    files = render_scaffold(ScaffoldRequest(analysis=analysis))
    write_scaffold(tmp_path / "p", files)
    with pytest.raises(ScaffoldError):
        write_scaffold(tmp_path / "p", files)


@pytest.mark.skipif(os.name != "posix", reason="directory modes are POSIX-specific")
def test_overwrite_does_not_change_existing_directory_permissions(tmp_path: Path):
    """`--overwrite` must not chmod directories it did not create.

    The writer used to walk the whole target and chmod every directory to 0755,
    silently loosening the permissions of an existing project it was writing
    into.
    """

    target = tmp_path / "existing"
    target.mkdir()
    private = target / "private"
    private.mkdir()
    private.chmod(0o700)
    analysis = analyze_idea("a library for notes")
    files = render_scaffold(ScaffoldRequest(analysis=analysis))
    write_scaffold(target, files, overwrite=True)
    assert stat.S_IMODE(private.stat().st_mode) == 0o700
    # Directories the scaffold created are still normalised.
    assert stat.S_IMODE((target / "tests").stat().st_mode) == 0o755


def test_model_strategy_without_files_is_refused():
    analysis = analyze_idea("a CLI for notes")
    with pytest.raises(ScaffoldError):
        render_scaffold(ScaffoldRequest(analysis=analysis, strategy=ScaffoldStrategy.MODEL))


def test_model_strategy_keeps_local_documents():
    analysis = analyze_idea("a CLI for notes")
    files = render_scaffold(
        ScaffoldRequest(
            analysis=analysis,
            strategy=ScaffoldStrategy.MODEL,
            extra_files=(("main.py", "print('hi')\n"),),
        )
    )
    by_path = {item.path: item for item in files}
    assert by_path["main.py"].origin.value == "MODEL"
    assert by_path["SPEC.md"].origin.value == "DOCUMENT"


def test_generated_gitignore_excludes_local_secret_files():
    """A scaffolded project must not commit a .env created later."""

    analysis = analyze_idea("a CLI for notes")
    files = {item.path: item.content for item in render_scaffold(ScaffoldRequest(analysis=analysis))}
    ignored = files[".gitignore"].splitlines()
    assert ".env" in ignored
    assert ".env.*" in ignored
    assert "!.env.example" in ignored


def test_empty_strategy_writes_documents_only(tmp_path: Path):
    analysis = analyze_idea("a CLI for notes")
    files = render_scaffold(ScaffoldRequest(analysis=analysis, strategy=ScaffoldStrategy.EMPTY))
    assert {item.path for item in files} == {"README.md", "SPEC.md", "PLAN.md", ".gitignore"}
    result = write_scaffold(tmp_path / "docs-only", files)
    assert (result.root / "SPEC.md").is_file()


# ---------------------------------------------------------------------- service
def test_start_records_questions_and_assumed_stack(services, project):
    outcome = services.genesis_service.start(
        project, "a CLI that tracks expenses and prints a summary"
    )
    assert outcome.genesis.status == GenesisStatus.NEEDS_CLARIFICATION
    assert outcome.questions
    assert all(item.ordinal >= 1 for item in outcome.questions)
    assert all(item.rationale for item in outcome.questions)
    # No question is answered yet, so the spec cannot be written.
    assert all(not item.resolved for item in outcome.questions)


def test_same_idea_resumes_but_a_different_idea_gets_its_own_slug(services, project):
    service = services.genesis_service
    first = service.start(project, "a CLI that tracks expenses and prints a summary")
    again = service.start(project, "a CLI that tracks expenses and prints a summary")
    assert again.reused is True
    assert again.genesis.id == first.genesis.id

    other = service.start(project, "a CLI that tracks expenses and prints a summary!")
    assert other.reused is False
    assert other.genesis.id != first.genesis.id
    assert other.genesis.slug != first.genesis.slug


def test_spec_is_refused_while_a_question_is_open(services, project):
    genesis = services.genesis_service.start(project, "a CLI for notes").genesis
    with pytest.raises(GenesisError) as excinfo:
        services.genesis_service.write_spec(genesis)
    assert "still open" in str(excinfo.value)


def test_answering_records_who_answered_and_is_append_only(services, project):
    service = services.genesis_service
    genesis = service.start(project, "a CLI for notes").genesis
    question = service.answer(genesis, ordinal=1, answer="add, list, remove")
    assert question.answer == "add, list, remove"
    assert question.answered_by == "local-user"
    assert question.assumed is False
    with pytest.raises(ConflictError):
        service.answer(genesis, ordinal=1, answer="something else")


def test_assuming_records_decisions_not_invented_answers(services, project):
    service = services.genesis_service
    genesis = service.start(project, "a CLI for notes").genesis
    service.answer_all(genesis, assumed_default="standard library only")
    questions = services.genesis_store.questions(genesis.id)
    assert questions
    assert all(item.assumed for item in questions)
    decisions = services.genesis_store.decisions(genesis.id)
    assumed = [item for item in decisions if item.kind == GenesisDecisionKind.ASSUMED]
    assert assumed
    assert all(item.rationale.strip() for item in assumed)
    assert all(item.source_question_id for item in assumed)


def test_assuming_requires_an_explicit_statement(services, project):
    genesis = services.genesis_service.start(project, "a CLI for notes").genesis
    with pytest.raises(GenesisError):
        services.genesis_service.answer_all(genesis, assumed_default="   ")


def test_spec_and_plan_are_versioned_and_hash_addressed(services, project):
    service = services.genesis_service
    genesis = service.start(project, "a CLI that tracks expenses").genesis
    service.answer_all(genesis, assumed_default="standard library only")
    spec, _ = service.write_spec(genesis)
    genesis = service.get(genesis.id)
    assert genesis.status == GenesisStatus.SPECIFIED
    assert spec.version == 1
    assert len(spec.content_sha256) == 64
    # The assumptions are carried into the spec, not lost.
    assert spec.assumptions

    plan, _ = service.write_plan(genesis)
    genesis = service.get(genesis.id)
    assert genesis.status == GenesisStatus.PLANNED
    assert plan.version == 1
    assert plan.spec_id == spec.id

    spec2, _ = service.write_spec(service.get(genesis.id))
    assert spec2.version == 2


def test_plan_requires_a_spec(services, project):
    genesis = services.genesis_service.start(project, "a CLI for notes").genesis
    with pytest.raises(GenesisError):
        services.genesis_service.write_plan(genesis)


def _ready_genesis(service, project, idea: str = "a CLI for notes"):
    genesis = service.start(project, idea).genesis
    service.answer_all(genesis, assumed_default="standard library only")
    service.write_spec(genesis)
    genesis = service.get(genesis.id)
    service.write_plan(genesis)
    return service.get(genesis.id)


def test_scaffold_refuses_to_commit_an_existing_repository(services, project, tmp_path):
    """A scaffold must never commit a user's existing repository.

    `git init` in an existing repository is a no-op, so the old `git add -A`
    then committed the user's unrelated files (including a secret) into a
    commit labelled "Initial scaffold from a project idea".
    """

    target = tmp_path / "existing-repo"
    target.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=target, check=True)
    (target / "tracked.txt").write_text("user work\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=target, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=user@example.test",
            "-c",
            "user.name=User",
            "commit",
            "-qm",
            "user work",
        ],
        cwd=target,
        check=True,
    )
    (target / "secret.txt").write_text("SECRET=xyz\n", encoding="utf-8")

    genesis = _ready_genesis(services.genesis_service, project)
    with pytest.raises(GenesisError):
        services.genesis_service.scaffold(genesis, target, overwrite=True)

    # Refused before writing anything, and the user's history is untouched.
    assert not (target / "README.md").exists()
    log = subprocess.run(
        ["git", "log", "--format=%s"], cwd=target, capture_output=True, text=True, check=True
    ).stdout
    assert "Initial scaffold" not in log
    assert (target / "secret.txt").read_text(encoding="utf-8") == "SECRET=xyz\n"


def test_scaffold_commit_stages_only_scaffold_files(services, project, tmp_path):
    """`--overwrite` into a non-empty directory must not commit its old files."""

    target = tmp_path / "with-notes"
    target.mkdir()
    (target / "notes.txt").write_text("preexisting notes\n", encoding="utf-8")

    genesis = _ready_genesis(services.genesis_service, project)
    outcome = services.genesis_service.scaffold(genesis, target, overwrite=True)

    changed = subprocess.run(
        ["git", "show", "--pretty=format:", "--name-only", "HEAD"],
        cwd=outcome.scaffold.root_path,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert "README.md" in changed
    assert "notes.txt" not in changed
    assert (target / "notes.txt").read_text(encoding="utf-8") == "preexisting notes\n"


def test_scaffold_creates_a_real_commit_and_pins_a_snapshot(services, project, tmp_path):
    service = services.genesis_service
    genesis = service.start(project, "a CLI that tracks expenses").genesis
    service.answer_all(genesis, assumed_default="standard library only")
    service.write_spec(genesis)
    genesis = service.get(genesis.id)
    service.write_plan(genesis)
    genesis = service.get(genesis.id)

    outcome = service.scaffold(genesis, tmp_path / "expense")
    assert outcome.scaffold.commit_sha is not None
    assert len(outcome.scaffold.commit_sha) == 40
    assert outcome.snapshot is not None
    assert outcome.snapshot.commit_sha == outcome.scaffold.commit_sha
    assert outcome.scaffold.files
    assert outcome.scaffold.total_bytes > 0
    assert outcome.genesis.status == GenesisStatus.SCAFFOLDED

    # The commit is real and the tree is clean.
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=outcome.scaffold.root_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert head.stdout.strip() == outcome.scaffold.commit_sha
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=outcome.scaffold.root_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert status.stdout.strip() == ""


def test_scaffold_requires_a_plan(services, project, tmp_path):
    genesis = services.genesis_service.start(project, "a CLI for notes").genesis
    with pytest.raises(GenesisError):
        services.genesis_service.scaffold(genesis, tmp_path / "x")


def test_handoff_produces_an_ordinary_contracted_task(services, project, tmp_path):
    service = services.genesis_service
    genesis = service.start(project, "a CLI that tracks expenses").genesis
    service.answer_all(genesis, assumed_default="standard library only")
    service.write_spec(genesis)
    service.write_plan(service.get(genesis.id))
    service.scaffold(service.get(genesis.id), tmp_path / "expense")

    task, contract = service.handoff(service.get(genesis.id))
    assert task.id.startswith("task_")
    assert contract.snapshot_id == service.get(genesis.id).snapshot_id
    assert contract.acceptance_criteria
    assert contract.verification_checks
    # The checks are the plan's declared commands, executed as argv arrays.
    plan = services.genesis_store.plan(service.get(genesis.id).plan_id)
    assert [list(chk.argv) for chk in contract.verification_checks] == [
        list(argv) for argv in plan.verification_commands
    ]
    assert all(isinstance(chk.argv, list) for chk in contract.verification_checks)
    assert service.get(genesis.id).status == GenesisStatus.HANDED_OFF


def test_handoff_requires_a_scaffold(services, project):
    genesis = services.genesis_service.start(project, "a CLI for notes").genesis
    with pytest.raises(GenesisError):
        services.genesis_service.handoff(genesis)


def test_resolve_refuses_an_unknown_reference(services, project):
    with pytest.raises(NotFoundError):
        services.genesis_service.resolve(project, "does-not-exist")


def test_a_requirement_after_a_comma_and_conjunction_is_kept():
    """"..., and prints a monthly summary" is a requirement, not punctuation."""
    analysis = analyze_idea(
        "a CLI that tracks expenses, stores them locally, and prints a monthly summary"
    )
    texts = [item.text.lower() for item in analysis.features]
    assert any("prints a monthly summary" in text for text in texts), texts


def test_requirements_are_phrased_as_grammatical_english():
    analysis = analyze_idea("a CLI that tracks expenses and stores them locally")
    stories = [user_story(item.text) for item in analysis.features]
    # The old template produced "As a user, I want tracks expenses".
    assert all("want to " in story for story in stories), stories
    assert not any("want to tracks" in story for story in stories), stories
    assert any("can track expenses" in item for item in analysis.criteria)
    assert "must: track expenses" in analysis.summary


# -------------------------------------------------------------------------- CLI
def test_cli_genesis_start_works_on_a_fresh_home(home, capsys):
    """The first documented command must not need `maya init` first."""

    idea = "a CLI that renames photos by date"
    assert main(["--home", str(home), "genesis", "start", idea]) == 0
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "No project exists yet" not in combined
    assert "Recorded idea as genesis" in captured.out


def test_cli_end_to_end(services, project, home, tmp_path, capsys):
    env_home = str(home)
    idea = "a CLI that tracks expenses and prints a summary"
    assert main(["--home", env_home, "genesis", "start", idea, "--project", project.slug]) == 0
    slug = services.genesis_store.list(project_id=project.id)[0].slug

    assert (
        main(
            [
                "--home",
                env_home,
                "genesis",
                "answer",
                slug,
                "--assume",
                "standard library only",
            ]
        )
        == 0
    )
    assert main(["--home", env_home, "genesis", "spec", slug, "--project", project.slug]) == 0
    assert main(["--home", env_home, "genesis", "plan", slug, "--project", project.slug]) == 0
    target = tmp_path / "cli-project"
    assert (
        main(
            [
                "--home",
                env_home,
                "genesis",
                "scaffold",
                slug,
                "--path",
                str(target),
                "--project",
                project.slug,
            ]
        )
        == 0
    )
    assert (target / "README.md").is_file()
    assert (
        main(
            [
                "--home",
                env_home,
                "genesis",
                "handoff",
                slug,
                "--project",
                project.slug,
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert "Created task" in captured.out or "handed off" in captured.out


def test_genesis_start_input_errors_use_the_json_error_envelope(home, capsys):
    """A usage error must keep the documented --json contract.

    `genesis start` raised SystemExit with plain text, which bypassed both the
    typed error envelope and the documented exit code 2.
    """

    code = main(
        [
            "--home",
            str(home),
            "--json",
            "genesis",
            "start",
            "--from-file",
            str(Path("nope") / "missing-idea.txt"),
        ]
    )
    assert code == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.err)
    assert payload["code"] == "USAGE_ERROR"
    assert "does not exist" in payload["error"]


def test_cli_run_does_every_stage(services, project, home, tmp_path):
    idea = "an API with endpoints to list todos"
    assert main(["--home", str(home), "genesis", "start", idea, "--project", project.slug]) == 0
    slug = services.genesis_store.list(project_id=project.id)[0].slug
    code = main(
        [
            "--home",
            str(home),
            "genesis",
            "run",
            slug,
            "--path",
            str(tmp_path / "api"),
            "--assume",
            "standard library only",
            "--project",
            project.slug,
        ]
    )
    assert code == 0
    stored = services.genesis_service.get(slug if slug.startswith("gen_") else [
        item.id for item in services.genesis_store.list(project_id=project.id)
    ][0])
    assert stored.status == GenesisStatus.HANDED_OFF
    assert stored.task_id


def test_cli_run_requires_an_assumption_when_questions_are_open(services, project, home, tmp_path):
    assert (
        main(
            [
                "--home",
                str(home),
                "genesis",
                "start",
                "a CLI for notes",
                "--project",
                project.slug,
            ]
        )
        == 0
    )
    slug = services.genesis_store.list(project_id=project.id)[0].slug
    with pytest.raises(SystemExit):
        main(
            [
                "--home",
                str(home),
                "genesis",
                "run",
                slug,
                "--path",
                str(tmp_path / "notes"),
                "--project",
                project.slug,
            ]
        )


def test_cli_list_and_show_are_json_safe(services, project, home, capsys):
    assert (
        main(
            [
                "--home",
                str(home),
                "genesis",
                "start",
                "a CLI for notes",
                "--project",
                project.slug,
            ]
        )
        == 0
    )
    slug = services.genesis_store.list(project_id=project.id)[0].slug
    assert main(["--home", str(home), "--json", "genesis", "list", "--project", project.slug]) == 0
    assert main(["--home", str(home), "--json", "genesis", "show", slug, "--project", project.slug]) == 0
    out = capsys.readouterr().out
    assert slug in out
