"""Environment briefing for the agent and read-only history access (Phase 8)."""

from __future__ import annotations

import json
import subprocess

import pytest

from mayaworkbench.cli.main import main
from mayaworkbench.errors import ToolError
from mayaworkbench.tasks.environment_context import (
    MAX_RENDER_CHARS,
    build_environment_brief,
    render_environment_brief,
)
from mayaworkbench.tasks.orientation import build_orientation
from mayaworkbench.workspace.tools import READ_ONLY_TOOLS, TOOL_CAPABILITIES
from tests.test_tool_gateway_runner import build_gateway


def _git(workspace, *args):
    subprocess.run(
        ["git", "-C", str(workspace), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def test_brief_detects_ecosystems_and_never_claims_execution(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("pydantic==2.0\n", encoding="utf-8")
    (tmp_path / "package.json").write_text('{"name":"x"}\n', encoding="utf-8")
    brief = build_environment_brief(tmp_path)
    assert brief["available"] is True
    assert {"python", "node"} <= set(brief["ecosystems"])
    assert "nothing was executed" in brief["source"]
    assert brief["steps"]
    assert brief["install_steps_requiring_approval"]
    rendered = render_environment_brief(brief)
    assert "Detected ecosystems" in rendered
    assert "Do not assume a dependency is installed" in rendered
    assert len(rendered) <= MAX_RENDER_CHARS


def test_brief_is_bounded_and_failure_is_reported(tmp_path):
    for index in range(20):
        (tmp_path / f"requirements-{index}.txt").write_text("x\n", encoding="utf-8")
    brief = build_environment_brief(tmp_path, max_chars=200)
    assert brief["truncated"] is True
    missing = build_environment_brief(tmp_path / "does-not-exist")
    assert missing["available"] is False or missing["ecosystems"] == []
    rendered = render_environment_brief(missing)
    assert isinstance(rendered, str)


def test_orientation_carries_the_environment_text(services, indexed, tmp_path):
    (tmp_path / "requirements.txt").write_text("pydantic\n", encoding="utf-8")
    brief = build_environment_brief(tmp_path)
    orientation = build_orientation(
        retrieval=None,
        files=services.files,
        symbols=services.symbols,
        issues=services.issues,
        snapshot_id=indexed.snapshot.id,
        goal="change the tokenizer",
        allowed_paths=["utils.py"],
        environment=brief,
    )
    assert "environment_text" in orientation
    assert "Detected ecosystems" in orientation["environment_text"]


def test_environment_brief_cli_is_reachable(tmp_path, capsys):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    code = main(["--home", str(tmp_path / "home"), "--json", "env", "brief", str(tmp_path)])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["available"] is True


def test_git_history_is_read_only_and_searches_commits(services, indexed, tmp_path):
    assert "git_history" in READ_ONLY_TOOLS
    assert TOOL_CAPABILITIES["git_history"] == ("file.read",)
    gateway, workspace, *_ = build_gateway(services, indexed, tmp_path)
    _git(workspace, "init", "-q")
    _git(workspace, "config", "user.email", "test@example.com")
    _git(workspace, "config", "user.name", "Test")
    _git(workspace, "config", "commit.gpgsign", "false")
    _git(workspace, "add", "-A")
    _git(workspace, "commit", "-qm", "seed commit for history")

    result = gateway.invoke("git_history", {"query": "seed commit", "limit": 5})
    assert result.status.value == "SUCCEEDED"
    assert "seed commit for history" in result.output
    assert result.data["commits"] == 1

    empty = gateway.invoke("git_history", {"path": "src", "limit": 5})
    assert empty.status.value == "SUCCEEDED"
    assert empty.data["commits"] == 0

    with pytest.raises(ToolError):
        gateway.invoke("git_history", {"limit": 0})
