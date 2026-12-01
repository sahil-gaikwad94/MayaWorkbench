"""Project genesis: turn an idea into a specified, scaffolded, pinnable project.

The workbench's task pipeline starts from a pinned snapshot of an existing
repository. That is the right default — it keeps every change anchored to
reviewable ground truth — but it means the first commit has nowhere to come
from. This package supplies that first commit without weakening any of the
existing guarantees:

``analyze_idea``
    Deterministic, model-free derivation of a specification skeleton, a stack,
    clarifying questions, and verification commands.

``GenesisService``
    The durable pipeline. It records a :class:`ProjectGenesis`, requires every
    blocking question to be answered or explicitly assumed, stores a versioned
    specification and plan, writes a scaffold into a new directory, makes the
    first commit, attaches the repository, and pins a snapshot.

The important property is that the handoff is ordinary. Once a scaffold exists,
the project is just a repository with a snapshot like any other, so every
downstream guarantee (contracts, approvals, tool gateway, verification,
evidence bundles) applies unchanged. Nothing about "generated" code gets a
weaker verification path.

What this package does **not** claim:

* That the generated specification is *correct*, only that it is structured,
  reviewable, and honest about which parts were assumed.
* That a scaffolded application is complete or secure. It is the smallest real
  tree that can be built, pinned and then improved through verified tasks.
* That model enrichment is required. Without a provider key the deterministic
  path produces a complete, usable specification; the model can add detail but
  never becomes a single point of failure.
"""

from mayaworkbench.genesis.analysis import (
    Feature,
    IdeaAnalysis,
    ProjectKind,
    Question,
    StackChoice,
    analyze_idea,
    clean_text,
    derive_title,
    slugify_title,
)
from mayaworkbench.genesis.model_scaffold import (
    ModelScaffoldProposer,
    ScaffoldProposal,
    ScaffoldProposalError,
    ScaffoldProposer,
    build_messages,
    parse_proposal,
    proposal_json_schema,
)
from mayaworkbench.genesis.scaffold import (
    ScaffoldError,
    ScaffoldRequest,
    ScaffoldResult,
    render_scaffold,
    write_scaffold,
)
from mayaworkbench.genesis.service import GenesisService, GenesisStart

__all__ = [
    "Feature",
    "GenesisService",
    "GenesisStart",
    "IdeaAnalysis",
    "ModelScaffoldProposer",
    "ProjectKind",
    "Question",
    "ScaffoldError",
    "ScaffoldProposal",
    "ScaffoldProposalError",
    "ScaffoldProposer",
    "ScaffoldRequest",
    "ScaffoldResult",
    "StackChoice",
    "analyze_idea",
    "build_messages",
    "clean_text",
    "derive_title",
    "parse_proposal",
    "proposal_json_schema",
    "render_scaffold",
    "slugify_title",
    "write_scaffold",
]
