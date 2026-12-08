"""Tool contract registry and duplicate-call (idempotency) handling."""

from __future__ import annotations

import typing

import pytest

from mayaworkbench.domain.enums import ToolCallStatus
from mayaworkbench.errors import ToolError
from mayaworkbench.workspace import tools as tools_module
from mayaworkbench.workspace.tool_contracts import (
    TOOL_CONTRACTS,
    TOOL_IDEMPOTENCY,
    tool_contract,
    tool_names,
)

from .test_tool_gateway_runner import build_gateway

_CONTRACT_KEYS = {
    "tool_id",
    "version",
    "input_schema",
    "output_schema",
    "capabilities",
    "risk",
    "side_effects",
    "network",
    "resource_limits",
    "idempotency",
    "approval",
    "evidence_outputs",
}


def test_contract_registry_covers_every_registered_tool():
    tool_literal = typing.get_args(tools_module.ToolName)
    assert set(tool_literal) == set(tool_names())
    assert set(tool_literal) == set(TOOL_CONTRACTS)
    assert set(TOOL_IDEMPOTENCY) == set(tool_literal)


def test_every_contract_declares_the_plan_fields():
    for tool, contract in TOOL_CONTRACTS.items():
        assert set(contract) == _CONTRACT_KEYS
        assert contract["tool_id"] == tool
        assert contract["version"] == "1.0"
        assert contract["output_schema"] == "ToolResult"
        # The input schema model must exist in the gateway module.
        model = getattr(tools_module, contract["input_schema"], None)
        assert model is not None, contract["input_schema"]


#: Tools that mutate state, spawn processes, or execute skills require a
#: caller key for duplicate-call detection.
EFFECTIVE_TOOLS = frozenset(
    {
        "apply_patch",
        "write_file",
        "delete_file",
        "run_command",
        "run_check",
        "open_session",
        "send_input",
        "stop_session",
        "skill_run",
        "api_request",
    }
)


def test_contract_capabilities_match_the_gateway_registry():
    from mayaworkbench.workspace.tools import TOOL_CAPABILITIES

    for tool, contract in TOOL_CONTRACTS.items():
        assert contract["capabilities"] == list(TOOL_CAPABILITIES[tool])
        # Idempotency is NOT_REQUIRED for read-only tools and
        # CALLER_KEY_REQUIRED for every effectful tool.
        expected = "CALLER_KEY_REQUIRED" if tool in EFFECTIVE_TOOLS else "NOT_REQUIRED"
        assert contract["idempotency"] == expected
        assert TOOL_IDEMPOTENCY[tool] == expected


def test_tool_contract_lookup():
    assert tool_contract("read_file") is TOOL_CONTRACTS["read_file"]
    assert tool_contract("no_such_tool") is None


def test_effectful_tool_requires_a_caller_key(services, indexed, tmp_path):
    gateway, *_ = build_gateway(services, indexed, tmp_path)
    with pytest.raises(ToolError):
        gateway.invoke("write_file", {"path": "src/new.py", "content": "x = 1\n"})


def test_read_only_tool_ignores_the_caller_key(services, indexed, tmp_path):
    gateway, *_ = build_gateway(services, indexed, tmp_path)
    args = {"path": "utils.py"}
    first = gateway.invoke("read_file", args, caller_key="k")
    second = gateway.invoke("read_file", args, caller_key="k")
    assert first.status == ToolCallStatus.SUCCEEDED
    assert second.status == ToolCallStatus.SUCCEEDED
    assert first.replayed is False
    assert second.replayed is False
    # caller_key is ignored for read-only tools, so both calls executed.
    calls = gateway.calls.list_by_run(gateway.run.id)
    assert len(calls) == 2


def test_duplicate_caller_key_replays_the_recorded_result(services, indexed, tmp_path):
    gateway, *_ = build_gateway(services, indexed, tmp_path)
    args = {"path": "src/new.py", "content": "x = 1\n"}
    first = gateway.invoke("write_file", args, caller_key="caller-1")
    assert first.status == ToolCallStatus.SUCCEEDED
    assert first.replayed is False
    second = gateway.invoke("write_file", args, caller_key="caller-1")
    assert second.replayed is True
    assert second.call_id == first.call_id
    assert second.status == first.status
    assert second.output == first.output
    # The duplicate did not create a second ToolCall.
    calls = gateway.calls.list_by_run(gateway.run.id)
    assert len(calls) == 1


def test_same_caller_key_with_different_arguments_is_a_caller_error(
    services, indexed, tmp_path
):
    gateway, *_ = build_gateway(services, indexed, tmp_path)
    gateway.invoke(
        "write_file",
        {"path": "src/a.py", "content": "a = 1\n"},
        caller_key="caller-1",
    )
    with pytest.raises(ToolError):
        gateway.invoke(
            "write_file",
            {"path": "src/b.py", "content": "b = 1\n"},
            caller_key="caller-1",
        )


def test_distinct_caller_keys_execute_separately(services, indexed, tmp_path):
    gateway, *_ = build_gateway(services, indexed, tmp_path)
    args = {"path": "src/new.py", "content": "x = 1\n"}
    first = gateway.invoke("write_file", args, caller_key="caller-1")
    assert first.status == ToolCallStatus.SUCCEEDED
    # Same arguments but a different caller key: executes again. The file
    # already exists, so without overwrite this fails again.
    second = gateway.invoke("write_file", args, caller_key="caller-2")
    assert second.status == ToolCallStatus.FAILED
    assert second.replayed is False


def test_failed_call_is_recorded_and_replayed(services, indexed, tmp_path):
    gateway, *_ = build_gateway(services, indexed, tmp_path)
    args = {"path": "utils.py", "content": "x = 9\n"}
    first = gateway.invoke("write_file", args, caller_key="caller-1")
    assert first.status == ToolCallStatus.FAILED
    second = gateway.invoke("write_file", args, caller_key="caller-1")
    assert second.replayed is True
    assert second.status == first.status
    assert second.call_id == first.call_id


def test_unknown_tool_still_raises(services, indexed, tmp_path):
    gateway, *_ = build_gateway(services, indexed, tmp_path)
    with pytest.raises(ToolError):
        gateway.invoke("no_such_tool", {})
