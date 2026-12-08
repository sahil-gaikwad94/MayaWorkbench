"""Machine-readable tool contracts (MayaWorkbench plan section 8.3).

Every registered tool has exactly one contract. A contract declares the tool
identity, version, input schema, output schema, capabilities, risk, side
effects, network policy, resource limits, idempotency behaviour, approval
requirement and evidence outputs.

Idempotency: a tool whose contract declares ``CALLER_KEY_REQUIRED`` must be
invoked with a non-empty ``caller_key``. Repeating the invocation with the
same tool and caller key (and the same arguments) returns the recorded result
without re-executing the tool; the same caller key with different arguments is
a caller error. Tools whose contract declares ``NOT_REQUIRED`` ignore the
caller key.
"""

from __future__ import annotations

from typing import Any

#: Input schema model name for each tool.
_INPUT_SCHEMAS: dict[str, str] = {
    "read_file": "ReadFileArgs",
    "list_files": "ListFilesArgs",
    "search_text": "SearchTextArgs",
    "find_symbol": "FindSymbolArgs",
    "apply_patch": "ApplyPatchArgs",
    "write_file": "WriteFileArgs",
    "delete_file": "DeleteFileArgs",
    "git_status": "GitArgs",
    "git_diff": "GitArgs",
    "git_history": "GitHistoryArgs",
    "run_command": "RunCommandArgs",
    "run_check": "RunCheckArgs",
    "open_session": "OpenSessionArgs",
    "stream_session": "StreamSessionArgs",
    "send_input": "SendInputArgs",
    "stop_session": "StopSessionArgs",
    "session_status": "SessionArgs",
    "session_replay": "SessionArgs",
    "api_request": "ApiRequestArgs",
    "db_query": "DbQueryArgs",
    "env_detect": "EnvDetectArgs",
    "logs_read": "LogsReadArgs",
    "notebook_inspect": "NotebookInspectArgs",
    "skill_list": "SkillListArgs",
    "skill_run": "SkillRunArgs",
}

#: Required capability per tool (mirrors ``tools.TOOL_CAPABILITIES``).
_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "read_file": ("file.read",),
    "list_files": ("file.read",),
    "search_text": ("file.read",),
    "find_symbol": ("file.read",),
    "git_status": ("file.read",),
    "git_diff": ("file.read",),
    "git_history": ("file.read",),
    "apply_patch": ("file.write",),
    "write_file": ("file.write",),
    "delete_file": ("file.write",),
    "run_command": ("process.execute",),
    "run_check": ("process.execute",),
    "open_session": ("process.session",),
    "stream_session": ("process.session",),
    "send_input": ("process.session",),
    "stop_session": ("process.session",),
    "session_status": ("process.session",),
    "session_replay": ("process.session",),
    "api_request": ("tool.advanced",),
    "db_query": ("tool.advanced",),
    "env_detect": ("tool.advanced",),
    "logs_read": ("tool.advanced",),
    "notebook_inspect": ("tool.advanced",),
    "skill_list": ("skill.use",),
    "skill_run": ("skill.use",),
}

# Defaults for read-only and analysis tools.
_DEFAULTS: dict[str, Any] = {
    "risk": "NONE",
    "side_effects": [],
    "network": "DENIED",
    "approval": "NONE",
    "resource_limits": ["output_bytes"],
    "idempotency": "NOT_REQUIRED",
    "evidence_outputs": ["call_id", "output"],
}

# Evidence recorded for filesystem-write tools.
_FILE_WRITE_EVIDENCE = ["call_id", "path", "sha256"]
_FILE_WRITE_LIMITS = ["wall_time", "output_bytes"]

# Evidence recorded for process-spawning tools.
_PROCESS_EVIDENCE = [
    "call_id",
    "argv",
    "exit_code",
    "stdout_hash",
    "stderr_hash",
    "duration_ms",
]
_PROCESS_LIMITS = ["wall_time", "cpu", "memory", "pids", "output_bytes"]

_SPEC: dict[str, dict[str, Any]] = {
    "apply_patch": {
        "risk": "MEDIUM",
        "side_effects": ["filesystem_write"],
        "approval": "PROFILE_POLICY",
        "resource_limits": _FILE_WRITE_LIMITS,
        "idempotency": "CALLER_KEY_REQUIRED",
        "evidence_outputs": _FILE_WRITE_EVIDENCE,
    },
    "write_file": {
        "risk": "MEDIUM",
        "side_effects": ["filesystem_write"],
        "approval": "PROFILE_POLICY",
        "resource_limits": _FILE_WRITE_LIMITS,
        "idempotency": "CALLER_KEY_REQUIRED",
        "evidence_outputs": _FILE_WRITE_EVIDENCE,
    },
    "delete_file": {
        "risk": "MEDIUM",
        "side_effects": ["filesystem_write"],
        "approval": "PROFILE_POLICY",
        "resource_limits": _FILE_WRITE_LIMITS,
        "idempotency": "CALLER_KEY_REQUIRED",
        "evidence_outputs": _FILE_WRITE_EVIDENCE,
    },
    "run_command": {
        "risk": "MEDIUM",
        "side_effects": ["process_spawn"],
        "approval": "COMMAND_POLICY",
        "resource_limits": _PROCESS_LIMITS,
        "idempotency": "CALLER_KEY_REQUIRED",
        "evidence_outputs": _PROCESS_EVIDENCE,
    },
    "run_check": {
        "risk": "MEDIUM",
        "side_effects": ["process_spawn"],
        "approval": "COMMAND_POLICY",
        "resource_limits": _PROCESS_LIMITS,
        "idempotency": "CALLER_KEY_REQUIRED",
        "evidence_outputs": [
            "call_id",
            "argv",
            "exit_code",
            "output",
        ],
    },
    "open_session": {
        "risk": "MEDIUM",
        "side_effects": ["process_spawn"],
        "approval": "COMMAND_POLICY",
        "resource_limits": _PROCESS_LIMITS,
        "idempotency": "CALLER_KEY_REQUIRED",
        "evidence_outputs": ["call_id", "session_id", "argv"],
    },
    "send_input": {
        "risk": "MEDIUM",
        "side_effects": ["process_spawn"],
        "approval": "COMMAND_POLICY",
        "resource_limits": _PROCESS_LIMITS,
        "idempotency": "CALLER_KEY_REQUIRED",
        "evidence_outputs": ["call_id", "session_id"],
    },
    "stop_session": {
        "risk": "MEDIUM",
        "side_effects": ["process_spawn"],
        "approval": "COMMAND_POLICY",
        "resource_limits": _PROCESS_LIMITS,
        "idempotency": "CALLER_KEY_REQUIRED",
        "evidence_outputs": ["call_id", "session_id"],
    },
    "skill_run": {
        "risk": "MEDIUM",
        "side_effects": ["skill_execution"],
        "idempotency": "CALLER_KEY_REQUIRED",
        "evidence_outputs": ["call_id", "skill_id"],
    },
    "api_request": {
        "risk": "MEDIUM",
        "network": "ALLOWED_WITH_HOST_ALLOWLIST",
        "idempotency": "CALLER_KEY_REQUIRED",
        "evidence_outputs": ["call_id", "request_sha256", "response_sha256"],
    },
}

def _build_contract(tool: str) -> dict[str, Any]:
    spec: dict[str, Any] = dict(_DEFAULTS)
    spec.update(_SPEC.get(tool, {}))
    return {
        "tool_id": tool,
        "version": "1.0",
        "input_schema": _INPUT_SCHEMAS[tool],
        "output_schema": "ToolResult",
        "capabilities": list(_CAPABILITIES[tool]),
        **spec,
    }


#: Every registered tool name maps to its machine-readable contract.
TOOL_CONTRACTS: dict[str, dict[str, Any]] = {tool: _build_contract(tool) for tool in _INPUT_SCHEMAS}

#: Idempotency mode per tool, derived from the contracts.
TOOL_IDEMPOTENCY: dict[str, str] = {
    tool: contract["idempotency"] for tool, contract in TOOL_CONTRACTS.items()
}


def tool_contract(tool_name: str) -> dict[str, Any] | None:
    """Return the contract for ``tool_name``, or ``None`` if unknown."""
    return TOOL_CONTRACTS.get(tool_name)


def tool_names() -> tuple[str, ...]:
    """Return every registered tool name, in registration order."""
    return tuple(TOOL_CONTRACTS)
