"""App-owned bare mirrors (PLAN.md section 2, "Code access in detail").

A mirror can be seeded from an existing clone, which copies objects locally and is then independent
of it. PR heads are fetched from `refs/pull/N/head`; analysed heads are pinned under
`refs/assay/snapshots/` so a force-push cannot lose them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from assay.git.blobs import forget_misses, read_blob
from assay.git.diff_parse import DiffFile, parse_diff
from assay.git.runner import GitError, git_text, run_git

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


def _check_prefix(prefix: str) -> str:
    """A directory or file prefix for a pathspec. Empty means the whole tree.

    A leading ":" would switch on git's pathspec magic, so it is refused like "-" and "..".
    """
    cleaned = prefix.strip().strip("/")
    if cleaned and (cleaned.startswith(":") or "*" in cleaned or "?" in cleaned or "[" in cleaned):
        raise MirrorError(f"invalid path prefix: {prefix!r}")
    return _check_path(cleaned) if cleaned else ""


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    author: str
    date: str
    subject: str


@dataclass(frozen=True)
class GrepHit:
    path: str
    line: int
    text: str


# A range-diff pair line: "1:  abc1234 = 1:  def5678 subject" ("-:  -------" when unmatched).
# Numbers are padded to a common width; the patch lines under a "!" pair are indented four.
_RANGE_PAIR_RE = re.compile(
    r"^ {0,3}(?:\d+|-):\s+(?:[0-9a-f]+|-+)\s+([=!<>])\s+(?:\d+|-):\s+(?:[0-9a-f]+|-+)\s?(.*)$"
)
_RANGE_MARKS = {"=": "unchanged", "!": "changed", "<": "removed", ">": "added"}


@dataclass(frozen=True)
class RangeDiff:
    text: str
    # Commits by what happened to them: unchanged, changed, removed (old only), added (new only).
    counts: dict[str, int]
    # One entry per pair line, in git's order: (what happened, commit subject).
    pairs: list[tuple[str, str]]


def parse_range_diff(text: str) -> RangeDiff:
    counts = dict.fromkeys(_RANGE_MARKS.values(), 0)
    pairs: list[tuple[str, str]] = []
    for line in text.splitlines():
        match = _RANGE_PAIR_RE.match(line)
        if match:
            kind = _RANGE_MARKS[match[1]]
            counts[kind] += 1
            pairs.append((kind, match[2].strip()))
    return RangeDiff(text, counts, pairs)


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
                "+refs/heads/*:refs/assay/seed/heads/*",
                "+refs/remotes/origin/*:refs/assay/seed/remotes/*",
            ],
            git_dir=self.path,
        )
        forget_misses(self.path)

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
                f"+refs/pull/{number}/head:refs/assay/pull/{number}/head",
                f"+refs/heads/{branch}:refs/assay/base/{branch}",
            ],
            git_dir=self.path,
            env=self.env,
        )
        forget_misses(self.path)

    def fetch_commits(self, shas: list[str]) -> None:
        """Fetch commits by SHA, kept under refs/assay/pinned/ so gc cannot drop them.

        GitHub serves any commit it still holds by SHA, including PR commits that a later
        force-push left unreachable, which a branch or refs/pull fetch would miss.
        """
        if not shas:
            return
        refspecs = [f"+{check_sha(sha)}:refs/assay/pinned/{sha}" for sha in shas]
        run_git(
            ["fetch", "--no-tags", "--quiet", "origin", *refspecs],
            git_dir=self.path,
            env=self.env,
        )
        forget_misses(self.path)

    def has_commit(self, sha: str) -> bool:
        result = run_git(
            ["cat-file", "-e", f"{check_sha(sha)}^{{commit}}"],
            git_dir=self.path,
            ok_codes=(0, 1, 128),
        )
        return result.returncode == 0

    def pin(self, sha: str) -> None:
        check_sha(sha)
        run_git(["update-ref", f"refs/assay/snapshots/{sha}", sha], git_dir=self.path)

    def merge_base(self, base_sha: str, head_sha: str) -> str:
        out = git_text(["merge-base", check_sha(base_sha), check_sha(head_sha)], git_dir=self.path)
        return check_sha(out)

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        """True when `descendant` was built on `ancestor`: a push of new commits, not a rewrite."""
        result = run_git(
            ["merge-base", "--is-ancestor", check_sha(ancestor), check_sha(descendant)],
            git_dir=self.path,
            ok_codes=(0, 1),
        )
        return result.returncode == 0

    def range_diff(self, old_base: str, old_head: str, new_base: str, new_head: str) -> RangeDiff:
        """`git range-diff` between two versions of a branch, for rebases and force-pushes."""
        result = run_git(
            [
                "range-diff",
                "--no-color",
                f"{check_sha(old_base)}..{check_sha(old_head)}",
                f"{check_sha(new_base)}..{check_sha(new_head)}",
            ],
            git_dir=self.path,
        )
        return parse_range_diff(result.stdout.decode("utf-8", errors="replace"))

    def diff(self, from_sha: str, to_sha: str) -> list[DiffFile]:
        """The PR diff: merge base to head, as GitHub shows it."""
        result = run_git(
            [
                "diff",
                "--no-color",
                "--no-ext-diff",
                "--no-textconv",
                "--full-index",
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

    def diff_text(self, from_sha: str, to_sha: str, paths: list[str]) -> str:
        """The same diff as `diff`, as unified-diff text, limited to the given paths."""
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
                *(_check_path(p) for p in paths),
            ],
            git_dir=self.path,
        )
        return result.stdout.decode("utf-8", errors="replace")

    def read_file(self, sha: str, path: str, max_bytes: int = 2_000_000) -> bytes | None:
        """A file's content at a commit; None if absent or larger than max_bytes."""
        return read_blob(self.path, check_sha(sha), _check_path(path), max_bytes)

    def blob_sha(self, sha: str, path: str) -> str | None:
        result = run_git(
            ["rev-parse", "--verify", "--quiet", f"{check_sha(sha)}:{_check_path(path)}"],
            git_dir=self.path,
            ok_codes=(0, 1, 128),
        )
        out = result.stdout.decode().strip()
        return out if result.returncode == 0 and out else None

    def list_files(self, sha: str, prefix: str = "", limit: int = 500) -> tuple[list[str], bool]:
        """Files at a commit under `prefix`. Returns (paths, truncated)."""
        spec = _check_prefix(prefix)
        args = ["ls-tree", "-r", "--name-only", "-z", check_sha(sha), "--"]
        if spec:
            args.append(spec)
        out = run_git(args, git_dir=self.path).stdout.decode("utf-8", errors="replace")
        paths = [p for p in out.split("\x00") if p]
        return paths[:limit], len(paths) > limit

    def grep(
        self,
        sha: str,
        pattern: str,
        *,
        regex: bool = False,
        word: bool = False,
        prefix: str = "",
        limit: int = 80,
    ) -> tuple[list[GrepHit], bool]:
        """Search the tree at a commit. Returns (hits, truncated). Binary files are skipped.

        Raises MirrorError for a pattern git cannot compile.
        """
        if not pattern or "\x00" in pattern or len(pattern) > 500:
            raise MirrorError("the search pattern must be 1 to 500 characters")
        spec = _check_prefix(prefix)
        args = ["grep", "-n", "-I", "-z", "--no-color", "-E" if regex else "-F"]
        if word:
            args.append("-w")
        args += ["-e", pattern]
        args += [check_sha(sha), "--"]
        if spec:
            args.append(spec)
        result = run_git(args, git_dir=self.path, ok_codes=(0, 1, 128))
        if result.returncode == 128:
            message = result.stderr.decode("utf-8", errors="replace").strip()
            raise MirrorError(f"invalid search pattern: {message[:200]}")
        hits: list[GrepHit] = []
        truncated = False
        # With -z each hit is "<sha>:<path>\0<line>\0<text>\n".
        for record in result.stdout.decode("utf-8", errors="replace").split("\n"):
            parts = record.split("\x00")
            if len(parts) < 3:
                continue
            path = parts[0].split(":", 1)[1] if ":" in parts[0] else parts[0]
            if not parts[1].isdigit():
                continue
            if len(hits) == limit:
                truncated = True
                break
            hits.append(GrepHit(path, int(parts[1]), "\x00".join(parts[2:])))
        return hits, truncated

    def commits(self, base_sha: str, head_sha: str, limit: int = 250) -> list[CommitInfo]:
        """Commits in the PR, oldest first, following first parents like GitHub's list."""
        out = run_git(
            [
                "log",
                "--first-parent",
                "--reverse",
                f"--max-count={limit}",
                "--format=%H%x00%an%x00%aI%x00%s",
                f"{check_sha(base_sha)}..{check_sha(head_sha)}",
                "--",
            ],
            git_dir=self.path,
        ).stdout.decode("utf-8", errors="replace")
        commits: list[CommitInfo] = []
        for line in out.splitlines():
            parts = line.split("\x00")
            if len(parts) == 4:
                commits.append(CommitInfo(parts[0], parts[1], parts[2], parts[3]))
        return commits

    def history_files(self, sha: str, limit: int) -> list[list[str]]:
        """The files each commit changed, newest first, for `limit` commits up to `sha`.

        Merges are left out: their file lists repeat what their parents changed.
        """
        out = run_git(
            [
                "log",
                "--no-merges",
                "--name-only",
                "--format=%x00",
                f"--max-count={limit}",
                check_sha(sha),
                "--",
            ],
            git_dir=self.path,
        ).stdout.decode("utf-8", errors="replace")
        return [
            [line for line in block.splitlines() if line.strip()]
            for block in out.split("\x00")
            if block.strip()
        ]

    def commit_diff(self, sha: str) -> list[DiffFile]:
        """One commit's own changes, against its first parent."""
        return self.diff(git_text(["rev-parse", f"{check_sha(sha)}^1"], git_dir=self.path), sha)

    def fetch_branch(self, branch: str) -> str:
        """Fetch a branch from the remote and return its tip."""
        name = check_branch(branch)
        ref = f"refs/assay/branches/{name}"
        run_git(
            ["fetch", "--no-tags", "--quiet", "origin", f"+refs/heads/{name}:{ref}"],
            git_dir=self.path,
            env=self.env,
        )
        forget_misses(self.path)
        return check_sha(git_text(["rev-parse", ref], git_dir=self.path))
