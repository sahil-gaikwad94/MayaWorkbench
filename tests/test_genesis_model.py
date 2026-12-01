"""The MODEL scaffold strategy: a real provider, a validated proposal, no authority.

These tests exist because the earlier status was honest about a gap: the
renderer and provenance rails for ``--strategy MODEL`` existed, but nothing
could *produce* a proposal. They cover the three things that make the feature
real rather than a label:

* the proposal boundary refuses unsafe paths, reserved documents, duplicates
  and over-budget files before any write;
* a configured provider is asked with a closed JSON schema and its answer is
  parsed into the pipeline (with the invocation recorded by the gateway);
* the genesis service scaffolds, commits and pins exactly as the TEMPLATE
  strategy does, and blocks with a recorded reason when no provider is
  available or the proposal is invalid.
"""

from __future__ import annotations

import json

import pytest

from mayaworkbench.cli.main import main
from mayaworkbench.config import Settings
from mayaworkbench.domain.enums import (
    GenesisStatus,
    ScaffoldFileOrigin,
    ScaffoldStrategy,
)
from mayaworkbench.errors import GenesisError, ModelError
from mayaworkbench.genesis.analysis import analyze_idea
from mayaworkbench.genesis.model_scaffold import (
    MAX_PROPOSAL_FILES,
    ModelScaffoldProposer,
    ScaffoldProposal,
    ScaffoldProposalError,
    build_messages,
    parse_proposal,
    proposal_json_schema,
)
from mayaworkbench.genesis.scaffold import MAX_SCAFFOLD_FILE_BYTES
from mayaworkbench.genesis.service import GenesisService
from mayaworkbench.models.base import ModelCapabilities, ModelResponse
from mayaworkbench.models.gateway import ModelGateway

# --------------------------------------------------------------------- helpers
def _service(services, proposer=None) -> GenesisService:
    return GenesisService(
        db=services.db,
        geneses=services.genesis_store,
        events=services.events,
        artifacts=services.artifacts,
        projects=services.projects,
        repository_service=services.repository_service,
        indexer=services.indexer,
        task_service=services.task_service,
        scaffold_proposer=proposer,
    )


def _ready(service: GenesisService, project):
    genesis = service.start(project, "a CLI that tracks expenses and prints a summary").genesis
    service.answer_all(genesis, assumed_default="standard library only")
    genesis = service.get(genesis.id)
    service.write_spec(genesis)
    genesis = service.get(genesis.id)
    service.write_plan(genesis)
    return service.get(genesis.id)


class _ScriptedProposer:
    def __init__(self, files=None, error: Exception | None = None) -> None:
        self.files = files or (("src/notes/cli.py", "print('hi')\n"),)
        self.error = error
        self.calls: list[dict] = []

    def propose(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return ScaffoldProposal(files=tuple(self.files), provider="fake", model="fake-1")


class _FakeProvider:
    name = "fake"
    model = "fake-1"

    def __init__(self, payload=None, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.requests: list = []

    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(structured_output=True, provider_family="fake")

    def generate(self, request):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return ModelResponse(
            text=json.dumps(self.payload),
            structured=self.payload,
            provider="fake",
            model="fake-1",
            used_structured_output=True,
        )


def _gateway(services, provider) -> ModelGateway:
    settings = Settings.model_validate(
        {
            "model": {
                "provider": "openai_compatible",
                "model": "fake-1",
                "api_key_env": "MAYA_MODEL_API_KEY",
            },
            "data_policy": "BYOK_REMOTE_MODEL",
        }
    )
    return ModelGateway(
        settings,
        services.invocations,
        services.events,
        provider_factory=lambda _settings: provider,
    )


_VALID = {"files": [{"path": "src/notes/cli.py", "content": "print('hi')\n"}]}


# ------------------------------------------------------------ proposal parsing
def test_parse_proposal_accepts_a_bounded_tree():
    files = parse_proposal(
        {
            "files": [
                {"path": "src/notes/cli.py", "content": "print('hi')\n"},
                {"path": "tests/test_cli.py", "content": ""},
            ]
        }
    )
    assert files == (
        ("src/notes/cli.py", "print('hi')\n"),
        ("tests/test_cli.py", ""),
    )


def test_parse_proposal_accepts_a_fenced_text_answer():
    files = parse_proposal(None, text="```json\n" + json.dumps(_VALID) + "\n```")
    assert files[0][0] == "src/notes/cli.py"


@pytest.mark.parametrize(
    "payload",
    [
        {"files": []},
        {},
        [],
        {"files": [{"path": "ok.py"}]},
        {"files": [{"path": 3, "content": "x"}]},
        {"files": [{"path": "a.py", "content": "x"}], "notes": "extra"},
        {"files": [{"path": "/etc/passwd", "content": "x"}]},
        {"files": [{"path": "../escape.py", "content": "x"}]},
        {"files": [{"path": ".git/config", "content": "x"}]},
        {"files": [{"path": "SPEC.md", "content": "replaced"}]},
        {"files": [{"path": "README.md", "content": "replaced"}]},
        {
            "files": [
                {"path": "a.py", "content": "x"},
                {"path": "a.py", "content": "y"},
            ]
        },
    ],
)
def test_parse_proposal_refuses_anything_it_cannot_vouch_for(payload):
    with pytest.raises(ScaffoldProposalError):
        parse_proposal(payload)


def test_parse_proposal_refuses_an_oversized_file():
    with pytest.raises(ScaffoldProposalError) as excinfo:
        parse_proposal(
            {"files": [{"path": "big.py", "content": "x" * (MAX_SCAFFOLD_FILE_BYTES + 1)}]}
        )
    assert "limit" in str(excinfo.value)


def test_parse_proposal_refuses_too_many_files():
    payload = {
        "files": [
            {"path": f"f{index}.py", "content": "x"}
            for index in range(MAX_PROPOSAL_FILES + 1)
        ]
    }
    with pytest.raises(ScaffoldProposalError):
        parse_proposal(payload)


def test_parse_proposal_refuses_an_empty_answer():
    with pytest.raises(ScaffoldProposalError):
        parse_proposal(None, text="no json here")
    with pytest.raises(ScaffoldProposalError):
        parse_proposal(None, text="")


def test_proposal_schema_is_closed_and_matches_the_limits():
    schema = proposal_json_schema()
    assert schema["additionalProperties"] is False
    files = schema["properties"]["files"]
    assert files["maxItems"] == MAX_PROPOSAL_FILES
    assert files["items"]["additionalProperties"] is False
    assert files["items"]["required"] == ["path", "content"]


def test_prompt_states_the_reserved_paths_and_the_declared_commands():
    analysis = analyze_idea("a CLI that tracks expenses and prints a summary")
    messages = build_messages(analysis, "SPEC BODY", "PLAN BODY")
    assert [item.role for item in messages] == ["system", "user"]
    system = messages[0].content
    assert "README.md" in system and "SPEC.md" in system and ".gitignore" in system
    assert "standard library" in system
    assert analysis.idea in messages[1].content
    for argv in analysis.verification_commands:
        assert " ".join(argv) in messages[1].content


# ---------------------------------------------------------------- the proposer
def test_proposer_asks_once_with_a_schema_and_returns_files(services, project, monkeypatch):
    monkeypatch.setenv("MAYA_MODEL_API_KEY", "sk-test-canary")
    provider = _FakeProvider(payload=_VALID)
    proposer = ModelScaffoldProposer(_gateway(services, provider))
    analysis = analyze_idea("a CLI that tracks expenses")

    proposal = proposer.propose(
        project_id=project.id,
        analysis=analysis,
        spec_markdown="SPEC",
        plan_markdown="PLAN",
    )

    assert proposal.files == (("src/notes/cli.py", "print('hi')\n"),)
    assert (proposal.provider, proposal.model) == ("fake", "fake-1")
    assert len(provider.requests) == 1
    request = provider.requests[0]
    assert request.json_schema == proposal_json_schema()
    assert request.purpose == "genesis.scaffold"
    rows = services.db.fetchall("SELECT * FROM model_invocations")
    assert len(rows) == 1
    assert rows[0]["status"] == "SUCCEEDED"


def test_proposer_fails_closed_without_a_key_and_spends_nothing(
    services, project, monkeypatch
):
    monkeypatch.delenv("MAYA_MODEL_API_KEY", raising=False)
    provider = _FakeProvider(payload=_VALID)
    proposer = ModelScaffoldProposer(_gateway(services, provider))
    with pytest.raises(ScaffoldProposalError) as excinfo:
        proposer.propose(
            project_id=project.id,
            analysis=analyze_idea("a CLI"),
            spec_markdown="",
            plan_markdown="",
        )
    assert "callable model provider" in str(excinfo.value)
    assert provider.requests == []
    assert services.db.fetchall("SELECT * FROM model_invocations") == []


def test_proposer_turns_a_provider_failure_into_a_typed_refusal(
    services, project, monkeypatch
):
    monkeypatch.setenv("MAYA_MODEL_API_KEY", "sk-test-canary")
    provider = _FakeProvider(error=ModelError("provider exploded", error_class="protocol"))
    proposer = ModelScaffoldProposer(_gateway(services, provider))
    with pytest.raises(ScaffoldProposalError) as excinfo:
        proposer.propose(
            project_id=project.id,
            analysis=analyze_idea("a CLI"),
            spec_markdown="",
            plan_markdown="",
        )
    assert "could not propose" in str(excinfo.value)
    rows = services.db.fetchall("SELECT * FROM model_invocations")
    assert [row["status"] for row in rows] == ["FAILED"]


# ------------------------------------------------------------ service pipeline
def test_model_strategy_scaffolds_commits_and_pins(services, project, tmp_path):
    proposer = _ScriptedProposer(
        files=(
            ("src/expenses/cli.py", "print('expenses')\n"),
            ("tests/test_cli.py", "def test_ok():\n    assert True\n"),
        )
    )
    service = _service(services, proposer)
    genesis = _ready(service, project)

    outcome = service.scaffold(genesis, tmp_path / "model-project", strategy=ScaffoldStrategy.MODEL)

    assert outcome.genesis.status == GenesisStatus.SCAFFOLDED
    assert outcome.snapshot is not None
    assert len(outcome.scaffold.commit_sha or "") == 40
    by_path = {item.path: item for item in outcome.scaffold.files}
    assert by_path["src/expenses/cli.py"].origin == ScaffoldFileOrigin.MODEL
    assert by_path["tests/test_cli.py"].origin == ScaffoldFileOrigin.MODEL
    # The provenance documents were not replaced by the model.
    assert by_path["SPEC.md"].origin == ScaffoldFileOrigin.DOCUMENT
    assert by_path["README.md"].origin == ScaffoldFileOrigin.DOCUMENT
    assert (outcome.result.root / "src/expenses/cli.py").read_text(encoding="utf-8") == (
        "print('expenses')\n"
    )
    assert proposer.calls and proposer.calls[0]["project_id"] == project.id

    details = outcome.genesis.details["model_scaffold"]
    assert details["provider"] == "fake"
    assert details["files"] == 2
    manifest = json.loads(services.artifacts.read_text(details["manifest_artifact"]))
    assert {item["path"] for item in manifest["files"]} == {
        "src/expenses/cli.py",
        "tests/test_cli.py",
    }
    assert all(len(item["sha256"]) == 64 for item in manifest["files"])


def test_model_strategy_without_a_proposer_blocks_with_a_reason(services, project, tmp_path):
    service = _service(services, None)
    genesis = _ready(service, project)
    target = tmp_path / "no-proposer"

    with pytest.raises(GenesisError) as excinfo:
        service.scaffold(genesis, target, strategy=ScaffoldStrategy.MODEL)

    assert "MODEL" in str(excinfo.value)
    stored = service.get(genesis.id)
    assert stored.status == GenesisStatus.BLOCKED
    assert "MODEL" in stored.details["blocked_reason"]
    assert not target.exists()


def test_an_invalid_proposal_blocks_and_writes_nothing(services, project, tmp_path):
    proposer = _ScriptedProposer(files=(("../escape.py", "owned"),))
    service = _service(services, proposer)
    genesis = _ready(service, project)
    target = tmp_path / "escape-target"

    with pytest.raises(GenesisError):
        service.scaffold(genesis, target, strategy=ScaffoldStrategy.MODEL)

    assert service.get(genesis.id).status == GenesisStatus.BLOCKED
    assert not target.exists()


def test_a_proposer_error_blocks_and_is_reported(services, project, tmp_path):
    proposer = _ScriptedProposer(error=ScaffoldProposalError("no usable proposal"))
    service = _service(services, proposer)
    genesis = _ready(service, project)
    target = tmp_path / "error-target"

    with pytest.raises(GenesisError) as excinfo:
        service.scaffold(genesis, target, strategy=ScaffoldStrategy.MODEL)

    assert "no usable proposal" in str(excinfo.value)
    stored = service.get(genesis.id)
    assert stored.status == GenesisStatus.BLOCKED
    assert "no usable proposal" in stored.details["blocked_reason"]
    assert not target.exists()


# ------------------------------------------------------------------------- CLI
def test_cli_model_strategy_refuses_honestly_without_a_provider(
    services, project, home, tmp_path, capsys, monkeypatch
):
    monkeypatch.delenv("MAYA_MODEL_API_KEY", raising=False)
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
    target = tmp_path / "model-cli"
    capsys.readouterr()
    code = main(
        [
            "--home",
            env_home,
            "genesis",
            "scaffold",
            slug,
            "--path",
            str(target),
            "--strategy",
            "MODEL",
            "--project",
            project.slug,
        ]
    )
    err = capsys.readouterr().err
    assert code != 0
    assert "model provider" in err
    assert not target.exists()
