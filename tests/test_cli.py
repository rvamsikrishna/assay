from __future__ import annotations

import socket
from collections.abc import Iterable

import keyring
import keyring.errors
import pytest

from assay import cli, secrets, secrets_check
from assay.github_cli import GitHubCli
from assay.secrets import SecretKind, SecretRef
from assay.secrets_check import CheckResult
from tests.conftest import ANTHROPIC_KEY, CLASSIC_TOKEN, READ_TOKEN, WRITE_TOKEN
from tests.fake_gh import FakeGh, use_fake_gh

READ = SecretRef(SecretKind.GITHUB_READ, "owner")
WRITE = SecretRef(SecretKind.GITHUB_WRITE, "owner")
ANTHROPIC = SecretRef(SecretKind.ANTHROPIC)


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Queue of values the hidden prompt returns, in order."""
    queue: list[str] = []

    def fake_prompt(prompt: str) -> str:
        if not queue:
            pytest.fail(f"unexpected prompt: {prompt}")
        return queue.pop(0)

    monkeypatch.setattr(cli, "prompt_secret", fake_prompt)
    return queue


class TestSetup:
    def test_stores_all_three(self, answers: list[str], capsys: pytest.CaptureFixture[str]) -> None:
        answers.extend([READ_TOKEN, WRITE_TOKEN, ANTHROPIC_KEY])
        assert cli.main(["secrets", "setup", "--owner", "owner"]) == 0
        assert secrets.get_github_read_token("owner") == READ_TOKEN
        assert secrets.get_github_write_token("owner") == WRITE_TOKEN
        assert secrets.get_anthropic_api_key() == ANTHROPIC_KEY

        out = capsys.readouterr().out
        assert "stored (github_pat_****1234)" in out
        assert "still missing" not in out
        assert "Next: uv run assay secrets check" in out
        for secret in (READ_TOKEN, WRITE_TOKEN, ANTHROPIC_KEY):
            assert secret not in out

    def test_skips_values_already_set(
        self, answers: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        secrets.set_secret(READ, READ_TOKEN)
        secrets.set_secret(ANTHROPIC, ANTHROPIC_KEY)
        answers.append(WRITE_TOKEN)
        assert cli.main(["secrets", "setup", "--owner", "owner"]) == 0
        out = capsys.readouterr().out
        assert "already set (github_pat_****1234); skipping" in out
        assert secrets.get_github_write_token("owner") == WRITE_TOKEN
        assert answers == []

    def test_replace_asks_again(self, answers: list[str]) -> None:
        secrets.set_secret(READ, READ_TOKEN)
        answers.extend([CLASSIC_TOKEN, "", ""])
        assert cli.main(["secrets", "setup", "--owner", "owner", "--replace"]) == 0
        assert secrets.get_github_read_token("owner") == CLASSIC_TOKEN

    def test_enter_skips_and_reports_missing(
        self, answers: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        answers.extend(["", "", ANTHROPIC_KEY])
        assert cli.main(["secrets", "setup", "--owner", "owner"]) == 0
        out = capsys.readouterr().out
        assert out.count("skipped") == 2
        assert "2 secret(s) still missing" in out
        assert not secrets.is_set(READ)

    def test_invalid_value_is_asked_again(
        self, answers: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        answers.extend(["not-a-token", READ_TOKEN, WRITE_TOKEN, ANTHROPIC_KEY])
        assert cli.main(["secrets", "setup", "--owner", "owner"]) == 0
        out = capsys.readouterr().out
        assert "not stored: expected a personal access token" in out
        assert secrets.get_github_read_token("owner") == READ_TOKEN

    def test_same_token_for_read_and_write_is_refused(
        self, answers: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        answers.extend([READ_TOKEN, READ_TOKEN, WRITE_TOKEN, ANTHROPIC_KEY])
        assert cli.main(["secrets", "setup", "--owner", "owner"]) == 0
        assert "must be different" in capsys.readouterr().out
        assert secrets.get_github_write_token("owner") == WRITE_TOKEN

    def test_gives_up_after_three_bad_values(
        self, answers: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        answers.extend(["bad", "bad", "bad", "", ""])
        assert cli.main(["secrets", "setup", "--owner", "owner"]) == 0
        out = capsys.readouterr().out
        assert "giving up on GitHub read-only token for owner after 3 attempts" in out
        assert "3 secret(s) still missing" in out

    def test_prints_classic_token_warning(
        self, answers: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        answers.extend([CLASSIC_TOKEN, "", ""])
        cli.main(["secrets", "setup", "--owner", "owner"])
        assert "warning: This is a classic token" in capsys.readouterr().out

    def test_invalid_owner(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["secrets", "setup", "--owner", "bad owner"]) == 2
        assert "needs a valid GitHub owner" in capsys.readouterr().err


class TestSet:
    def test_sets_one_secret(self, answers: list[str]) -> None:
        answers.append(ANTHROPIC_KEY)
        assert cli.main(["secrets", "set", "anthropic"]) == 0
        assert secrets.get_anthropic_api_key() == ANTHROPIC_KEY

    def test_empty_input_is_not_a_skip(
        self, answers: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        answers.extend(["", "", ""])
        assert cli.main(["secrets", "set", "github-read", "--owner", "owner"]) == 1
        assert capsys.readouterr().out.count("empty input; try again") == 3

    def test_github_kind_requires_owner(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["secrets", "set", "github-write"]) == 2
        assert "needs a valid GitHub owner" in capsys.readouterr().err

    def test_unknown_kind_is_rejected_by_parser(self) -> None:
        with pytest.raises(SystemExit) as exc_info:
            cli.main(["secrets", "set", "github"])
        assert exc_info.value.code == 2


class TestDelete:
    def test_delete(self, capsys: pytest.CaptureFixture[str]) -> None:
        secrets.set_secret(WRITE, WRITE_TOKEN)
        assert cli.main(["secrets", "delete", "github-write", "--owner", "owner"]) == 0
        assert not secrets.is_set(WRITE)
        assert "Deleted GitHub write token (post reviews) for owner." in capsys.readouterr().out

    def test_delete_missing(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["secrets", "delete", "anthropic"]) == 1
        assert "Anthropic API key was not set." in capsys.readouterr().out


class TestStatus:
    def test_empty(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["secrets", "status"]) == 0
        assert capsys.readouterr().out.splitlines() == [
            "No GitHub owners set up. Run: uv run assay secrets setup --owner <owner>, "
            "or use gh: uv run assay secrets gh link --owner <owner> --account <login>",
            "Anthropic API key: not set",
        ]

    def test_masked_listing(self, capsys: pytest.CaptureFixture[str]) -> None:
        secrets.set_secret(READ, READ_TOKEN)
        secrets.set_secret(ANTHROPIC, ANTHROPIC_KEY)
        assert cli.main(["secrets", "status"]) == 0
        assert capsys.readouterr().out.splitlines() == [
            "GitHub read-only token for owner: github_pat_****1234",
            "GitHub write token (post reviews) for owner: not set",
            "Anthropic API key: sk-ant-****4321",
        ]


class FakeRunAll:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.ok = True

    def __call__(self, owners: Iterable[str]) -> list[CheckResult]:
        self.calls.append(list(owners))
        return [CheckResult("thing", ok=self.ok, detail="detail")]


class TestCheck:
    @pytest.fixture
    def fake_run_all(self, monkeypatch: pytest.MonkeyPatch) -> FakeRunAll:
        fake = FakeRunAll()
        monkeypatch.setattr(secrets_check, "run_all", fake)
        return fake

    def test_checks_all_stored_owners(
        self, fake_run_all: FakeRunAll, capsys: pytest.CaptureFixture[str]
    ) -> None:
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "b"), READ_TOKEN)
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "a"), READ_TOKEN)
        assert cli.main(["secrets", "check"]) == 0
        assert fake_run_all.calls == [["a", "b"]]
        assert "[ok  ] thing: detail" in capsys.readouterr().out

    def test_single_owner(self, fake_run_all: FakeRunAll) -> None:
        assert cli.main(["secrets", "check", "--owner", "x"]) == 0
        assert fake_run_all.calls == [["x"]]

    def test_failure_exit_code(
        self, fake_run_all: FakeRunAll, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fake_run_all.ok = False
        assert cli.main(["secrets", "check", "--owner", "x"]) == 1
        assert "[FAIL] thing: detail" in capsys.readouterr().out

    @pytest.mark.usefixtures("fake_run_all")
    def test_no_owner_is_a_failure(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["secrets", "check"]) == 1
        assert "No GitHub owner to check" in capsys.readouterr().out


def test_keyring_failure_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_args: object) -> None:
        raise keyring.errors.KeyringLocked("locked")

    monkeypatch.setattr(keyring, "get_password", broken)
    assert cli.main(["secrets", "status"]) == 1
    assert "the OS credential store failed: locked" in capsys.readouterr().err


class TestServe:
    def test_port_check(self) -> None:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            assert not cli.port_is_free("127.0.0.1", port)
        assert cli.port_is_free("127.0.0.1", port)

    def test_busy_port_stops_before_touching_anything(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(cli, "port_is_free", lambda _host, _port: False)

        def must_not_start(*_args: object, **_kwargs: object) -> int:
            pytest.fail("the server, database or worker must not start")

        monkeypatch.setattr(cli, "_serve", must_not_start)
        assert cli.main(["serve", "--port", "8765", "--no-browser"]) == 1
        assert "port 8765 is already in use" in capsys.readouterr().err

    def test_free_port_starts_the_server(self, monkeypatch: pytest.MonkeyPatch) -> None:
        started: list[tuple[int, bool, bool]] = []
        monkeypatch.setattr(cli, "port_is_free", lambda _host, _port: True)

        def fake_serve(port: int, *, open_browser: bool, dev: bool) -> int:
            started.append((port, open_browser, dev))
            return 0

        monkeypatch.setattr(cli, "_serve", fake_serve)
        assert cli.main(["serve", "--port", "9000"]) == 0
        assert cli.main(["serve", "--dev", "--no-browser"]) == 0
        assert started == [(9000, True, False), (8765, False, True)]


class TestGitHubCli:
    @pytest.fixture(autouse=True)
    def gh(self, monkeypatch: pytest.MonkeyPatch) -> FakeGh:
        return use_fake_gh(monkeypatch)

    def test_accounts(self, gh: FakeGh, capsys: pytest.CaptureFixture[str]) -> None:
        gh.status["hosts"]["github.com"].append({"state": "error", "login": "broken"})
        assert cli.main(["secrets", "gh", "accounts"]) == 0
        assert capsys.readouterr().out.splitlines() == [
            "broken: no scopes; login broken; run gh auth login",
            "Personal: gist, read:org, repo, workflow",
            "work-account: admin:public_key, gist, read:org, repo; gh's active account",
        ]

    def test_accounts_when_not_logged_in(
        self, gh: FakeGh, capsys: pytest.CaptureFixture[str]
    ) -> None:
        gh.status = {"hosts": {}}
        assert cli.main(["secrets", "gh", "accounts"]) == 1
        assert "gh auth login" in capsys.readouterr().out

    def test_accounts_without_gh(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(secrets, "github_cli", GitHubCli(("assay-test-no-such-gh",)))
        assert cli.main(["secrets", "gh", "accounts"]) == 1
        assert "not installed" in capsys.readouterr().err

    def test_link_status_unlink(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["secrets", "gh", "link", "--owner", "Acme", "--account", "personal"]) == 0
        assert "reviews you post go out as this account" in capsys.readouterr().out
        assert secrets.github_cli_link("acme") == secrets.GitHubCliLink("personal", post=True)
        assert cli.main(["secrets", "status"]) == 0
        assert "GitHub CLI for acme: account personal, posting on" in capsys.readouterr().out
        assert cli.main(["secrets", "gh", "unlink", "--owner", "acme"]) == 0
        assert cli.main(["secrets", "gh", "unlink", "--owner", "acme"]) == 1
        assert "was not linked" in capsys.readouterr().out

    def test_link_read_only(self, capsys: pytest.CaptureFixture[str]) -> None:
        argv = ["secrets", "gh", "link", "--owner", "acme", "--account", "personal", "--no-post"]
        assert cli.main(argv) == 0
        assert "posting needs a write token" in capsys.readouterr().out
        assert cli.main(["secrets", "status"]) == 0
        assert "posting off" in capsys.readouterr().out

    def test_link_needs_a_gh_login(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert cli.main(["secrets", "gh", "link", "--owner", "acme", "--account", "stranger"]) == 1
        assert "gh auth login" in capsys.readouterr().err
        assert secrets.github_owners() == []

    def test_link_invalid_owner(self) -> None:
        assert cli.main(["secrets", "gh", "link", "--owner", "a b", "--account", "personal"]) == 2
