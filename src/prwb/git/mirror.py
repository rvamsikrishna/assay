"""App-owned bare mirrors (PLAN.md section 2, "Code access in detail").

A mirror can be seeded from an existing clone, which copies objects locally and is then independent
of it. PR heads are fetched from `refs/pull/N/head`; analysed heads are pinned under
`refs/prwb/snapshots/` so a force-push cannot lose them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from prwb.git.diff_parse import DiffFile, parse_diff
from prwb.git.runner import GitError, git_text, run_git

_SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
DIFF_CONTEXT_LINES = 3


class MirrorError(Exception):
    pass


def check_sha(sha: str) -> str:
    if not _SHA_RE.fullmatch(sha):
        raise MirrorError(f"not a full commit SHA: {sha!r}")
    return sha


def check_branch(name: str) -> str:
    """Reject anything git would not accept as a branch name, before it reaches a refspec."""
    if not name or name.startswith("-"):
        raise MirrorError(f"invalid branch name: {name!r}")
    try:
        run_git(["check-ref-format", "--branch", name])
    except GitError as exc:
        raise MirrorError(f"invalid branch name: {name!r}") from exc
    return name


def _check_path(path: str) -> str:
    if not path or path.startswith(("/", "-")) or "\x00" in path or ".." in path.split("/"):
        raise MirrorError(f"invalid repository path: {path!r}")
    return path


class Mirror:
    def __init__(self, path: Path, remote_url: str, env: Mapping[str, str] | None = None) -> None:
        self.path = path
        self.remote_url = remote_url
        # Extra environment for network calls (for example runner.token_auth_env).
        self.env = dict(env or {})

    @property
    def exists(self) -> bool:
        return (self.path / "HEAD").is_file()

    def ensure(self, seed_from: Path | None = None) -> None:
        """Create the mirror if needed. Seeding copies objects from a local clone."""
        if not self.exists:
            self.path.mkdir(parents=True, exist_ok=True)
            run_git(["init", "--bare", "--quiet", str(self.path)])
            run_git(["config", "gc.auto", "0"], git_dir=self.path)
            if seed_from is not None:
                self._seed(seed_from)
        run_git(["config", "remote.origin.url", self.remote_url], git_dir=self.path)

    def _seed(self, clone: Path) -> None:
        if not (clone / ".git").exists() and not (clone / "HEAD").is_file():
            raise MirrorError(f"not a git repository: {clone}")
        run_git(
            [
                "fetch",
                "--no-tags",
                "--quiet",
                str(clone),
                "+refs/heads/*:refs/prwb/seed/heads/*",
                "+refs/remotes/origin/*:refs/prwb/seed/remotes/*",
            ],
            git_dir=self.path,
        )

    def fetch_pull(self, number: int, base_branch: str) -> None:
        """Fetch a PR head and its base branch from the remote."""
        if number <= 0:
            raise MirrorError(f"invalid PR number: {number}")
        branch = check_branch(base_branch)
        run_git(
            [
                "fetch",
                "--no-tags",
                "--quiet",
                "origin",
                f"+refs/pull/{number}/head:refs/prwb/pull/{number}/head",
                f"+refs/heads/{branch}:refs/prwb/base/{branch}",
            ],
            git_dir=self.path,
            env=self.env,
        )

    def has_commit(self, sha: str) -> bool:
        result = run_git(
            ["cat-file", "-e", f"{check_sha(sha)}^{{commit}}"],
            git_dir=self.path,
            ok_codes=(0, 1, 128),
        )
        return result.returncode == 0

    def pin(self, sha: str) -> None:
        check_sha(sha)
        run_git(["update-ref", f"refs/prwb/snapshots/{sha}", sha], git_dir=self.path)

    def merge_base(self, base_sha: str, head_sha: str) -> str:
        out = git_text(["merge-base", check_sha(base_sha), check_sha(head_sha)], git_dir=self.path)
        return check_sha(out)

    def diff(self, from_sha: str, to_sha: str) -> list[DiffFile]:
        """The PR diff: merge base to head, as GitHub shows it."""
        result = run_git(
            [
                "diff",
                "--no-color",
                "--no-ext-diff",
                "--no-textconv",
                "--find-renames",
                "--diff-algorithm=myers",
                f"--unified={DIFF_CONTEXT_LINES}",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                check_sha(from_sha),
                check_sha(to_sha),
                "--",
            ],
            git_dir=self.path,
        )
        return parse_diff(result.stdout)

    def read_file(self, sha: str, path: str, max_bytes: int = 2_000_000) -> bytes | None:
        """A file's content at a commit; None if absent or larger than max_bytes."""
        spec = f"{check_sha(sha)}:{_check_path(path)}"
        size = run_git(["cat-file", "-s", spec], git_dir=self.path, ok_codes=(0, 128))
        if size.returncode != 0 or int(size.stdout.strip() or b"0") > max_bytes:
            return None
        return run_git(["cat-file", "blob", spec], git_dir=self.path).stdout

    def blob_sha(self, sha: str, path: str) -> str | None:
        result = run_git(
            ["rev-parse", "--verify", "--quiet", f"{check_sha(sha)}:{_check_path(path)}"],
            git_dir=self.path,
            ok_codes=(0, 1, 128),
        )
        out = result.stdout.decode().strip()
        return out if result.returncode == 0 and out else None
