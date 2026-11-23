from __future__ import annotations

from collections.abc import Callable

import anthropic
import httpx2
import pytest

from assay import secrets, secrets_check
from assay.config import DEFAULT_MODELS
from assay.secrets import SecretKind, SecretRef
from assay.secrets_check import CheckResult
from tests.conftest import ANTHROPIC_KEY, READ_TOKEN, WRITE_TOKEN, MemoryKeyring
from tests.fake_gh import GH_TOKEN_PERSONAL, use_fake_gh

Handler = Callable[[httpx2.Request], httpx2.Response]


def _http(handler: Handler) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(handler))


def _anthropic_factory(handler: Handler) -> Callable[[str], anthropic.Anthropic]:
    def factory(api_key: str) -> anthropic.Anthropic:
        return anthropic.Anthropic(
            api_key=api_key,
            max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        )

    return factory


def _model_json(model_id: str) -> dict[str, object]:
    return {
        "type": "model",
        "id": model_id,
        "display_name": f"Display {model_id}",
        "created_at": "2026-10-01T00:00:00Z",
    }


def _error(status: int, kind: str) -> httpx2.Response:
    return httpx2.Response(status, json={"type": "error", "error": {"type": kind, "message": "x"}})


@pytest.fixture
def stored_tokens() -> None:
    secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "owner"), READ_TOKEN)
    secrets.set_secret(SecretRef(SecretKind.GITHUB_WRITE, "owner"), WRITE_TOKEN)
    secrets.set_secret(SecretRef(SecretKind.ANTHROPIC), ANTHROPIC_KEY)


@pytest.mark.usefixtures("stored_tokens")
class TestGitHub:
    def test_valid_token_reports_login_and_expiry(self) -> None:
        seen: list[httpx2.Request] = []

        def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(request)
            return httpx2.Response(
                200,
                json={"login": "rvamsikrishna"},
                headers={"github-authentication-token-expiration": "2027-01-01 00:00:00 UTC"},
            )

        result = secrets_check.check_github_token(
            SecretRef(SecretKind.GITHUB_READ, "owner"), _http(handler)
        )
        assert result == CheckResult(
            "GitHub read-only token for owner",
            ok=True,
            detail="authenticates as rvamsikrishna; expires 2027-01-01 00:00:00 UTC",
        )
        (request,) = seen
        assert request.method == "GET"
        assert str(request.url) == "https://api.github.com/user"
        assert request.headers["Authorization"] == f"Bearer {READ_TOKEN}"
        assert request.headers["X-GitHub-Api-Version"] == "2022-11-28"

    def test_write_token_is_checked_with_a_get_only(self) -> None:
        seen: list[httpx2.Request] = []

        def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(request)
            return httpx2.Response(200, json={"login": "x"})

        result = secrets_check.check_github_token(
            SecretRef(SecretKind.GITHUB_WRITE, "owner"), _http(handler)
        )
        assert result.ok
        assert result.detail == "authenticates as x; no expiry date"
        assert [r.method for r in seen] == ["GET"]
        assert seen[0].headers["Authorization"] == f"Bearer {WRITE_TOKEN}"

    @pytest.mark.parametrize(
        ("status", "detail"),
        [
            (401, "GitHub rejected the token (401). Is it expired?"),
            (500, "unexpected GitHub status 500"),
        ],
    )
    def test_error_statuses(self, status: int, detail: str) -> None:
        result = secrets_check.check_github_token(
            SecretRef(SecretKind.GITHUB_READ, "owner"),
            _http(lambda _r: httpx2.Response(status)),
        )
        assert result == CheckResult("GitHub read-only token for owner", ok=False, detail=detail)

    def test_network_failure(self) -> None:
        def handler(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("down", request=request)

        result = secrets_check.check_github_token(
            SecretRef(SecretKind.GITHUB_READ, "owner"), _http(handler)
        )
        assert not result.ok
        assert result.detail == "could not reach GitHub: ConnectError"

    def test_missing_token(self) -> None:
        result = secrets_check.check_github_token(
            SecretRef(SecretKind.GITHUB_READ, "nobody"),
            _http(lambda _r: pytest.fail("no request expected")),
        )
        assert not result.ok
        assert "is not set" in result.detail

    def test_rejects_non_github_ref(self) -> None:
        with pytest.raises(ValueError, match="not a GitHub token"):
            secrets_check.check_github_token(
                SecretRef(SecretKind.ANTHROPIC), _http(lambda _r: httpx2.Response(200))
            )

    def test_token_never_appears_in_results(self) -> None:
        def handler(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(401)

        result = secrets_check.check_github_token(
            SecretRef(SecretKind.GITHUB_READ, "owner"), _http(handler)
        )
        assert READ_TOKEN not in repr(result)


@pytest.mark.usefixtures("stored_tokens")
class TestAnthropic:
    def test_all_models_available(self) -> None:
        seen: list[httpx2.Request] = []

        def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(request)
            model_id = request.url.path.rsplit("/", 1)[-1]
            return httpx2.Response(200, json=_model_json(model_id))

        results = secrets_check.check_anthropic_key(
            _anthropic_factory(handler), DEFAULT_MODELS.values()
        )
        assert all(r.ok for r in results)
        assert [r.name for r in results] == [
            f"Anthropic API key: model {m}" for m in DEFAULT_MODELS.values()
        ]
        assert results[0].detail == "available (Display claude-haiku-5-5)"
        assert [r.method for r in seen] == ["GET"] * 3
        assert seen[0].url.path == "/v1/models/claude-haiku-5-5"
        assert seen[0].headers["authorization"] == f"Bearer {ANTHROPIC_KEY}"

    def test_unknown_model_and_no_access(self) -> None:
        def handler(request: httpx2.Request) -> httpx2.Response:
            model_id = request.url.path.rsplit("/", 1)[-1]
            if model_id == "missing":
                return _error(404, "not_found_error")
            if model_id == "forbidden":
                return _error(403, "permission_error")
            if model_id == "broken":
                return _error(529, "overloaded_error")
            return httpx2.Response(200, json=_model_json(model_id))

        results = secrets_check.check_anthropic_key(
            _anthropic_factory(handler), ["ok", "missing", "forbidden", "broken"]
        )
        assert [(r.ok, r.detail) for r in results] == [
            (True, "available (Display ok)"),
            (False, "model ID not found"),
            (False, "key has no access to this model"),
            (False, "API status 529"),
        ]

    def test_bad_key_stops_after_first_call(self) -> None:
        calls: list[httpx2.Request] = []

        def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            return _error(401, "authentication_error")

        results = secrets_check.check_anthropic_key(_anthropic_factory(handler), ["a", "b"])
        assert results == [
            CheckResult("Anthropic API key", ok=False, detail="Anthropic rejected the key (401)")
        ]
        assert len(calls) == 1

    def test_network_failure(self) -> None:
        def handler(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("down", request=request)

        results = secrets_check.check_anthropic_key(_anthropic_factory(handler), ["a"])
        assert results == [
            CheckResult("Anthropic API key", ok=False, detail="could not reach the Anthropic API")
        ]


def test_missing_anthropic_key() -> None:
    results = secrets_check.check_anthropic_key(
        _anthropic_factory(lambda _r: pytest.fail("no request expected")), ["a"]
    )
    assert len(results) == 1
    assert not results[0].ok
    assert "is not set" in results[0].detail


def test_default_client_settings() -> None:
    client = secrets_check.default_anthropic_client(ANTHROPIC_KEY)
    assert client.api_key == ANTHROPIC_KEY
    assert client.max_retries == 1


@pytest.mark.usefixtures("stored_tokens")
def test_run_all_checks_every_owner_and_model() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "api.github.com":
            return httpx2.Response(200, json={"login": "owner"})
        return httpx2.Response(200, json=_model_json(request.url.path.rsplit("/", 1)[-1]))

    results = secrets_check.run_all(
        ["owner"], http=_http(handler), anthropic_factory=_anthropic_factory(handler)
    )
    assert [r.name for r in results] == [
        "GitHub read-only token for owner",
        "GitHub write token (post reviews) for owner",
        *(f"Anthropic API key: model {m}" for m in DEFAULT_MODELS.values()),
    ]
    assert all(r.ok for r in results)


def test_run_all_creates_and_closes_its_own_http_client(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[httpx2.Client] = []
    real_client = httpx2.Client

    def fake_client(**_kwargs: object) -> httpx2.Client:
        client = real_client(transport=httpx2.MockTransport(lambda _r: httpx2.Response(200)))
        created.append(client)
        return client

    monkeypatch.setattr(httpx2, "Client", fake_client)
    results = secrets_check.run_all(
        [], anthropic_factory=_anthropic_factory(lambda _r: pytest.fail("no key stored"))
    )
    assert len(created) == 1
    assert created[0].is_closed
    assert [r.ok for r in results] == [False]


class TestGitHubCli:
    @pytest.fixture(autouse=True)
    def _gh(self, monkeypatch: pytest.MonkeyPatch) -> None:
        use_fake_gh(monkeypatch)

    def _ok(self, scopes: str) -> Handler:
        def handler(request: httpx2.Request) -> httpx2.Response:
            assert request.headers["Authorization"] == f"Bearer {GH_TOKEN_PERSONAL}"
            return httpx2.Response(
                200, json={"login": "Personal"}, headers={"x-oauth-scopes": scopes}
            )

        return handler

    def test_read_through_gh_reports_account_and_scopes(self) -> None:
        secrets.link_github_cli("acme", "personal", post=False)
        result = secrets_check.check_github_token(
            SecretRef(SecretKind.GITHUB_READ, "acme"), _http(self._ok("gist, read:org, repo"))
        )
        assert result == CheckResult(
            "GitHub read-only token for acme (GitHub CLI: personal)",
            ok=True,
            detail="authenticates as Personal; no expiry date; scopes: gist, read:org, repo",
        )

    def test_missing_repo_scope_is_explained(self) -> None:
        secrets.link_github_cli("acme", "personal", post=True)
        result = secrets_check.check_github_token(
            SecretRef(SecretKind.GITHUB_WRITE, "acme"), _http(self._ok("gist"))
        )
        assert result.ok
        assert "gh auth refresh --scopes repo" in result.detail

    def test_posting_off_is_not_a_failure_and_makes_no_call(self) -> None:
        secrets.link_github_cli("acme", "personal", post=False)

        def handler(_request: httpx2.Request) -> httpx2.Response:
            raise AssertionError("no call expected")

        result = secrets_check.check_github_token(
            SecretRef(SecretKind.GITHUB_WRITE, "acme"), _http(handler)
        )
        assert result == CheckResult(
            "GitHub write token (post reviews) for acme",
            ok=True,
            detail="posting through the GitHub CLI is off",
        )

    def test_gh_without_the_login(self) -> None:
        secrets.link_github_cli("acme", "stranger", post=False)
        result = secrets_check.check_github_token(
            SecretRef(SecretKind.GITHUB_READ, "acme"), _http(self._ok("repo"))
        )
        assert not result.ok
        assert "gh auth login" in result.detail

    def test_unreadable_link(self, memory_keyring: MemoryKeyring) -> None:
        memory_keyring.store[("assay", "github-cli:acme")] = "{"
        result = secrets_check.check_github_token(
            SecretRef(SecretKind.GITHUB_READ, "acme"), _http(self._ok("repo"))
        )
        assert not result.ok
        assert "connect it again" in result.detail

    def test_account_owners(self) -> None:
        seen: list[str] = []

        def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(f"{request.method} {request.url.path}")
            if request.url.path == "/user":
                return httpx2.Response(200, json={"login": "Personal"})
            return httpx2.Response(200, json=[{"login": "zeta"}, {"login": "Acme"}])

        assert secrets_check.account_owners("personal", _http(handler)) == [
            "Personal",
            "Acme",
            "zeta",
        ]
        assert seen == ["GET /user", "GET /user/orgs"]
