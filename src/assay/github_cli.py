"""The user's GitHub CLI (`gh`) as a source of GitHub tokens, instead of pasted tokens.

The token is read from `gh auth token --user <login>` when needed and kept in memory for a few
minutes; it is never copied into the credential store, so logging out of gh or revoking the
token takes effect here too. Each owner is tied to a named gh account, never to gh's active
account, which `gh auth switch` can change at any time.

Variables that would make gh answer with some other token (GH_TOKEN and friends) are removed
from its environment. Its output is never logged.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

HOST: Final = "github.com"
DEFAULT_TTL_SECONDS: Final = 300.0
_TIMEOUT_SECONDS: Final = 15.0
# Each of these makes gh print the variable's token instead of the chosen account's.
_TOKEN_VARIABLES: Final = (
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
    "GH_HOST",
)
_TOKEN_RE: Final = re.compile(r"^(?:gh[opsu]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{22,})$")
_VERSION_RE: Final = re.compile(r"gh version (\d+)\.(\d+)\.(\d+)")
_ERROR_CHARS: Final = 300


class GitHubCliError(Exception):
    """gh is missing, too old, or has no usable login for the account asked for.

    `assay.secrets` turns it into a SecretMissingError for callers that read tokens.
    """


@dataclass(frozen=True)
class GhAccount:
    login: str
    active: bool
    # From `gh auth status`: "repo", "read:org" and so on.
    scopes: tuple[str, ...]
    # "success" when gh holds a working login; anything else means `gh auth login` is needed.
    state: str

    @property
    def ok(self) -> bool:
        return self.state == "success"


Runner = Callable[..., subprocess.CompletedProcess[str]]


class GitHubCli:
    def __init__(
        self,
        command: Sequence[str] = ("gh",),
        *,
        ttl: float = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        run: Runner = subprocess.run,
    ) -> None:
        self.command = tuple(command)
        self._ttl = ttl
        self._clock = clock
        self._run = run
        self._lock = threading.Lock()
        self._tokens: dict[str, tuple[str, float]] = {}

    def environment(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k.upper() not in _TOKEN_VARIABLES}
        # Never wait for input or print an update notice into the output we parse.
        env["GH_PROMPT_DISABLED"] = "1"
        env["GH_NO_UPDATE_NOTIFIER"] = "1"
        env["NO_COLOR"] = "1"
        return env

    def _gh(self, *args: str) -> subprocess.CompletedProcess[str]:
        try:
            return self._run(  # a fixed command; no shell
                [*self.command, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=self.environment(),
                timeout=_TIMEOUT_SECONDS,
                check=False,
            )
        except FileNotFoundError as exc:
            raise GitHubCliError(
                "GitHub CLI (gh) is not installed or not on PATH. Install it from "
                "https://cli.github.com and run `gh auth login`, or add tokens instead."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise GitHubCliError(f"gh did not answer within {_TIMEOUT_SECONDS:.0f}s") from exc

    def version(self) -> tuple[int, int, int] | None:
        """The installed gh version, or None when its output is not recognised."""
        completed = self._gh("--version")
        match = _VERSION_RE.search(completed.stdout)
        if completed.returncode != 0 or match is None:
            return None
        return int(match[1]), int(match[2]), int(match[3])

    def accounts(self) -> list[GhAccount]:
        """The github.com accounts gh holds logins for, from `gh auth status --json`."""
        completed = self._gh("auth", "status", "--hostname", HOST, "--json", "hosts")
        if "unknown flag" in completed.stderr:
            raise GitHubCliError(_too_old())
        # gh exits 1 when any login is broken but still prints the JSON; read what is there.
        try:
            data = json.loads(completed.stdout)
        except json.JSONDecodeError:
            if completed.returncode != 0:
                # Not logged in at all: gh prints a message and no JSON.
                return []
            raise GitHubCliError("gh auth status printed something unexpected") from None
        entries = data.get("hosts", {}).get(HOST, []) if isinstance(data, dict) else []
        accounts = [
            GhAccount(
                login=str(entry.get("login", "")),
                active=bool(entry.get("active")),
                scopes=tuple(
                    s.strip() for s in str(entry.get("scopes") or "").split(",") if s.strip()
                ),
                state=str(entry.get("state", "")),
            )
            for entry in entries
            if isinstance(entry, dict) and entry.get("login")
        ]
        return sorted(accounts, key=lambda a: a.login.lower())

    def token(self, login: str) -> str:
        """The token gh holds for `login` on github.com. Raises `GitHubCliError`."""
        key = login.lower()
        now = self._clock()
        with self._lock:
            cached = self._tokens.get(key)
            if cached is not None and now - cached[1] < self._ttl:
                return cached[0]
        completed = self._gh("auth", "token", "--hostname", HOST, "--user", login)
        if completed.returncode != 0:
            raise GitHubCliError(_token_failure(login, completed.stderr))
        token = completed.stdout.strip()
        if not _TOKEN_RE.fullmatch(token):
            # Never echo what was printed: it may be a token in a form we do not expect.
            raise GitHubCliError(f"gh printed something that is not a GitHub token for {login}")
        with self._lock:
            self._tokens[key] = (token, now)
        return token

    def forget(self) -> None:
        """Drop every cached token; the next call asks gh again."""
        with self._lock:
            self._tokens.clear()


def _too_old() -> str:
    return "the installed GitHub CLI (gh) is too old; update it (gh 2.40 or later is needed)"


def _token_failure(login: str, stderr: str) -> str:
    if "unknown flag" in stderr:
        return _too_old()
    if "no oauth token found" in stderr.lower():
        return (
            f"gh holds no login for {login} on {HOST}. Run `gh auth login` and sign in as "
            f"{login}, or add tokens instead."
        )
    detail = stderr.strip()[:_ERROR_CHARS]
    return f"gh auth token failed for {login}: {detail or 'no message'}"
