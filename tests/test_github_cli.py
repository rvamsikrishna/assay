from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from typing import Any

import pytest

from assay import secrets
from assay.github.rest import GitHubRest
from assay.github_cli import GitHubCli, GitHubCliError
from assay.secrets import GitHubCliLink, SecretError, SecretKind, SecretMissingError, SecretRef
from assay.services import default_github
from tests.conftest import READ_TOKEN, WRITE_TOKEN, MemoryKeyring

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
    status: Any = field(default_factory=lambda: STATUS)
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


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def fake() -> FakeGh:
    return FakeGh()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def gh(fake: FakeGh, clock: Clock) -> GitHubCli:
    return GitHubCli(("gh",), run=fake, clock=clock, ttl=300)


@pytest.fixture
def linked(gh: GitHubCli, monkeypatch: pytest.MonkeyPatch) -> GitHubCli:
    monkeypatch.setattr(secrets, "github_cli", gh)
    return gh


class TestGitHubCli:
    def test_accounts(self, gh: GitHubCli) -> None:
        accounts = gh.accounts()
        assert [a.login for a in accounts] == ["Personal", "work-account"]
        personal = accounts[0]
        assert personal.scopes == ("gist", "read:org", "repo", "workflow")
        assert not personal.active
        assert personal.ok

    def test_no_logins(self, gh: GitHubCli, fake: FakeGh) -> None:
        fake.status = {"hosts": {}}
        assert gh.accounts() == []

    def test_not_logged_in_without_json(self, gh: GitHubCli, fake: FakeGh) -> None:
        fake.stderr = "You are not logged into any GitHub hosts."
        assert gh.accounts() == []

    def test_unexpected_status_output(self, gh: GitHubCli, fake: FakeGh) -> None:
        fake.status = None
        with pytest.raises(GitHubCliError, match="unexpected"):
            gh.accounts()

    def test_broken_login_is_listed_but_not_ok(self, gh: GitHubCli, fake: FakeGh) -> None:
        fake.status = {
            "hosts": {"github.com": [{"state": "error", "login": "x", "active": True}, "junk"]}
        }
        (account,) = gh.accounts()
        assert not account.ok
        assert account.scopes == ()

    def test_old_gh_without_json(self, gh: GitHubCli, fake: FakeGh) -> None:
        fake.stderr = "unknown flag: --json"
        with pytest.raises(GitHubCliError, match="too old"):
            gh.accounts()

    def test_version(self, gh: GitHubCli, fake: FakeGh) -> None:
        assert gh.version() == (2, 85, 0)
        fake.version = "something else"
        assert gh.version() is None

    def test_token_for_the_named_account_not_the_active_one(
        self, gh: GitHubCli, fake: FakeGh
    ) -> None:
        assert gh.token("Personal") == GH_TOKEN_PERSONAL
        assert fake.calls == [
            ["gh", "auth", "token", "--hostname", "github.com", "--user", "Personal"]
        ]

    def test_token_is_cached_for_the_ttl(self, gh: GitHubCli, fake: FakeGh, clock: Clock) -> None:
        gh.token("personal")
        gh.token("PERSONAL")
        assert len(fake.calls) == 1
        clock.now += 301
        gh.token("personal")
        assert len(fake.calls) == 2
        gh.forget()
        gh.token("personal")
        assert len(fake.calls) == 3

    def test_unknown_account(self, gh: GitHubCli) -> None:
        with pytest.raises(GitHubCliError, match=r"no login for stranger.*gh auth login"):
            gh.token("stranger")

    def test_old_gh_without_user_flag(self, gh: GitHubCli, fake: FakeGh) -> None:
        fake.stderr = "unknown flag: --user"
        with pytest.raises(GitHubCliError, match="too old"):
            gh.token("personal")

    def test_other_failure_shows_gh_message(self, gh: GitHubCli, fake: FakeGh) -> None:
        fake.stderr = "something broke"
        with pytest.raises(GitHubCliError, match="something broke"):
            gh.token("personal")

    def test_output_that_is_not_a_token_is_not_echoed(self, gh: GitHubCli, fake: FakeGh) -> None:
        fake.printed = "hunter2 is my password\n"
        with pytest.raises(GitHubCliError) as exc_info:
            gh.token("personal")
        assert "hunter2" not in str(exc_info.value)

    def test_environment_drops_token_variables(
        self, gh: GitHubCli, fake: FakeGh, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GH_HOST"):
            monkeypatch.setenv(name, "x")
        monkeypatch.setenv("GH_CONFIG_DIR", "/somewhere")
        gh.token("personal")
        env = fake.envs[0]
        assert not {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GH_HOST"} & set(env)
        assert env["GH_CONFIG_DIR"] == "/somewhere"
        assert env["GH_PROMPT_DISABLED"] == "1"

    def test_missing_gh(self) -> None:
        missing = GitHubCli(("assay-test-no-such-gh-command",))
        with pytest.raises(GitHubCliError, match="not installed"):
            missing.version()

    def test_gh_that_hangs(self) -> None:
        def hang(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])

        with pytest.raises(GitHubCliError, match="did not answer"):
            GitHubCli(run=hang).token("personal")


class TestLinks:
    def test_link_and_read(self, memory_keyring: MemoryKeyring) -> None:
        secrets.link_github_cli("Acme", "Personal", post=True)
        assert secrets.github_cli_link("ACME") == GitHubCliLink(account="personal", post=True)
        assert secrets.github_owners() == ["acme"]
        assert all(GH_TOKEN_PERSONAL not in v for v in memory_keyring.store.values())

    def test_unlinked_owner(self) -> None:
        assert secrets.github_cli_link("acme") is None
        assert not secrets.unlink_github_cli("acme")

    @pytest.mark.parametrize(("owner", "account"), [("a b", "x"), ("acme", "-bad")])
    def test_rejects_invalid_names(self, owner: str, account: str) -> None:
        with pytest.raises(ValueError, match="needs a valid"):
            secrets.link_github_cli(owner, account, post=False)

    def test_unlink_drops_the_owner(self) -> None:
        secrets.link_github_cli("acme", "personal", post=False)
        assert secrets.unlink_github_cli("acme")
        assert secrets.github_owners() == []

    def test_owner_stays_while_tokens_or_link_remain(self) -> None:
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "acme"), READ_TOKEN)
        secrets.link_github_cli("acme", "personal", post=False)
        assert secrets.unlink_github_cli("acme")
        assert secrets.github_owners() == ["acme"]
        secrets.link_github_cli("acme", "personal", post=False)
        assert secrets.delete_secret(SecretRef(SecretKind.GITHUB_READ, "acme"))
        assert secrets.github_owners() == ["acme"]

    def test_unreadable_link(self, memory_keyring: MemoryKeyring) -> None:
        memory_keyring.store[("assay", "github-cli:acme")] = "not json"
        with pytest.raises(SecretError, match="connect it again"):
            secrets.github_cli_link("acme")


@pytest.mark.usefixtures("linked")
class TestTokenResolution:
    def test_read_comes_from_gh(self) -> None:
        secrets.link_github_cli("acme", "personal", post=False)
        assert secrets.get_github_read_token("acme") == GH_TOKEN_PERSONAL

    def test_stored_token_wins(self) -> None:
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "acme"), READ_TOKEN)
        secrets.link_github_cli("acme", "personal", post=True)
        assert secrets.get_github_read_token("acme") == READ_TOKEN
        assert secrets.get_github_write_token("acme") == GH_TOKEN_PERSONAL
        secrets.set_secret(SecretRef(SecretKind.GITHUB_WRITE, "acme"), WRITE_TOKEN)
        assert secrets.get_github_write_token("acme") == WRITE_TOKEN

    def test_posting_needs_permission(self) -> None:
        secrets.link_github_cli("acme", "personal", post=False)
        with pytest.raises(SecretMissingError, match="Posting through the GitHub CLI is off"):
            secrets.get_github_write_token("acme")

    def test_without_link_or_token(self) -> None:
        with pytest.raises(SecretMissingError, match="Settings > Credentials"):
            secrets.get_github_read_token("acme")
        with pytest.raises(SecretMissingError, match="Settings > Credentials"):
            secrets.get_github_write_token("acme")

    def test_gh_failure_is_a_missing_secret(self) -> None:
        secrets.link_github_cli("acme", "stranger", post=True)
        with pytest.raises(SecretMissingError, match="gh auth login"):
            secrets.get_github_read_token("acme")

    def test_read_client_from_gh_cannot_write(self) -> None:
        secrets.link_github_cli("acme", "personal", post=True)
        rest: GitHubRest = default_github("acme")
        with rest, pytest.raises(ValueError, match="read-only GitHub client"):
            rest.request("POST", "/repos/acme/shop/pulls/1/reviews", json={})
