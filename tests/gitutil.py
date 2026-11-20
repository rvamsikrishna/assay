"""Helpers that build throwaway git repositories for tests."""

from __future__ import annotations

from pathlib import Path

from assay.git.runner import git_text, run_git

_IDENTITY = [
    "-c",
    "user.name=Test",
    "-c",
    "user.email=test@example.com",
    "-c",
    "commit.gpgsign=false",
]


class WorkRepo:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True, exist_ok=True)
        run_git(["init", "--quiet", "--initial-branch=main", str(path)])

    def write(self, rel: str, content: str | bytes) -> None:
        target = self.path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8") if isinstance(content, str) else content
        target.write_bytes(data)

    def remove(self, rel: str) -> None:
        (self.path / rel).unlink()

    def git(self, *args: str) -> str:
        return git_text([*_IDENTITY, *args], cwd=self.path)

    def commit(self, message: str = "change") -> str:
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def checkout_new(self, branch: str) -> None:
        self.git("checkout", "--quiet", "-b", branch)

    def checkout(self, branch: str) -> None:
        self.git("checkout", "--quiet", branch)

    def diff(self, from_ref: str, to_ref: str) -> bytes:
        return run_git(
            [
                "diff",
                "--no-color",
                "--no-ext-diff",
                "--find-renames",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                from_ref,
                to_ref,
            ],
            cwd=self.path,
        ).stdout
