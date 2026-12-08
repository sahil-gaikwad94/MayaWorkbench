"""Deterministic idea analysis: a sentence in, a reviewable specification out.

This module is deliberately model-free. A genesis has to work on a machine with
no provider key, and it has to produce the *same* output twice for the same
input so a specification can be reviewed, diffed and hashed. The configured
model is an optional enrichment layer applied afterwards; it never replaces
this analysis, because a spec that only exists inside a model response cannot
be reproduced or audited.

What this buys:

* **Traceability.** Every requirement traces to a phrase the user actually
  wrote, or is labelled an assumption. Nothing is invented silently.
* **Honesty about gaps.** Clarifying questions are generated from what the idea
  does *not* say, and a question left unanswered becomes a recorded
  ``ASSUMED`` decision rather than a fabricated requirement.
* **Testability.** Acceptance criteria are phrased as observable behaviour and
  a few baseline criteria that the scaffold can actually satisfy.

This is text heuristics, not natural-language understanding. It recognises
shapes ("a CLI that ...", "an API for ..."), splits enumerated features, and
maps a detected project kind onto a declared stack. It will not infer domain
subtleties, and it says so in ``limitations``.
"""

from __future__ import annotations

import re
import shutil
import sys
from dataclasses import dataclass, field
from enum import Enum

#: Hard caps so a pasted essay cannot produce an unbounded specification.
MAX_IDEA_CHARS = 20_000
MAX_FEATURES = 12
MAX_CRITERIA = 40
MAX_QUESTIONS = 5
MAX_TITLE_CHARS = 60
#: A truncated title must keep at least this many characters of subject, so
#: "a CLI" alone is never accepted as a title.
MIN_TITLE_BOUNDARY = 20

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_LEAD_IN = re.compile(
    r"^(?:(?:i|we)\s+(?:want|need|would\s+like)\s+(?:to\s+)?|"
    r"(?:please\s+)?(?:build|create|make|write|design|implement|generate|develop)\s+(?:me\s+)?(?:a|an|the)?\s*)",
    re.IGNORECASE,
)
_ARTICLE = re.compile(r"^(?:a|an|the)\s+", re.IGNORECASE)
_STOP_HEAD = re.compile(r"\b(?:that|which|who|for|with|to|so|in\s+order)\b", re.IGNORECASE)
_SPLIT = re.compile(r"\s*(?:;|,|\band\b|\bplus\b|\balso\b|\bwith\b)\s*", re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?]")
#: Splitting on "," leaves a leading conjunction on the next fragment
#: ("...stores them locally, and prints a summary"). That conjunction is
#: punctuation, not a requirement, so it is stripped before the fragment is
#: classified as behaviour. Without this the last requirement silently vanished.
_FRAGMENT_LEAD = re.compile(r"^(?:and|then|plus|also|but|or)\b\s*", re.IGNORECASE)
#: Words that must not end a truncated title: "... And Prints A" is a broken
#: sentence, not a title.
_TRAILING_FILLER = frozenset(
    {
        "a", "an", "the", "and", "or", "but", "with", "that", "which", "to",
        "for", "of", "in", "on", "so", "by", "from", "as", "at",
    }
)

#: Verbs that describe behaviour rather than a noun phrase, used to decide
#: whether a fragment reads as a feature or as a restatement of the subject.
_BEHAVIOUR_VERBS = (
    "watch", "sync", "send", "store", "save", "load", "read", "write", "create",
    "delete", "update", "list", "show", "render", "serve", "expose", "call",
    "fetch", "upload", "download", "parse", "validate", "authenticate", "log",
    "retry", "cache", "queue", "schedule", "notify", "export", "import", "search",
    "filter", "sort", "aggregate", "report", "track", "monitor", "convert",
    "generate", "summarise", "summarize", "score", "train", "evaluate", "detect",
    "print", "display", "publish", "compute", "calculate", "run", "execute",
    "start", "stop", "restart", "configure", "rename", "move", "copy", "split",
    "merge", "join", "compare", "rank", "recommend", "visualise", "visualize",
    "plot", "chart", "email", "post", "refresh", "index", "crawl", "scrape",
    "translate", "encode", "decode", "compress", "encrypt", "decrypt", "hash",
    "sign", "verify", "measure", "test", "lint", "format", "preview", "alert",
    "prompt", "ask", "answer", "respond", "handle", "process", "dispatch",
    "route", "proxy", "wrap", "deploy", "provision", "install", "migrate",
    "seed", "backup", "restore", "subscribe", "classify", "predict",
)


class ProjectKind(str, Enum):
    """The coarse shape of the thing being built.

    Chosen by keyword evidence, never guessed silently: the matched evidence is
    recorded on the analysis so a reader can see *why* this kind was selected.
    """

    WEB_APP = "WEB_APP"
    API_SERVICE = "API_SERVICE"
    CLI_TOOL = "CLI_TOOL"
    LIBRARY = "LIBRARY"
    AUTOMATION = "AUTOMATION"
    ML_EXPERIMENT = "ML_EXPERIMENT"
    APPLICATION = "APPLICATION"


_KIND_SIGNALS: tuple[tuple[ProjectKind, tuple[str, ...]], ...] = (
    (
        ProjectKind.ML_EXPERIMENT,
        (
            "machine learning", "model", "train", "dataset", "neural", "embedding",
            "classifier", "regression", "benchmark", "fine-tune", "finetune",
            "inference", "llm", "transformer", "evaluation metric",
        ),
    ),
    (
        ProjectKind.API_SERVICE,
        (
            "api", "endpoint", "rest", "graphql", "web service", "microservice",
            "backend", "server", "json api", "rpc",
        ),
    ),
    (
        ProjectKind.CLI_TOOL,
        (
            "cli", "command line", "command-line", "terminal", "shell tool",
            "console app", "script that", "flag", "subcommand",
        ),
    ),
    (
        ProjectKind.WEB_APP,
        (
            "website", "web app", "webapp", "frontend", "landing page", "dashboard",
            "single page", "spa", "html", "browser", "ui", "react", "vue",
        ),
    ),
    (
        ProjectKind.AUTOMATION,
        (
            "bot", "automation", "automate", "cron", "pipeline", "workflow",
            "scheduled", "webhook", "etl", "ingest",
        ),
    ),
    (
        ProjectKind.LIBRARY,
        (
            "library", "package", "sdk", "module", "framework", "toolkit",
            "helper", "binding", "plugin",
        ),
    ),
)


@dataclass(frozen=True)
class Feature:
    """One requirement, and whether the user actually said it."""

    text: str
    source: str  # "STATED" | "ASSUMED"

    @property
    def stated(self) -> bool:
        return self.source == "STATED"


@dataclass(frozen=True)
class StackChoice:
    key: str
    value: str
    rationale: str
    source: str  # "STATED" | "ASSUMED"


@dataclass(frozen=True)
class Question:
    text: str
    rationale: str


@dataclass(frozen=True)
class IdeaAnalysis:
    """Everything the spec and plan stages need, derived without a model."""

    idea: str
    title: str
    slug: str
    kind: ProjectKind
    kind_evidence: list[str]
    summary: str
    users: list[str]
    features: list[Feature]
    non_goals: list[str]
    constraints: list[str]
    questions: list[Question]
    stack: list[StackChoice]
    criteria: list[str]
    modules: list[str]
    milestones: list[str]
    verification_commands: list[list[str]]
    template: str
    limitations: list[str] = field(default_factory=list)

    @property
    def assumptions(self) -> list[str]:
        return [item.text for item in self.features if not item.stated] + [
            f"{choice.key}: {choice.value}" for choice in self.stack if choice.source == "ASSUMED"
        ]


def clean_text(value: str, *, limit: int = MAX_IDEA_CHARS) -> str:
    """Normalise user text without destroying it.

    Collapses whitespace, drops control characters (which would corrupt stored
    text and terminal output), and truncates rather than raising, because an
    over-long idea is a normal thing to paste.
    """

    collapsed = " ".join(_CONTROL.sub(" ", value).split())
    return collapsed[:limit].strip()


def slugify_title(value: str, *, fallback: str = "project") -> str:
    """A readable, bounded slug from a title.

    Capped at a few meaningful words rather than the full 62-character limit: a
    slug is something a person types, and ``cli-that-tracks-expenses`` says as
    much as the whole sentence. Uniqueness is handled by the caller, which must
    not assume two different ideas share a slug.
    """

    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    words = [word for word in slug.split("-") if word]
    stop = {"a", "an", "the", "that", "which", "to", "of", "in", "on", "for", "and", "with"}
    meaningful = [word for word in words if word not in stop] or words
    short = "-".join(meaningful[:5])[:48].strip("-")
    return short or fallback


def _first_clause(text: str) -> str:
    head = _SENTENCE_END.split(text, maxsplit=1)[0]
    match = _STOP_HEAD.search(head)
    if match and match.start() > 12:
        head = head[: match.start()]
    return head.strip() or text.strip()


def _sentence_case(text: str) -> str:
    """Capitalise a title like a sentence, preserving acronyms and names.

    Title-casing every word produced "CLI That Tracks Expenses, Stores Them
    Locally", which capitalises ordinary nouns and reads like a headline. A
    title is a sentence fragment: capitalise its first word, leave acronyms
    (``CLI``, ``HTTP``) and names (``GitHub``) alone, and lower the rest.
    """

    words: list[str] = []
    for index, word in enumerate(text.split()):
        if word.isupper() and len(word) > 1:
            words.append(word)
        elif index == 0:
            words.append(word[:1].upper() + word[1:])
        elif any(char.isupper() for char in word[1:]):
            words.append(word)
        else:
            words.append(word.lower())
    return " ".join(words)


def _fit_title(head: str) -> str:
    """Shorten a title at a clause boundary, never mid-phrase.

    Cutting at the character cap produced titles such as "... And Prints A".
    Prefer the first clause boundary that still says something (at least
    ``MIN_TITLE_BOUNDARY`` characters); otherwise trim whole words and drop
    trailing filler so the title never dangles on "and" or "a".
    """

    if len(head) <= MAX_TITLE_CHARS:
        return head
    boundaries = [
        index
        for separator in (", ", "; ", " and ", " plus ", " then ")
        if (index := head.find(separator, MIN_TITLE_BOUNDARY, MAX_TITLE_CHARS)) != -1
    ]
    if boundaries:
        return head[: min(boundaries)]
    words = head.split()
    while len(" ".join(words)) > MAX_TITLE_CHARS and len(words) > 1:
        words.pop()
    while len(words) > 1 and words[-1].lower().strip(".,;:") in _TRAILING_FILLER:
        words.pop()
    return " ".join(words)


def derive_title(idea: str) -> str:
    """A short human title: strip the lead-in verb, keep the subject."""

    body = _LEAD_IN.sub("", idea.strip())
    body = _ARTICLE.sub("", body).strip()
    head = _first_clause(body).strip(" .,:;-")
    if not head:
        head = idea.strip()
    title = _sentence_case(_fit_title(head)).rstrip(" ,;:-")
    return title or "Untitled Project"


#: Tokens of an idea, used for whole-word signal matching. Hyphenated words are
#: kept whole so a signal such as "fine-tune" can still match "fine-tuning".
_WORD = re.compile(r"[a-z0-9][a-z0-9+#._-]*")
#: Endings that turn a signal into an ordinary inflection ("model" -> "models",
#: "train" -> "training"). They are only accepted after a signal of four or
#: more characters, so a short signal can never match a different word.
_SIGNAL_AFFIXES = frozenset({"s", "es", "ed", "ing", "er", "ers", "d"})


def _signal_present(lowered: str, signal: str) -> bool:
    """Whether ``signal`` appears as a word, or as an inflection of one.

    Substring matching is wrong for this lexicon: ``ui`` occurs inside
    "builds", ``spa`` inside "space" and ``api`` inside "capital", so a plain
    ``in`` test classified "a tool that builds Rust binaries" as a web app and
    "a space simulation library" as a web app instead of a library. Every
    signal is matched on word boundaries; a longer signal also accepts its
    common inflections so "trains"/"training" still count as "train".
    """

    if " " in signal:
        # A multi-word phrase is matched with boundaries on both ends.
        pattern = (
            r"(?<![a-z0-9])"
            + r"\s+".join(re.escape(part) for part in signal.split(" "))
            + r"s?(?![a-z0-9])"
        )
        return re.search(pattern, lowered) is not None
    for token in _WORD.findall(lowered):
        if token == signal or token == signal + "s":
            return True
        # "library" -> "libraries"
        if token.endswith("ies") and token[:-3] + "y" == signal:
            return True
        if len(signal) >= 4 and token.startswith(signal):
            if token[len(signal):] in _SIGNAL_AFFIXES:
                return True
    return False


def _detect_kind(lowered: str) -> tuple[ProjectKind, list[str]]:
    best: tuple[ProjectKind, list[str]] | None = None
    for kind, signals in _KIND_SIGNALS:
        hits = [signal for signal in signals if _signal_present(lowered, signal)]
        if hits and (best is None or len(hits) > len(best[1])):
            best = (kind, hits)
    if best is None:
        return ProjectKind.APPLICATION, []
    return best[0], sorted(best[1])


def _split_features(idea: str) -> list[str]:
    body = _LEAD_IN.sub("", idea.strip())
    body = _ARTICLE.sub("", body).strip()
    # Drop the subject clause so "a CLI that watches a dir, retries, and logs"
    # yields the behaviours, not the subject again.
    match = _STOP_HEAD.search(body)
    if match:
        tail = body[match.end():].strip()
        if len(tail) >= 8:
            body = tail
    fragments = [
        _FRAGMENT_LEAD.sub("", item.strip(" .;:")).strip() for item in _SPLIT.split(body)
    ]
    cleaned: list[str] = []
    for fragment in fragments:
        fragment = fragment.strip()
        if len(fragment) < 3:
            continue
        if fragment.lower() in {"it", "this", "that", "them"}:
            continue
        if fragment not in cleaned:
            cleaned.append(fragment)
    return cleaned[:MAX_FEATURES]


def _reads_as_behaviour(fragment: str) -> bool:
    first = fragment.split()[0].lower() if fragment.split() else ""
    return any(first.startswith(verb) for verb in _BEHAVIOUR_VERBS)


def lower_first(text: str) -> str:
    """Lowercase only the first character, keeping acronyms inside the text."""

    return text[:1].lower() + text[1:] if text else text


def _verb_base(word: str) -> str:
    """The base form of a stated verb: "Tracks" -> "track", "Processes" -> "process".

    Requirements are extracted in the third person ("tracks expenses"), so
    interpolating them into "I want to ..." or "The system can ..." produced
    "want to tracks" and "can tracks". Only conjugations whose base form is a
    known behaviour verb are rewritten, so a noun that happens to end in "s"
    is left alone.
    """

    lowered = word.lower()
    if lowered in _BEHAVIOUR_VERBS:
        return lowered
    candidates: list[str] = []
    if lowered.endswith("ies") and len(lowered) > 4:
        candidates.append(lowered[:-3] + "y")
    if lowered.endswith("es") and len(lowered) > 3:
        candidates.append(lowered[:-2])
    if lowered.endswith("s") and not lowered.endswith("ss") and len(lowered) > 3:
        candidates.append(lowered[:-1])
    for candidate in candidates:
        if candidate in _BEHAVIOUR_VERBS:
            return candidate
    return lowered


def verb_phrase(text: str) -> str:
    """A stated requirement as a base-form verb phrase: "Tracks expenses" ->
    "track expenses"."""

    stripped = text.strip().rstrip(".")
    if not stripped:
        return ""
    first, _, rest = stripped.partition(" ")
    base = _verb_base(first)
    return base + ((" " + rest) if rest else "")


def user_story(text: str) -> str:
    """Phrase one stated requirement as a user story that reads as English.

    The previous template interpolated the requirement verbatim, producing
    "As a user, I want tracks expenses". A requirement extracted as a verb
    phrase becomes an infinitive; anything else is a noun phrase after "need".
    """

    stripped = text.strip().rstrip(".")
    if not stripped:
        return ""
    if _reads_as_behaviour(stripped):
        return (
            f"As a user, I want to {verb_phrase(stripped)}, "
            "so the project does what was asked."
        )
    return f"As a user, I need {lower_first(stripped)}, so the project does what was asked."


def kind_label(kind: ProjectKind) -> str:
    """The human name used in generated prose, e.g. "CLI" rather than "cli_tool"."""

    return {
        ProjectKind.WEB_APP: "web",
        ProjectKind.API_SERVICE: "service",
        ProjectKind.CLI_TOOL: "CLI",
        ProjectKind.LIBRARY: "library",
        ProjectKind.AUTOMATION: "automation",
        ProjectKind.ML_EXPERIMENT: "machine-learning",
        ProjectKind.APPLICATION: "general-purpose",
    }[kind]


def _derive_users(idea: str, kind: ProjectKind) -> list[str]:
    match = re.search(r"\bfor\s+([^.,;]{3,80})", idea, re.IGNORECASE)
    if match:
        return [f"People who need: {match.group(1).strip()}"]
    defaults = {
        ProjectKind.WEB_APP: ["Visitors using a web browser"],
        ProjectKind.API_SERVICE: ["Client applications calling the HTTP API"],
        ProjectKind.CLI_TOOL: ["Developers working from a terminal"],
        ProjectKind.LIBRARY: ["Python developers importing the package"],
        ProjectKind.AUTOMATION: ["Operators running scheduled jobs"],
        ProjectKind.ML_EXPERIMENT: ["Researchers comparing model results"],
        ProjectKind.APPLICATION: ["The person who asked for this project"],
    }
    return defaults[kind]


def _questions_for(kind: ProjectKind) -> list[Question]:
    common = [
        Question(
            text="What must explicitly NOT be in scope for the first version?",
            rationale="Without a non-goal, scope creep is indistinguishable from progress.",
        )
    ]
    by_kind = {
        ProjectKind.WEB_APP: [
            Question(
                text="Does the first version need user accounts or authentication?",
                rationale="Authentication changes the data model, the threat model and the test plan.",
            ),
            Question(
                text="Where should data persist: in memory, a local file, or a database?",
                rationale="Persistence choice determines whether state survives a restart.",
            ),
        ],
        ProjectKind.API_SERVICE: [
            Question(
                text="Which clients call this API, and over what protocol (HTTP/JSON, gRPC, other)?",
                rationale="The transport decides the contract shape and the compatibility guarantees.",
            ),
            Question(
                text="Does the API need authentication, and if so for which routes?",
                rationale="An unauthenticated API and an authenticated one have different failure modes.",
            ),
        ],
        ProjectKind.CLI_TOOL: [
            Question(
                text="Which commands, flags and inputs must the first version accept?",
                rationale="The CLI surface is the contract; leaving it implicit makes the tool unusable.",
            ),
            Question(
                text="May it use third-party dependencies, or must it run on the standard library alone?",
                rationale="A dependency-free tool is verifiable anywhere; a dependency changes installation.",
            ),
        ],
        ProjectKind.LIBRARY: [
            Question(
                text="What is the public API surface: which functions or classes must exist?",
                rationale="A library's value is its interface; it has to be named before it is built.",
            ),
            Question(
                text="Which Python versions must it support?",
                rationale="The supported range constrains syntax and typing choices.",
            ),
        ],
        ProjectKind.AUTOMATION: [
            Question(
                text="What triggers the automation: a schedule, a file change, a webhook or a manual run?",
                rationale="The trigger determines the runtime model and how failures are surfaced.",
            ),
            Question(
                text="What should happen when a step fails: retry, alert, or stop?",
                rationale="Failure behaviour is the part that decides whether it is safe to run unattended.",
            ),
        ],
        ProjectKind.ML_EXPERIMENT: [
            Question(
                text="Which dataset and metric define success?",
                rationale="A result without a pinned dataset and metric is not comparable to anything.",
            ),
            Question(
                text="Is a baseline required before any new method is evaluated?",
                rationale="Without a baseline, an improvement cannot be attributed to the change.",
            ),
        ],
        ProjectKind.APPLICATION: [
            Question(
                text="Who uses it, and what is the single most important thing it must do?",
                rationale="The primary workflow decides what belongs in the first version.",
            ),
            Question(
                text="How is it run: a command, a server, or a scheduled job?",
                rationale="The execution model decides the project skeleton and the verification commands.",
            ),
        ],
    }
    return (by_kind[kind] + common)[:MAX_QUESTIONS]


def resolve_python_executable() -> str:
    """The interpreter name that is *proven* to run on this host.

    Generated verification commands are argv arrays that a later stage executes
    for real. Writing ``python`` when only ``python3`` exists would make the
    scaffold's own acceptance check fail for a reason that has nothing to do
    with the generated code, so the name is resolved here instead of assumed.
    """

    for candidate in ("python3", "python"):
        found = shutil.which(candidate)
        if found:
            return candidate
    # The workbench itself is running, so its own interpreter exists by
    # definition; use its absolute path rather than inventing a name.
    return sys.executable


def _stack_for(kind: ProjectKind, idea_lowered: str) -> tuple[list[StackChoice], str, list[list[str]]]:
    """Declared stack, template name and verification commands for a kind.

    Templates are standard-library only on purpose: the declared verification
    commands must actually pass immediately after scaffolding, on a machine with
    no extra packages installed. A template that needs a dependency would make
    the scaffold's own acceptance criteria unverifiable.
    """

    py = resolve_python_executable()

    if kind == ProjectKind.WEB_APP:
        stack = [
            StackChoice("language", "HTML/CSS/JavaScript", "Runs in any browser with no build step.", "ASSUMED"),
            StackChoice("server", "None (static files)", "A static first version needs no backend.", "ASSUMED"),
            StackChoice("tests", "Node-free smoke checks", "Avoids requiring a JavaScript toolchain.", "ASSUMED"),
        ]
        return stack, "static-web", [[py, "-c", "import pathlib,sys; sys.exit(0 if pathlib.Path('index.html').is_file() else 1)"]]
    if kind == ProjectKind.API_SERVICE:
        stack = [
            StackChoice("language", "Python 3.11+", "Standard library HTTP server keeps the first version dependency-free.", "ASSUMED"),
            StackChoice("framework", "http.server (stdlib)", "No install step; the contract is visible in one file.", "ASSUMED"),
            StackChoice("tests", "unittest", "Ships with Python; runs anywhere the code runs.", "ASSUMED"),
        ]
        return stack, "python-api", [
            [py, "-m", "compileall", "-q", "src"],
            [py, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
        ]
    if kind == ProjectKind.CLI_TOOL:
        stack = [
            StackChoice("language", "Python 3.11+", "Present on the host that runs the workbench.", "ASSUMED"),
            StackChoice("cli", "argparse (stdlib)", "No dependency, stable output, easy to test.", "ASSUMED"),
            StackChoice("tests", "unittest", "Ships with Python; runs anywhere the code runs.", "ASSUMED"),
        ]
        return stack, "python-cli", [
            [py, "-m", "compileall", "-q", "src"],
            [py, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
        ]
    if kind == ProjectKind.LIBRARY:
        stack = [
            StackChoice("language", "Python 3.11+", "Matches the workbench's own supported runtime.", "ASSUMED"),
            StackChoice("layout", "src/ package layout", "Prevents accidental imports of the working tree.", "ASSUMED"),
            StackChoice("tests", "unittest", "Ships with Python; runs anywhere the code runs.", "ASSUMED"),
        ]
        return stack, "python-package", [
            [py, "-m", "compileall", "-q", "src"],
            [py, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
        ]
    if kind == ProjectKind.ML_EXPERIMENT:
        stack = [
            StackChoice("language", "Python 3.11+", "Matches the workbench's own supported runtime.", "ASSUMED"),
            StackChoice("dependencies", "None in the scaffold", "Heavy ML dependencies are a deliberate later decision, not a default.", "ASSUMED"),
            StackChoice("tests", "unittest", "Ships with Python; runs anywhere the code runs.", "ASSUMED"),
        ]
        return stack, "python-package", [
            [py, "-m", "compileall", "-q", "src"],
            [py, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
        ]
    if kind == ProjectKind.AUTOMATION:
        stack = [
            StackChoice("language", "Python 3.11+", "Matches the workbench's own supported runtime.", "ASSUMED"),
            StackChoice("entrypoint", "python -m <package>", "Runs the same way interactively and from a scheduler.", "ASSUMED"),
            StackChoice("tests", "unittest", "Ships with Python; runs anywhere the code runs.", "ASSUMED"),
        ]
        return stack, "python-cli", [
            [py, "-m", "compileall", "-q", "src"],
            [py, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
        ]
    stack = [
        StackChoice("language", "Python 3.11+", "Matches the workbench's own supported runtime.", "ASSUMED"),
        StackChoice("layout", "src/ package layout", "Prevents accidental imports of the working tree.", "ASSUMED"),
        StackChoice("tests", "unittest", "Ships with Python; runs anywhere the code runs.", "ASSUMED"),
    ]
    return stack, "python-package", [
        [py, "-m", "compileall", "-q", "src"],
        [py, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
    ]


def derive_package_name(slug: str) -> str:
    """A short, valid Python package name from a project slug.

    A slug can be up to 62 characters, which makes an unusable module name and
    an unwieldy import. The first few meaningful words are enough to identify
    the package, and the full title stays available in the project metadata.
    """

    words = [word for word in re.split(r"[-_]+", slug.lower()) if word]
    # Drop filler words that carry no identity.
    stop = {"a", "an", "the", "that", "for", "with", "and", "to", "of", "in", "on"}
    meaningful = [word for word in words if word not in stop] or words or ["app"]
    name = "_".join(meaningful[:3])[:32].strip("_")
    name = re.sub(r"[^a-z0-9_]", "_", name)
    if not name:
        name = "app"
    if name[0].isdigit():
        name = "pkg_" + name
    return name


def _modules_for(kind: ProjectKind, package: str) -> list[str]:
    """The files the plan promises to create, in creation order."""

    common = ["README.md", "pyproject.toml", "src/" + package + "/__init__.py", "tests/test_smoke.py"]
    by_kind = {
        ProjectKind.WEB_APP: ["index.html", "styles.css", "app.js", "README.md"],
        ProjectKind.API_SERVICE: [
            "README.md",
            "pyproject.toml",
            "src/" + package + "/__init__.py",
            "src/" + package + "/server.py",
            "tests/test_smoke.py",
        ],
        ProjectKind.CLI_TOOL: [
            "README.md",
            "pyproject.toml",
            "src/" + package + "/__init__.py",
            "src/" + package + "/cli.py",
            "tests/test_smoke.py",
        ],
        ProjectKind.AUTOMATION: [
            "README.md",
            "pyproject.toml",
            "src/" + package + "/__init__.py",
            "src/" + package + "/run.py",
            "tests/test_smoke.py",
        ],
        ProjectKind.ML_EXPERIMENT: [
            "README.md",
            "pyproject.toml",
            "src/" + package + "/__init__.py",
            "src/" + package + "/experiment.py",
            "tests/test_smoke.py",
        ],
    }
    return by_kind.get(kind, common)


def _milestones_for(kind: ProjectKind) -> list[str]:
    shared = [
        "The scaffolded tree builds and its declared checks pass.",
        "The primary workflow described in the specification runs end to end.",
        "Failures are reported rather than swallowed.",
        "A user can follow the README and reproduce the result.",
    ]
    extra = {
        ProjectKind.WEB_APP: "The page renders without console errors at a normal viewport.",
        ProjectKind.API_SERVICE: "Every documented endpoint answers with the declared status codes.",
        ProjectKind.CLI_TOOL: "Every documented command and flag behaves as the help text says.",
        ProjectKind.LIBRARY: "The documented public API is importable and typed.",
        ProjectKind.AUTOMATION: "A failed run leaves enough evidence to diagnose it.",
        ProjectKind.ML_EXPERIMENT: "A result is reproducible from a pinned dataset and seed.",
    }
    specific = extra.get(kind)
    return ([specific] if specific else []) + shared


def _criteria_for(features: list[Feature], kind: ProjectKind, template: str) -> list[str]:
    """Observable acceptance criteria: one per stated feature, plus a baseline.

    The baseline criteria are the ones that can be checked mechanically right
    after scaffolding, which is what makes the first handoff meaningful.
    """

    criteria: list[str] = []
    for feature in features:
        if _reads_as_behaviour(feature.text):
            criteria.append(f"The system can {verb_phrase(feature.text)}.")
        else:
            criteria.append(
                f"The system supports {lower_first(feature.text.rstrip('.'))}."
            )
    if not criteria:
        criteria.append("The primary workflow described in the idea runs end to end.")
    baseline = [
        "The project builds without errors using its declared verification commands.",
        "Every module named in the implementation plan exists in the scaffolded tree.",
        "The scaffolded repository has one clean initial commit and a README explaining how to run it.",
    ]
    criteria.extend(baseline)
    deduped: list[str] = []
    for item in criteria:
        if item not in deduped:
            deduped.append(item)
    return deduped[:MAX_CRITERIA]


def analyze_idea(idea: str) -> IdeaAnalysis:
    """Derive a specification skeleton from a project idea. Pure and repeatable."""

    cleaned = clean_text(idea)
    if not cleaned:
        raise ValueError("an idea must contain at least one visible character")
    lowered = cleaned.lower()
    kind, evidence = _detect_kind(lowered)
    title = derive_title(cleaned)
    slug = slugify_title(title)
    package = derive_package_name(slug)
    fragments = _split_features(cleaned)

    features: list[Feature] = []
    for fragment in fragments:
        if _reads_as_behaviour(fragment):
            features.append(Feature(text=fragment[:1].upper() + fragment[1:], source="STATED"))
    if not features:
        # No behaviour verb was found: treat the whole idea as the one stated
        # requirement rather than inventing a decomposition.
        features.append(Feature(text=title, source="STATED"))
    elif len(features) == 1 and len(fragments) > 1:
        # Some fragments were dropped because they read as nouns; keep them as
        # stated context instead of discarding what the user wrote.
        for fragment in fragments:
            if not _reads_as_behaviour(fragment) and len(fragment) >= 3:
                features.append(Feature(text=fragment[:1].upper() + fragment[1:], source="STATED"))

    stack, template, commands = _stack_for(kind, lowered)
    questions = _questions_for(kind)
    criteria = _criteria_for(features, kind, template)

    limitations = [
        "Requirements were extracted by keyword and clause heuristics, not by understanding the domain.",
        "Any stack choice marked ASSUMED was not stated in the idea and should be reviewed before building.",
    ]
    if len(fragments) >= MAX_FEATURES:
        limitations.append(
            f"The idea named more than {MAX_FEATURES} features; only the first {MAX_FEATURES} were kept."
        )

    label = kind_label(kind)
    article = "an" if label[:1].lower() in "aeiou" else "a"
    requirements = "; ".join(
        verb_phrase(item.text)
        if _reads_as_behaviour(item.text)
        else f"support {lower_first(item.text.rstrip('.'))}"
        for item in features[:4]
    )
    # Do not say "a CLI ... is a CLI project": the kind sentence is only useful
    # when the title does not already name the kind.
    opener = (
        f"{title}."
        if label.lower() in title.lower()
        else f"{title} is {article} {label} project."
    )
    summary = f"{opener} It must: {requirements}."

    return IdeaAnalysis(
        idea=cleaned,
        title=title,
        slug=slug,
        kind=kind,
        kind_evidence=evidence,
        summary=summary,
        users=_derive_users(cleaned, kind),
        features=features,
        non_goals=[
            "Features not named in the idea are out of scope for the first version.",
            "Production hosting, scaling and multi-tenant operation are out of scope.",
        ],
        constraints=[
            "The scaffolded tree must build with no undeclared third-party dependencies.",
            "Verification commands are executed as argv arrays, never through a shell.",
        ],
        questions=questions,
        stack=stack,
        criteria=criteria,
        modules=_modules_for(kind, package),
        milestones=_milestones_for(kind),
        verification_commands=commands,
        template=template,
        limitations=limitations,
    )


__all__ = [
    "Feature",
    "IdeaAnalysis",
    "MAX_IDEA_CHARS",
    "ProjectKind",
    "Question",
    "StackChoice",
    "analyze_idea",
    "clean_text",
    "derive_package_name",
    "derive_title",
    "kind_label",
    "lower_first",
    "user_story",
    "verb_phrase",
    "resolve_python_executable",
    "slugify_title",
]
