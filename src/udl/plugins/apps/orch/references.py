"""
--------------
- references.py -
--------------

What a reference in a text is (45.22): a task's, feature's, question's, action's or agent's key,
a GitHub pull, issue, commit, branch or file address, a bare `#254`, or a file path. The
operations in plugin.py resolve each one against udl and GitHub; this module only reads the
text's own shape and makes a spec or text plain for a preview.
"""

# System Imports
import re
import unicodedata
from dataclasses import dataclass
from typing import Final, Literal
from urllib.parse import urlsplit

# Package Imports
from pydantic import AwareDatetime, BaseModel, ConfigDict

__all__ = [
    "BRANCH_PREFIXES",
    "BranchAnswer",
    "CommitAnswer",
    "GitHubAddress",
    "IssueAnswer",
    "ParsedFile",
    "PathsAnswer",
    "PullAnswer",
    "canonical_udl",
    "github_address",
    "parse_branch",
    "parse_commit",
    "parse_file",
    "parse_key",
    "parse_number",
    "parse_task_key",
    "plain_summary",
    "safe_reference",
]

_LINK: Final = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_TAG: Final = re.compile(r"<[^>]+>")
_SCRIPT: Final = re.compile(r"<(script|style)\b[^>]*>[\s\S]*?</\1>", re.IGNORECASE)
_SPACE: Final = re.compile(r"\s+")
_EMPHASIS: Final = re.compile(r"[*_~`]+")
_HEADING: Final = re.compile(r"^#{1,6}[ \t]*", re.MULTILINE)
_QUOTE: Final = re.compile(r"^[ \t]*>[ \t]?", re.MULTILINE)
_LIST: Final = re.compile(r"^[ \t]*(?:[-+*]|\d+\.)[ \t]+", re.MULTILINE)
_FENCE: Final = re.compile(r"^```[^\n]*\n[\s\S]*?^```[^\n]*$", re.MULTILINE)
_NUMBER: Final = re.compile(r"^#(\d+)$")
_TASK_KEY: Final = re.compile(r"^(?:[A-Z][A-Z0-9_]*-[0-9]+(?:\.[0-9]+)+|[0-9]{2,}\.[1-9][0-9]*)$")
_SCHEME: Final = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_FILE: Final = re.compile(r"^[^\s]+/[^\s]*$")
_COMMIT: Final = re.compile(r"^[0-9a-fA-F]{7,40}$")
_FEATURE_KEY: Final = re.compile(r"^(?:F-[1-9][0-9]*|[0-9]+)$")
_QUESTION_KEY: Final = re.compile(r"^Q-[1-9][0-9]*$")
_ACTION_KEY: Final = re.compile(r"^A-[1-9][0-9]*$")
_LINES: Final = re.compile(r"^L?(\d+)(?:-L?(\d+))?$")
_COLON_LINES: Final = re.compile(r":(\d+)(?:-(\d+))?$")
BRANCH_PREFIXES: Final = ("feat/", "fix/", "test/", "docs/", "chore/", "refactor/", "release/")
"""What a branch reference in a text starts with (`feat/45.22-text-links`)."""


def plain_summary(text: str | None, limit: int = 200) -> str | None:
    """The first `limit` characters of `text` as plain text (None when it has nothing to say)."""
    if text is None:
        return None
    value = _FENCE.sub("", text[:4000])
    value = _LINK.sub(lambda found: found.group(1), value)
    value = _SCRIPT.sub(" ", value)
    value = _TAG.sub(" ", value)
    value = _HEADING.sub("", value)
    value = _QUOTE.sub("", value)
    value = _LIST.sub("", value)
    value = _EMPHASIS.sub("", value)
    value = "".join(
        " "
        if character.isspace()
        else ""
        if unicodedata.category(character) in ("Cc", "Cf")
        else character
        for character in value
    )
    value = _SPACE.sub(" ", value).strip()
    if not value:
        return None
    return value[:limit]


@dataclass(frozen=True)
class GitHubAddress:
    """A GitHub address found in a text, and what part of GitHub it names."""

    kind: Literal["pull", "issue", "commit", "branch", "file"]
    """What it names."""
    slug: str
    """The repository (`owner/repo`)."""
    number: int | None = None
    """Its number, for a pull or an issue."""
    sha: str = ""
    """Its sha, for a commit."""
    rest: str = ""
    """What follows the kind in the path (a branch, or a branch and a file)."""
    fragment: str = ""
    """The part after `#` (a line in a file)."""

    @property
    def canonical(self) -> str:
        """The address in GitHub's canonical form."""
        base = f"https://github.com/{self.slug}"
        if self.kind == "pull":
            return f"{base}/pull/{self.number}"
        if self.kind == "issue":
            return f"{base}/issues/{self.number}"
        if self.kind == "commit":
            return f"{base}/commit/{self.sha}"
        if self.kind == "branch":
            return f"{base}/tree/{self.rest}"
        return f"{base}/blob/{self.rest}"


def github_address(text: str) -> GitHubAddress | None:
    """`text` as a GitHub address, or None when it is not one."""
    value = text.strip()
    if not value.startswith(("http://", "https://")):
        return None
    parts = urlsplit(value)
    if parts.hostname not in ("github.com", "www.github.com"):
        return None
    if parts.query:
        return None
    pieces = [piece for piece in parts.path.split("/") if piece]
    if len(pieces) < 4:
        return None
    slug = f"{pieces[0]}/{pieces[1]}"
    kind = pieces[2]
    rest = pieces[3:]
    if kind == "pull" and rest and rest[0].isdigit():
        return GitHubAddress("pull", slug, number=int(rest[0]), fragment=parts.fragment)
    if kind == "issues" and rest and rest[0].isdigit():
        return GitHubAddress("issue", slug, number=int(rest[0]), fragment=parts.fragment)
    if kind == "commit" and rest and rest[0]:
        if parse_commit(rest[0]) is None:
            return None
        return GitHubAddress("commit", slug, sha=rest[0], fragment=parts.fragment)
    if kind == "tree" and rest:
        branch = "/".join(rest)
        if parts.fragment or not safe_reference(branch):
            return None
        return GitHubAddress("branch", slug, rest=branch)
    if kind == "blob" and len(rest) >= 2:
        file_rest = "/".join(rest)
        if not safe_reference(file_rest):
            return None
        if parts.fragment and _LINES.match(parts.fragment) is None:
            return None
        return GitHubAddress("file", slug, rest=file_rest, fragment=parts.fragment)
    return None


def canonical_udl(text: str) -> tuple[str, str, str] | None:
    """A `udl:` URL as (kind, project, key); project is empty for an agent."""
    value = text.strip()
    if not value.startswith("udl:"):
        return None
    pieces = [piece for piece in value[4:].split("/") if piece]
    if len(pieces) < 2:
        return None
    kind = pieces[0]
    if kind == "agent":
        return kind, "", "/".join(pieces[1:])
    if kind not in ("task", "feature", "question", "action"):
        return None
    if len(pieces) < 3:
        return None
    return kind, pieces[1], "/".join(pieces[2:])


def parse_number(text: str) -> int | None:
    """The number of a bare `#254`, or None."""
    found = _NUMBER.match(text.strip())
    return int(found.group(1)) if found is not None else None


def parse_task_key(text: str) -> str | None:
    """`text` as a task key (`F-1.1`, `45.22`), or None when it is not one."""
    value = text.strip()
    return value if _TASK_KEY.match(value) is not None else None


def parse_key(text: str) -> tuple[str, str] | None:
    """`text` as a udl key of its kind: a task, a feature, a question or an action."""
    value = text.strip()
    if parse_task_key(value) is not None:
        return "task", value
    if _QUESTION_KEY.match(value) is not None:
        return "question", value
    if _ACTION_KEY.match(value) is not None:
        return "action", value
    if _FEATURE_KEY.match(value) is not None:
        return "feature", value
    return None


class _Answer(BaseModel):
    """One of GitHub's answers, as much of it as a reference reads."""

    model_config = ConfigDict(extra="ignore", from_attributes=True)


class PullAnswer(_Answer):
    """What `github_get_pull` says about a pull, as a reference reads it."""

    title: str = ""
    body: str | None = None
    updated_at: AwareDatetime | None = None


class IssueAnswer(_Answer):
    """What `github_get_issue` says about an issue, as a reference reads it."""

    title: str = ""
    state: str = ""
    body: str | None = None
    updated_at: AwareDatetime | None = None


class CommitAnswer(_Answer):
    """What `github_get_commit` says about a commit, as a reference reads it."""

    title: str = ""
    message: str = ""
    committed_at: AwareDatetime | None = None


class BranchAnswer(_Answer):
    """What `github_get_branch` says about a branch, as a reference reads it."""

    name: str = ""
    sha: str = ""


class PathsAnswer(_Answer):
    """What `github_list_paths` says about a branch's files, as a reference reads it."""

    ref: str = ""
    paths: list[str] = []
    truncated: bool = False


@dataclass(frozen=True)
class ParsedFile:
    """A file path found in a text, and its line fragment when it has one."""

    path: str
    """The file's path in the repository."""
    fragment: str = ""
    """The part after `#` (a line number or range), when it has one."""


def safe_reference(value: str) -> bool:
    """Whether a branch, path or fragment is safe to put in a GitHub address: no `..`, `?`,
    `#` or control character."""
    if any(character in value for character in ("..", "?", "#")):
        return False
    return not any(ord(character) < 32 or ord(character) == 127 for character in value)


def parse_commit(text: str) -> str | None:
    """`text` as a commit sha (7 to 40 hex digits with at least one letter and one digit), or
    None."""
    value = text.strip()
    if _COMMIT.match(value) is None:
        return None
    if not any(character.isdigit() for character in value):
        return None
    if not any(character.isalpha() for character in value):
        return None
    return value


def parse_branch(text: str) -> str | None:
    """`text` as a branch name (`feat/45.22-text-links`), or None when it is not one."""
    value = text.strip()
    if not value or any(character.isspace() for character in value):
        return None
    if _SCHEME.match(value) is not None:
        return None
    if not value.startswith(BRANCH_PREFIXES):
        return None
    if value.endswith("/") or value.split("/", 1)[1] == "":
        return None
    if not safe_reference(value):
        return None
    return value


def _line_fragment(start: str, end: str | None) -> str | None:
    """`L<start>` or `L<start>-L<end>`, or None when the range is not one (0, or backwards)."""
    first = int(start)
    if first <= 0:
        return None
    if end is None:
        return f"L{first}"
    last = int(end)
    if last < first:
        return None
    return f"L{first}-L{last}"


def parse_file(text: str) -> ParsedFile | None:
    """`text` as a repository file path (with `:40`, `:40-52` or `#L40-L52` as its lines), or
    None when it is not one."""
    value = text.strip()
    if not value or value.startswith(("udl:", "#", "/")):
        return None
    if _SCHEME.match(value) is not None:
        return None
    path, marker, hash_fragment = value.partition("#")
    fragment = ""
    if marker:
        found = _LINES.match(hash_fragment)
        if found is None:
            return None
        made = _line_fragment(found.group(1), found.group(2))
        if made is None:
            return None
        fragment = made
    else:
        found = _COLON_LINES.search(path)
        if found is not None:
            made = _line_fragment(found.group(1), found.group(2))
            if made is None:
                return None
            fragment = made
            path = path[: found.start()]
    if ":" in path or path.endswith("/") or _FILE.match(path) is None:
        return None
    if not safe_reference(path):
        return None
    return ParsedFile(path=path, fragment=fragment)
