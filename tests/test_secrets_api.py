from __future__ import annotations

from pathlib import Path

import anthropic
import httpx2
import keyring.errors
import pytest
from fastapi.testclient import TestClient

from assay import secrets
from assay.secrets import SecretKind, SecretRef
from assay.web import secrets_api
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.conftest import ANTHROPIC_KEY, READ_TOKEN, WRITE_TOKEN, MemoryKeyring
from tests.harness import Harness

TOKEN = "test-session-token"
ORIGIN = "http://testserver"
OTHER_TOKEN = "github_pat_" + "o" * 40


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    h = Harness(tmp_path)
    config = SecurityConfig(TOKEN, frozenset({"testserver"}), frozenset({ORIGIN}))
    return TestClient(
        create_app(h.services, config), headers={"x-assay-token": TOKEN, "origin": ORIGIN}
    )


def _bodies(client: TestClient) -> str:
    return client.get("/api/secrets").text


class TestList:
    def test_shows_what_is_already_stored_masked(self, client: TestClient) -> None:
        # Stored earlier (by `assay secrets setup`): the page shows them without re-entry.
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "acme"), READ_TOKEN)
        secrets.set_secret(SecretRef(SecretKind.GITHUB_WRITE, "acme"), WRITE_TOKEN)
        secrets.set_secret(SecretRef(SecretKind.ANTHROPIC), ANTHROPIC_KEY)
        body = client.get("/api/secrets").json()
        assert body["github"] == [
            {"owner": "acme", "read": secrets.mask(READ_TOKEN), "write": secrets.mask(WRITE_TOKEN)}
        ]
        assert body["anthropic"] == secrets.mask(ANTHROPIC_KEY)
        assert body["store"] == "MemoryKeyring"
        for value in (READ_TOKEN, WRITE_TOKEN, ANTHROPIC_KEY):
            assert value not in _bodies(client)

    def test_empty_store(self, client: TestClient) -> None:
        assert client.get("/api/secrets").json() == {
            "store": "MemoryKeyring",
            "github": [],
            "anthropic": None,
        }

    def test_a_failing_store_is_reported(
        self, client: TestClient, memory_keyring: MemoryKeyring, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def broken(_service: str, _key: str) -> str:
            raise keyring.errors.KeyringError("locked")

        monkeypatch.setattr(memory_keyring, "get_password", broken)
        response = client.get("/api/secrets")
        assert response.status_code == 503
        assert "credential store failed: locked" in response.json()["detail"]


class TestSave:
    def test_saves_and_returns_only_the_mask(self, client: TestClient) -> None:
        response = client.put(
            "/api/secrets/github-read", json={"owner": "Acme", "value": READ_TOKEN}
        )
        assert response.json() == {"masked": secrets.mask(READ_TOKEN), "warnings": []}
        assert READ_TOKEN not in response.text
        assert secrets.get_github_read_token("acme") == READ_TOKEN
        assert client.get("/api/secrets").json()["github"][0]["owner"] == "acme"

    def test_classic_token_is_stored_with_a_warning(self, client: TestClient) -> None:
        classic = "ghp_" + "c" * 36
        response = client.put("/api/secrets/github-read", json={"owner": "acme", "value": classic})
        assert "classic token" in response.json()["warnings"][0]

    @pytest.mark.parametrize(
        ("kind", "body", "message"),
        [
            ("github-read", {"owner": "acme", "value": "nope"}, "github_pat_"),
            ("github-read", {"value": READ_TOKEN}, "needs a valid GitHub owner"),
            ("github-read", {"owner": "-bad-", "value": READ_TOKEN}, "needs a valid GitHub owner"),
            ("anthropic", {"owner": "acme", "value": ANTHROPIC_KEY}, "not per-owner"),
            ("anthropic", {"value": "sk-other"}, "sk-ant-"),
        ],
    )
    def test_refuses_what_cannot_be_right(
        self, client: TestClient, kind: str, body: dict[str, str], message: str
    ) -> None:
        response = client.put(f"/api/secrets/{kind}", json=body)
        assert response.status_code == 422
        assert message in response.json()["detail"]

    def test_read_and_write_tokens_must_differ(self, client: TestClient) -> None:
        client.put("/api/secrets/github-read", json={"owner": "acme", "value": READ_TOKEN})
        response = client.put(
            "/api/secrets/github-write", json={"owner": "acme", "value": READ_TOKEN}
        )
        assert response.status_code == 422
        assert "must be different tokens" in response.json()["detail"]

    def test_unknown_kind_and_cross_origin_are_refused(self, client: TestClient) -> None:
        assert client.put("/api/secrets/password", json={"value": "x"}).status_code == 422
        refused = client.put(
            "/api/secrets/anthropic",
            json={"value": ANTHROPIC_KEY},
            headers={"origin": "http://evil.example"},
        )
        assert refused.status_code == 403
        assert not secrets.is_set(SecretRef(SecretKind.ANTHROPIC))


class TestRemove:
    def test_removes_one_and_forgets_an_owner_with_none_left(self, client: TestClient) -> None:
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "acme"), READ_TOKEN)
        secrets.set_secret(SecretRef(SecretKind.GITHUB_WRITE, "acme"), WRITE_TOKEN)
        assert client.delete("/api/secrets/github-write", params={"owner": "acme"}).json() == {
            "deleted": True
        }
        assert client.get("/api/secrets").json()["github"][0]["write"] is None
        client.delete("/api/secrets/github-read", params={"owner": "acme"})
        assert client.get("/api/secrets").json()["github"] == []
        assert client.delete("/api/secrets/anthropic").json() == {"deleted": False}


class TestCheck:
    def test_github_token(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        secrets.set_secret(SecretRef(SecretKind.GITHUB_WRITE, "acme"), WRITE_TOKEN)
        seen: list[str] = []

        def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(f"{request.method} {request.url.path}")
            return httpx2.Response(200, json={"login": "acme-bot"})

        monkeypatch.setattr(
            secrets_api,
            "http_client",
            lambda: httpx2.Client(transport=httpx2.MockTransport(handler)),
        )
        body = client.post("/api/secrets/github-write/check", json={"owner": "acme"}).json()
        assert body["ok"] is True
        assert "authenticates as acme-bot" in body["results"][0]["detail"]
        # The write token only ever goes to GET /user.
        assert seen == ["GET /user"]

    def test_missing_token_fails_without_a_call(self, client: TestClient) -> None:
        body = client.post("/api/secrets/github-read/check", json={"owner": "acme"}).json()
        assert body["ok"] is False
        assert "Settings > Credentials" in body["results"][0]["detail"]

    def test_anthropic_key_checks_the_models_in_use(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secrets.set_secret(SecretRef(SecretKind.ANTHROPIC), ANTHROPIC_KEY)
        asked: list[str] = []

        def handler(request: httpx2.Request) -> httpx2.Response:
            model_id = request.url.path.rsplit("/", 1)[-1]
            asked.append(model_id)
            return httpx2.Response(
                200,
                json={
                    "id": model_id,
                    "type": "model",
                    "display_name": model_id,
                    "created_at": "2026-01-01T00:00:00Z",
                },
            )

        def factory(api_key: str) -> anthropic.Anthropic:
            assert api_key == ANTHROPIC_KEY
            return anthropic.Anthropic(
                api_key=api_key, http_client=httpx2.Client(transport=httpx2.MockTransport(handler))
            )

        monkeypatch.setattr(secrets_api, "anthropic_client", factory)
        body = client.post("/api/secrets/anthropic/check", json={}).json()
        assert body["ok"] is True
        # Each model in use, once.
        assert asked
        assert len(asked) == len(set(asked))


class TestStoreName:
    @pytest.mark.parametrize(
        ("module", "expected"),
        [
            ("keyring.backends.Windows", "Windows Credential Manager"),
            ("keyring.backends.macOS", "macOS Keychain"),
            ("keyring.backends.SecretService", "Secret Service (GNOME Keyring or KWallet)"),
        ],
    )
    def test_names_the_os_store(
        self, module: str, expected: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = type("Keyring", (MemoryKeyring,), {"__module__": module})()
        monkeypatch.setattr(keyring, "get_keyring", lambda: backend)
        assert secrets.store_name() == expected
