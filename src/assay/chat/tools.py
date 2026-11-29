"""Read-only tools the chat model can call. They read the local mirror, never the network.

Every tool refuses secret-bearing paths (the same denylist that keeps them out of the context
pack), caps its output, and reports problems as tool errors the model can react to.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from assay.analysis.paths import is_secret_path
from assay.analysis.secret_scan import mask_secrets
from assay.git.mirror import Mirror, MirrorError
from assay.git.runner import GitError
from assay.github.rest import GitHubError
from assay.review.anchor import split_lines
from assay.review.untrusted import neutralise_tags
from assay.secrets import SecretError

MAX_READ_LINES = 400
MAX_LINE_CHARS = 400
MAX_GREP_HITS = 80
MAX_LIST_FILES = 500
READ_MAX_BYTES = 2_000_000


def _strict(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


_REPO = {
    "type": "string",
    "description": (
        "owner/name of another repository listed as readable; empty for this PR's repository."
    ),
}


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "read_file",
        "description": (
            "Read lines of a file in the repository, at the PR's head commit (version 'head') or "
            "at the commit the PR branched from (version 'base'). Returns numbered lines, at most "
            f"{MAX_READ_LINES} per call. Use it to see code outside the diff: callers, "
            "definitions, tests, configuration."
        ),
        "input_schema": _strict(
            {
                "path": {"type": "string", "description": "Path from the repository root."},
                "start_line": {"type": "integer", "description": "First line, from 1."},
                "end_line": {"type": "integer", "description": "Last line, inclusive."},
                "version": {"type": "string", "enum": ["head", "base"]},
                "repo": _REPO,
            },
            ["path", "start_line", "end_line", "version", "repo"],
        ),
        "strict": True,
    },
    {
        "name": "search_code",
        "description": (
            "Search the repository at the PR's head commit, like git grep. Returns matching "
            f"lines with their paths and line numbers, at most {MAX_GREP_HITS}. Use it to find "
            "where a function, setting or name is defined or used."
        ),
        "input_schema": _strict(
            {
                "query": {"type": "string", "description": "Text to find, or a regex."},
                "regex": {
                    "type": "boolean",
                    "description": "Treat the query as an extended regular expression.",
                },
                "path_prefix": {
                    "type": "string",
                    "description": "Limit to a directory or file; empty for the whole repository.",
                },
                "repo": _REPO,
            },
            ["query", "regex", "path_prefix", "repo"],
        ),
        "strict": True,
    },
    {
        "name": "list_files",
        "description": (
            "List files at the PR's head commit under a directory, to find where things live. "
            f"At most {MAX_LIST_FILES} paths."
        ),
        "input_schema": _strict(
            {
                "path_prefix": {"type": "string", "description": "Directory; empty for the root."},
                "repo": _REPO,
            },
            ["path_prefix", "repo"],
        ),
        "strict": True,
    },
]


@dataclass(frozen=True)
class ToolOutcome:
    text: str
    is_error: bool
    summary: str  # one line for the activity log in the panel


def _clip(line: str) -> str:
    line = line.rstrip("\r")
    return line if len(line) <= MAX_LINE_CHARS else line[:MAX_LINE_CHARS] + " …"


@dataclass(frozen=True)
class RepoTarget:
    """A repository the tools can read, at a fixed commit."""

    mirror: Mirror
    head_sha: str
    # None where there is no "before" version (a repository read at its default branch).
    base_sha: str | None


# Resolves another repository on first use; it may fetch, so it runs only when asked for.
Resolver = Callable[[], RepoTarget]


class ChatTools:
    def __init__(
        self,
        mirror: Mirror,
        head_sha: str,
        base_sha: str,
        *,
        others: dict[str, Resolver] | None = None,
    ) -> None:
        self._primary = RepoTarget(mirror, head_sha, base_sha)
        self._resolvers = {name.lower(): resolve for name, resolve in (others or {}).items()}
        self._resolved: dict[str, RepoTarget] = {}

    def _target(self, tool_input: dict[str, Any]) -> tuple[RepoTarget, str]:
        """The repository a call is about, and a label prefix for the activity log."""
        name = str(tool_input.get("repo") or "").strip().lower()
        if not name:
            return self._primary, ""
        if name not in self._resolvers:
            readable = ", ".join(sorted(self._resolvers)) or "none"
            raise ValueError(
                f"{name} is not readable here. Other readable repositories: {readable}"
            )
        if name not in self._resolved:
            self._resolved[name] = self._resolvers[name]()
        return self._resolved[name], f"{name}: "

    def run(self, name: str, tool_input: dict[str, Any]) -> ToolOutcome:
        """Run one tool call. Output is masked here, before it can reach the model."""
        try:
            target, prefix = self._target(tool_input)
            if name == "read_file":
                outcome = self._read_file(target, tool_input)
            elif name == "search_code":
                outcome = self._search(target, tool_input)
            elif name == "list_files":
                outcome = self._list(target, tool_input)
            else:
                outcome = ToolOutcome(f"Unknown tool {name!r}.", True, f"unknown tool {name}")
            outcome = ToolOutcome(outcome.text, outcome.is_error, prefix + outcome.summary)
        except (
            MirrorError,
            GitError,
            GitHubError,
            SecretError,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            outcome = ToolOutcome(f"Error: {exc}", True, f"{name} failed")
        text = neutralise_tags(mask_secrets(outcome.text))
        return ToolOutcome(text, outcome.is_error, outcome.summary)

    def _read_file(self, target: RepoTarget, tool_input: dict[str, Any]) -> ToolOutcome:
        path = str(tool_input["path"]).strip().lstrip("/")
        version = "base" if tool_input.get("version") == "base" else "head"
        if is_secret_path(path):
            return ToolOutcome(
                f"Refused: {path} may hold secrets and is never read.", True, f"refused {path}"
            )
        if version == "base" and target.base_sha is None:
            return ToolOutcome(
                "That repository is read at its default branch; there is no base version.",
                True,
                f"{path}: no base version",
            )
        sha = target.base_sha if version == "base" and target.base_sha else target.head_sha
        content = target.mirror.read_file(sha, path, max_bytes=READ_MAX_BYTES)
        if content is None:
            return ToolOutcome(
                f"{path} does not exist at the {version} commit, or is too large.",
                True,
                f"{path} not found",
            )
        if b"\x00" in content[:8000]:
            return ToolOutcome(f"{path} is a binary file.", True, f"{path} is binary")
        lines = split_lines(content)
        start = max(1, int(tool_input.get("start_line") or 1))
        end = int(tool_input.get("end_line") or start + MAX_READ_LINES - 1)
        end = min(len(lines), end, start + MAX_READ_LINES - 1)
        if start > len(lines):
            return ToolOutcome(
                f"{path} has only {len(lines)} lines.", True, f"{path}: past the end"
            )
        body = "\n".join(f"{n:>6} | {_clip(lines[n - 1])}" for n in range(start, end + 1))
        more = f"\n(file continues to line {len(lines)})" if end < len(lines) else ""
        header = f"{path} at {version}, lines {start}-{end} of {len(lines)}:\n"
        label = f"read {path}:{start}-{end}" + (" (base)" if version == "base" else "")
        return ToolOutcome(header + body + more, False, label)

    def _search(self, target: RepoTarget, tool_input: dict[str, Any]) -> ToolOutcome:
        query = str(tool_input["query"])
        regex = bool(tool_input.get("regex", False))
        prefix = str(tool_input.get("path_prefix") or "")
        hits, truncated = target.mirror.grep(
            target.head_sha, query, regex=regex, prefix=prefix, limit=MAX_GREP_HITS
        )
        visible = [h for h in hits if not is_secret_path(h.path)]
        label = f"searched {json.dumps(query)}" + (f" in {prefix}" if prefix else "")
        if not visible:
            return ToolOutcome("No matches.", False, label + ": no matches")
        lines = [f"{h.path}:{h.line}: {_clip(h.text)}" for h in visible]
        if truncated:
            lines.append(f"(stopped at {MAX_GREP_HITS} matches; narrow the search)")
        return ToolOutcome("\n".join(lines), False, f"{label}: {len(visible)} matches")

    def _list(self, target: RepoTarget, tool_input: dict[str, Any]) -> ToolOutcome:
        prefix = str(tool_input.get("path_prefix") or "")
        paths, truncated = target.mirror.list_files(target.head_sha, prefix, limit=MAX_LIST_FILES)
        label = f"listed {prefix or 'the repository'}"
        if not paths:
            return ToolOutcome("No files there.", False, label + ": empty")
        text = "\n".join(paths) + (f"\n(first {MAX_LIST_FILES} only)" if truncated else "")
        return ToolOutcome(text, False, f"{label}: {len(paths)} files")
