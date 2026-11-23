"""A stand-in for the GitHub CLI (gh): answers the commands Assay runs, without a process.

Pass it as `run` to `GitHubCli`, or call `use_fake_gh` to put one behind `secrets.github_cli`.
"""

from __future__ import annotations

import copy
import json
import subprocess
from dataclasses import dataclass, field
from typing import Any

import pytest

from assay import secrets
from assay.github_cli import GitHubCli

GH_TOKEN_PERSONAL = "gho_" + "p" * 36
GH_TOKEN_WORK = "gho_" + "w" * 36

STATUS = {
    "hosts": {
        "github.com": [
            {
                "state": "success",
                "active": True,
                "host": "github.com",
                "login": "work-account",
                "tokenSource": "keyring",
                "scopes": "admin:public_key, gist, read:org, repo",
            },
            {
                "state": "success",
                "active": False,
                "host": "github.com",
                "login": "Personal",
                "tokenSource": "keyring",
                "scopes": "gist, read:org, repo, workflow",
            },
        ]
    }
}


@dataclass
class FakeGh:
    """Answers like gh for the commands Assay runs, and records how it was started."""

    tokens: dict[str, str] = field(
        default_factory=lambda: {"personal": GH_TOKEN_PERSONAL, "work-account": GH_TOKEN_WORK}
    )
    # A copy each time: a test may change it, and must not change it for the next test.
    status: Any = field(default_factory=lambda: copy.deepcopy(STATUS))
    version: str = (
        "gh version 2.85.0 (2026-01-14)\nhttps://github.com/cli/cli/releases/tag/v2.85.0\n"
    )
    calls: list[list[str]] = field(default_factory=list)
    envs: list[dict[str, str]] = field(default_factory=list)
    stderr: str | None = None
    printed: str | None = None

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        self.envs.append(dict(kwargs["env"]))
        assert kwargs["check"] is False
        assert kwargs["timeout"] > 0
        command = args[1:]

        def done(code: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args, code, out, err)

        if self.stderr is not None:
            return done(1, err=self.stderr)
        if command == ["--version"]:
            return done(0, self.version)
        if command[:2] == ["auth", "status"]:
            return done(0, json.dumps(self.status) if self.status is not None else "")
        if command[:2] == ["auth", "token"]:
            assert command[2:4] == ["--hostname", "github.com"]
            login = command[command.index("--user") + 1]
            if self.printed is not None:
                return done(0, self.printed)
            token = self.tokens.get(login.lower())
            if token is None:
                return done(1, err=f"no oauth token found for github.com account {login}\n")
            return done(0, token + "\n")
        raise AssertionError(f"unexpected gh call: {args}")


def use_fake_gh(monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    """Make `secrets.github_cli` answer from a fresh FakeGh, and return it."""
    fake = FakeGh()
    monkeypatch.setattr(secrets, "github_cli", GitHubCli(("gh",), run=fake))
    return fake
