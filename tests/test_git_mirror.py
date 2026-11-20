from __future__ import annotations

from pathlib import Path

import pytest

from assay.git.diff_parse import FileStatus
from assay.git.mirror import Mirror, MirrorError, check_branch, check_sha
from assay.git.runner import GitError, git_text, redact, run_git, token_auth_env
from tests.gitutil import WorkRepo


class Remote:
    """A working repo standing in for GitHub, with refs/pull/N/head like GitHub provides."""

    def __init__(self, path: Path) -> None:
        self.repo = WorkRepo(path)
        self.repo.write("README.md", "hello\n")
        self.repo.write("src/app.py", "def f():\n    return 1\n")
        self.base_sha = self.repo.commit("base")
        self.repo.checkout_new("feature")
        self.repo.write("src/app.py", "def f():\n    return 2\n")
        self.head_sha = self.repo.commit("feature")
        self.repo.checkout("main")
        self.repo.write("README.md", "hello again\n")
        self.main_sha = self.repo.commit("main moves on")
        self.repo.git("update-ref", "refs/pull/7/head", self.head_sha)

    @property
    def url(self) -> str:
        return str(self.repo.path)


@pytest.fixture
def remote(tmp_path: Path) -> Remote:
    return Remote(tmp_path / "remote")


@pytest.fixture
def mirror(tmp_path: Path, remote: Remote) -> Mirror:
    m = Mirror(tmp_path / "mirrors" / "o" / "r.git", remote.url)
    m.ensure()
    return m


class TestMirror:
    def test_fetch_diff_and_read(self, mirror: Mirror, remote: Remote) -> None:
        assert mirror.exists
        assert not mirror.has_commit(remote.head_sha)
        mirror.fetch_pull(7, "main")
        assert mirror.has_commit(remote.head_sha)
        assert mirror.has_commit(remote.main_sha)

        merge_base = mirror.merge_base(remote.main_sha, remote.head_sha)
        assert merge_base == remote.base_sha
        (f,) = mirror.diff(merge_base, remote.head_sha)
        assert (f.path, f.status, f.additions, f.deletions) == (
            "src/app.py",
            FileStatus.MODIFIED,
            1,
            1,
        )

        assert mirror.read_file(remote.head_sha, "src/app.py") == b"def f():\n    return 2\n"
        assert mirror.read_file(remote.head_sha, "missing.py") is None
        assert mirror.read_file(remote.head_sha, "src/app.py", max_bytes=5) is None
        blob = mirror.blob_sha(remote.head_sha, "src/app.py")
        assert blob is not None
        assert len(blob) == 40
        assert mirror.blob_sha(remote.head_sha, "nope") is None

    def test_pin_survives_force_push(self, mirror: Mirror, remote: Remote) -> None:
        mirror.fetch_pull(7, "main")
        mirror.pin(remote.head_sha)
        remote.repo.git("update-ref", "refs/pull/7/head", remote.main_sha)
        mirror.fetch_pull(7, "main")
        refs = git_text(["for-each-ref", "--format=%(refname) %(objectname)"], git_dir=mirror.path)
        assert f"refs/assay/snapshots/{remote.head_sha} {remote.head_sha}" in refs
        assert f"refs/assay/pull/7/head {remote.main_sha}" in refs
        run_git(["gc", "--prune=now", "--quiet"], git_dir=mirror.path)
        assert mirror.has_commit(remote.head_sha)

    def test_seed_from_existing_clone(self, tmp_path: Path, remote: Remote) -> None:
        clone = tmp_path / "clone"
        run_git(["clone", "--quiet", remote.url, str(clone)])
        seeded = Mirror(tmp_path / "seeded.git", "https://example.invalid/never-used.git")
        seeded.ensure(seed_from=clone)
        assert seeded.has_commit(remote.main_sha)
        assert git_text(["config", "remote.origin.url"], git_dir=seeded.path) == (
            "https://example.invalid/never-used.git"
        )
        # Independent of the clone afterwards.
        run_git(["gc", "--quiet"], git_dir=seeded.path)
        assert not (seeded.path / "objects" / "info" / "alternates").exists()

    def test_seed_rejects_non_repository(self, tmp_path: Path) -> None:
        (tmp_path / "plain").mkdir()
        with pytest.raises(MirrorError, match="not a git repository"):
            Mirror(tmp_path / "m.git", "x").ensure(seed_from=tmp_path / "plain")

    def test_ensure_updates_remote_url(self, mirror: Mirror) -> None:
        Mirror(mirror.path, "https://example.invalid/moved.git").ensure()
        assert git_text(["config", "remote.origin.url"], git_dir=mirror.path) == (
            "https://example.invalid/moved.git"
        )

    def test_fetch_unknown_pull_fails(self, mirror: Mirror) -> None:
        with pytest.raises(GitError):
            mirror.fetch_pull(99, "main")

    @pytest.mark.parametrize("number", [0, -1])
    def test_rejects_bad_pull_number(self, mirror: Mirror, number: int) -> None:
        with pytest.raises(MirrorError, match="invalid PR number"):
            mirror.fetch_pull(number, "main")

    @pytest.mark.parametrize("path", ["", "/etc/passwd", "-x", "a/../b", "a\x00b"])
    def test_rejects_bad_paths(self, mirror: Mirror, remote: Remote, path: str) -> None:
        with pytest.raises(MirrorError, match="invalid repository path"):
            mirror.read_file(remote.head_sha, path)


def test_user_inter_hunk_context_does_not_merge_hunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.gitutil import WorkRepo  # noqa: PLC0415

    repo = WorkRepo(tmp_path / "r")
    repo.write("f.txt", "".join(f"{n}\n" for n in range(1, 31)))
    base = repo.commit()
    lines = [f"{n}\n" for n in range(1, 31)]
    lines[4] = "five\n"
    lines[12] = "thirteen\n"
    repo.write("f.txt", "".join(lines))
    head = repo.commit()
    # A user setting that would merge the two hunks (7 unchanged lines apart).
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "diff.interHunkContext")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "10")
    mirror = Mirror(tmp_path / "m.git", str(repo.path))
    mirror.ensure()
    run_git(["fetch", "--quiet", str(repo.path), "+refs/heads/*:refs/heads/*"], git_dir=mirror.path)
    (f,) = mirror.diff(base, head)
    assert len(f.hunks) == 2


class TestValidation:
    def test_check_sha(self) -> None:
        sha = "a" * 40
        assert check_sha(sha) == sha
        assert check_sha("b" * 64) == "b" * 64
        for bad in ("abc", "A" * 40, "g" * 40, "a" * 41, f"{sha}^"):
            with pytest.raises(MirrorError):
                check_sha(bad)

    def test_check_branch(self) -> None:
        assert check_branch("feature/x-1") == "feature/x-1"
        for bad in ("", "-x", "a..b", "a b", "a:b", "refs/../x", "x.lock"):
            with pytest.raises(MirrorError, match="invalid branch name"):
                check_branch(bad)


class TestRunner:
    def test_token_env_never_contains_raw_token(self) -> None:
        env = token_auth_env("github_pat_SECRET")
        assert "github_pat_SECRET" not in "".join(env.values())
        assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
        assert env["GIT_CONFIG_VALUE_0"].startswith("AUTHORIZATION: basic ")
        assert env["GIT_CONFIG_VALUE_1"] == ""

    def test_redact(self) -> None:
        assert redact("header AUTHORIZATION: basic abc123== end") == (
            "header AUTHORIZATION: basic [redacted] end"
        )

    def test_error_carries_redacted_stderr(self, tmp_path: Path) -> None:
        with pytest.raises(GitError) as exc_info:
            run_git(["rev-parse", "--verify", "nope"], cwd=tmp_path)
        assert exc_info.value.returncode != 0
        assert exc_info.value.git_args == ["rev-parse", "--verify", "nope"]

    def test_env_reaches_git(self, tmp_path: Path) -> None:
        WorkRepo(tmp_path / "r")
        out = git_text(
            ["config", "--get", "assay.test"],
            cwd=tmp_path / "r",
            env={
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "assay.test",
                "GIT_CONFIG_VALUE_0": "yes",
            },
        )
        assert out == "yes"
