"""Runs git as a subprocess, with output that does not depend on the user's git config.

Calls are synchronous. Callers on the event loop use `asyncio.to_thread`, which also avoids the
Windows limitation that only the Proactor event loop can run subprocesses.
"""

from __future__ import annotations

import base64
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

# Options that make output stable whatever the user has in ~/.gitconfig.
_STABLE_CONFIG = (
    "core.quotePath=false",
    "core.autocrlf=false",
    "core.fsmonitor=false",
    "color.ui=false",
    "diff.noprefix=false",
    "diff.mnemonicPrefix=false",
    "diff.interHunkContext=0",
    "log.showSignature=false",
)
_DEFAULT_TIMEOUT = 600
_SECRET_RE = re.compile(r"(AUTHORIZATION:\s*\w+\s+)\S+", re.IGNORECASE)


class GitError(Exception):
    def __init__(self, args: Sequence[str], returncode: int, stderr: str) -> None:
        self.git_args = list(args)
        self.returncode = returncode
        self.stderr = redact(stderr.strip())
        super().__init__(f"git {' '.join(self.git_args[:3])} failed ({returncode}): {self.stderr}")


def redact(text: str) -> str:
    return _SECRET_RE.sub(r"\1[redacted]", text)


def token_auth_env(token: str, host: str = "github.com") -> dict[str, str]:
    """Environment that authenticates HTTPS git calls with a token, without writing it anywhere.

    The header goes through GIT_CONFIG_* variables (git 2.31+), so it is never stored in a remote
    URL or a config file. Credential helpers are reset so a failure cannot open a login prompt.
    """
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": f"http.https://{host}/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
        "GIT_CONFIG_KEY_1": "credential.helper",
        "GIT_CONFIG_VALUE_1": "",
    }


def git_command(args: Sequence[str], git_dir: Path | None = None) -> list[str]:
    """The full git command line, with the options that keep output stable."""
    command = ["git"]
    for option in _STABLE_CONFIG:
        command += ["-c", option]
    if git_dir is not None:
        command += ["--git-dir", str(git_dir)]
    command += list(args)
    return command


def git_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment for a git call: never prompt, never take optional locks."""
    full_env = dict(os.environ)
    full_env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",  # never block on a username prompt
            "GIT_OPTIONAL_LOCKS": "0",
            "GCM_INTERACTIVE": "never",
            "LC_ALL": "C",
        }
    )
    if env:
        full_env.update(env)
    return full_env


def run_git(
    args: Sequence[str],
    *,
    git_dir: Path | None = None,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = _DEFAULT_TIMEOUT,
    ok_codes: Sequence[int] = (0,),
) -> subprocess.CompletedProcess[bytes]:
    """Run git and return the completed process. Raises GitError for codes not in `ok_codes`."""
    result = subprocess.run(  # noqa: S603 - fixed executable, argument list (no shell)
        git_command(args, git_dir),
        cwd=cwd,
        env=git_env(env),
        capture_output=True,
        timeout=timeout,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode not in ok_codes:
        raise GitError(args, result.returncode, result.stderr.decode("utf-8", errors="replace"))
    return result


def git_text(
    args: Sequence[str],
    *,
    git_dir: Path | None = None,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Run git and return stdout as stripped text."""
    result = run_git(args, git_dir=git_dir, cwd=cwd, env=env)
    return result.stdout.decode("utf-8", errors="replace").strip()
