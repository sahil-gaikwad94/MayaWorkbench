"""Model-authored scaffold proposals for the ``MODEL`` strategy.

The ``MODEL`` strategy lets a provider propose the *bodies* of a project's
files. It never gains authority over anything else, and this module is the whole
boundary:

* **The path set is validated here, not by the provider.** Every proposed path
  goes through :func:`mayaworkbench.genesis.scaffold.validate_relative_path`, so
  traversal, absolute paths, tool directories and duplicate paths are refused
  before a single byte is written.
* **The documents stay local.** ``README.md``, ``SPEC.md``, ``PLAN.md`` and
  ``.gitignore`` are rendered deterministically. A model cannot replace the
  provenance-bearing documents or the ignore rules with its own text, so the
  specification a scaffold records is always the one the user reviewed.
* **The budget is the scaffold's budget.** File count, per-file bytes and total
  bytes reuse the constants in ``genesis/scaffold.py``. A proposal that exceeds
  them is refused rather than truncated.
* **No provider means no proposal.** The proposer checks the gateway's status
  first, so a machine with no model configured gets a typed refusal instead of a
  paid call or a silently empty tree.

A proposal is still a proposal. Nothing here executes or verifies model-written
code; the generated tree goes through the ordinary task contract and
verification pipeline exactly like hand-written code.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from mayaworkbench.domain.enums import ScaffoldStrategy
from mayaworkbench.errors import ModelError
from mayaworkbench.genesis.analysis import IdeaAnalysis, derive_package_name
from mayaworkbench.genesis.scaffold import (
    MAX_SCAFFOLD_FILE_BYTES,
    MAX_SCAFFOLD_FILES,
    MAX_SCAFFOLD_TOTAL_BYTES,
    ScaffoldError,
    validate_relative_path,
)
from mayaworkbench.models.base import ChatMessage, ModelRequest

#: The four documents rendered locally are reserved; a proposal gets the rest.
RESERVED_SCAFFOLD_PATHS = frozenset({"README.md", "SPEC.md", "PLAN.md", ".gitignore"})
MAX_PROPOSAL_FILES = MAX_SCAFFOLD_FILES - len(RESERVED_SCAFFOLD_PATHS)
PROPOSAL_PURPOSE = "genesis.scaffold"
PROPOSAL_SCHEMA_NAME = "scaffold_proposal"


class ScaffoldProposalError(ScaffoldError):
    """A model proposal could not be obtained or is not a valid scaffold."""

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint


@dataclass(frozen=True)
class ScaffoldProposal:
    """Files a model proposed, plus where they came from."""

    files: tuple[tuple[str, str], ...]
    provider: str
    model: str
    notes: str = ""

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(path for path, _content in self.files)


class ScaffoldProposer(Protocol):
    def propose(
        self,
        *,
        project_id: str,
        analysis: IdeaAnalysis,
        spec_markdown: str,
        plan_markdown: str,
    ) -> ScaffoldProposal: ...


def proposal_json_schema() -> dict[str, Any]:
    """The closed schema a provider must answer with."""

    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["files"],
        "properties": {
            "files": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_PROPOSAL_FILES,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["path", "content"],
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": (
                                "Normalised repository-relative POSIX path, e.g. "
                                "src/example/cli.py"
                            ),
                        },
                        "content": {
                            "type": "string",
                            "description": "The complete file body.",
                        },
                    },
                },
            }
        },
    }


def build_messages(
    analysis: IdeaAnalysis,
    spec_markdown: str,
    plan_markdown: str,
) -> list[ChatMessage]:
    """Compose the two-message prompt for a scaffold proposal.

    The prompt states the hard constraints explicitly so a refusal is caused by
    this module's validation rather than by a surprise; but the validation is
    authoritative either way.
    """

    package = derive_package_name(analysis.slug)
    commands = "\n".join(" ".join(argv) for argv in analysis.verification_commands)
    modules = "\n".join(f"- {item}" for item in analysis.modules)
    reserved = ", ".join(sorted(RESERVED_SCAFFOLD_PATHS))
    system = f"""You are proposing the initial file tree for a newly created software project.

Hard rules:
- Answer with JSON only, matching the provided schema: one object with a "files"
  array. Each entry is {{"path": "<relative POSIX path>", "content": "<full file body>"}}.
- Paths must be repository-relative and normalised. No absolute paths, no "..",
  no backslashes, no .git/node_modules/.venv directories.
- Do not propose {reserved}: those documents are generated locally.
- Propose at most {MAX_PROPOSAL_FILES} files, each at most
  {MAX_SCAFFOLD_FILE_BYTES} bytes, {MAX_SCAFFOLD_TOTAL_BYTES} bytes in total.
- The project's declared verification commands must pass with nothing installed
  beyond the Python standard library. Do not invent dependencies.
- Write real, runnable code. Do not write placeholder comments claiming work is
  done, and do not describe tests you did not write.

The project is a {analysis.template.replace("-", " ")} called "{analysis.title}".
The Python package name is `{package}`.
"""

    user = f"""Idea (verbatim):
{analysis.idea}

Requirement summary:
{analysis.summary}

Acceptance criteria:
{chr(10).join(f"- {item}" for item in analysis.criteria)}

Planned files:
{modules}

Declared verification commands (argv arrays, run from the project root):
{commands}

Specification:
{spec_markdown}

Plan:
{plan_markdown}

Propose the implementation files now.
"""
    return [
        ChatMessage(role="system", content=system),
        ChatMessage(role="user", content=user),
    ]


def _load_payload(payload: Any, text: str) -> Any:
    if payload is not None:
        return payload
    stripped = (text or "").strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    if not stripped:
        raise ScaffoldProposalError(
            "the model returned no scaffold proposal",
            hint="Try again, or use --strategy TEMPLATE.",
        )
    start, end = stripped.find("{"), stripped.rfind("}")
    if start == -1 or end <= start:
        raise ScaffoldProposalError(
            "the model response did not contain a JSON object",
            hint="Try again, or use --strategy TEMPLATE.",
        )
    try:
        return json.loads(stripped[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ScaffoldProposalError(
            f"the model's JSON could not be parsed: {exc.msg}",
            hint="Try again, or use --strategy TEMPLATE.",
        ) from exc


def parse_proposal(payload: Any, *, text: str = "") -> tuple[tuple[str, str], ...]:
    """Validate a proposal and return the accepted ``(path, content)`` pairs.

    Everything here is a refusal on doubt: an unexpected shape, an unsafe path,
    a reserved document, a duplicate, or a file over budget.
    """

    document = _load_payload(payload, text)
    if not isinstance(document, dict):
        raise ScaffoldProposalError("a scaffold proposal must be a JSON object")
    unknown = set(document) - {"files"}
    if unknown:
        raise ScaffoldProposalError(
            f"the scaffold proposal has unexpected keys: {', '.join(sorted(unknown))}"
        )
    entries = document.get("files")
    if not isinstance(entries, list) or not entries:
        raise ScaffoldProposalError("the scaffold proposal contains no files")
    if len(entries) > MAX_PROPOSAL_FILES:
        raise ScaffoldProposalError(
            f"the proposal has {len(entries)} files, above the {MAX_PROPOSAL_FILES} limit"
        )

    accepted: list[tuple[str, str]] = []
    seen: set[str] = set()
    total = 0
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise ScaffoldProposalError(f"proposal file #{index} is not an object")
        path = entry.get("path")
        content = entry.get("content")
        if not isinstance(path, str) or not isinstance(content, str):
            raise ScaffoldProposalError(
                f"proposal file #{index} needs a string path and string content"
            )
        try:
            normalised = validate_relative_path(path)
        except ScaffoldError as exc:
            raise ScaffoldProposalError(f"the proposal contains an unsafe path: {exc}") from exc
        if normalised in RESERVED_SCAFFOLD_PATHS:
            raise ScaffoldProposalError(
                f"the proposal tried to replace the local document {normalised!r}"
            )
        if normalised in seen:
            raise ScaffoldProposalError(
                f"the proposal writes the same path twice: {normalised!r}"
            )
        size = len(content.encode("utf-8"))
        if size > MAX_SCAFFOLD_FILE_BYTES:
            raise ScaffoldProposalError(
                f"proposed file {normalised} is {size} bytes, above the "
                f"{MAX_SCAFFOLD_FILE_BYTES} limit"
            )
        total += size
        if total > MAX_SCAFFOLD_TOTAL_BYTES:
            raise ScaffoldProposalError(
                f"the proposal totals more than {MAX_SCAFFOLD_TOTAL_BYTES} bytes"
            )
        seen.add(normalised)
        accepted.append((normalised, content))
    return tuple(accepted)


class ModelScaffoldProposer:
    """Ask a configured provider for a bounded scaffold proposal."""

    def __init__(self, gateway: Any) -> None:
        self.gateway = gateway

    def propose(
        self,
        *,
        project_id: str,
        analysis: IdeaAnalysis,
        spec_markdown: str,
        plan_markdown: str,
    ) -> ScaffoldProposal:
        status = self.gateway.status()
        if not status.callable:
            raise ScaffoldProposalError(
                "the MODEL scaffold strategy needs a callable model provider: "
                + (status.reason or "provider unavailable"),
                hint=(
                    "Configure a provider (`maya model status`), or scaffold with "
                    "--strategy TEMPLATE."
                ),
            )
        request = ModelRequest(
            purpose=PROPOSAL_PURPOSE,
            messages=build_messages(analysis, spec_markdown, plan_markdown),
            json_schema=proposal_json_schema(),
            schema_name=PROPOSAL_SCHEMA_NAME,
            temperature=0.2,
        )
        try:
            response, _invocation = self.gateway.structured(
                request,
                project_id=project_id,
                snapshot_id=None,
                purpose=PROPOSAL_PURPOSE,
            )
        except ModelError as exc:
            raise ScaffoldProposalError(
                f"the model could not propose a scaffold: {exc}",
                hint="The failed call is recorded in the model invocation log.",
            ) from exc
        files = parse_proposal(response.structured, text=response.text)
        return ScaffoldProposal(
            files=files,
            provider=response.provider,
            model=response.model,
        )


__all__ = [
    "MAX_PROPOSAL_FILES",
    "PROPOSAL_PURPOSE",
    "PROPOSAL_SCHEMA_NAME",
    "RESERVED_SCAFFOLD_PATHS",
    "ModelScaffoldProposer",
    "ScaffoldProposal",
    "ScaffoldProposalError",
    "ScaffoldProposer",
    "build_messages",
    "parse_proposal",
    "proposal_json_schema",
]
