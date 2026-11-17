from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from prwb import secrets
from prwb.config import Settings, default_data_dir, default_static_dir
from prwb.github.posting import default_writer
from prwb.llm.gateway import LlmError, LlmRequest, SystemBlock
from prwb.logging_setup import RedactingFilter, configure_logging
from prwb.secrets import SecretKind, SecretMissingError, SecretRef
from prwb.services import (
    ChangeFeed,
    build_services,
    default_git_env,
    default_github,
    default_remote_url,
)
from prwb.web.app import create_app
from prwb.web.security import SecurityConfig
from tests.conftest import ANTHROPIC_KEY, READ_TOKEN, WRITE_TOKEN

GH_TOKEN = "ghp_" + "A1b2C3d4E5" * 4


class TestConfig:
    def test_data_dir_override(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("PRWB_DATA_DIR", str(tmp_path))
        assert default_data_dir() == tmp_path

    def test_data_dir_defaults(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.delenv("PRWB_DATA_DIR", raising=False)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        assert default_data_dir() == tmp_path / "prwb"
        monkeypatch.delenv("LOCALAPPDATA")
        assert default_data_dir() == Path.home() / ".local" / "share" / "prwb"

    def test_static_dir_is_repo_frontend(self) -> None:
        assert default_static_dir().parts[-2:] == ("frontend", "dist")
        assert (default_static_dir().parent.parent / "pyproject.toml").is_file()


class TestServices:
    def test_build_services_starts_without_keys(self, tmp_path: Path) -> None:
        services = build_services(Settings(data_dir=tmp_path / "data"))
        assert (tmp_path / "data" / "prwb.sqlite3").is_file()
        assert (
            services.mirror_path("Acme", "Shop")
            == tmp_path / "data" / "mirrors" / "acme" / "shop.git"
        )
        request = LlmRequest("t", "claude-haiku-5-5", [SystemBlock("x")], "y", {"type": "object"})
        with pytest.raises(LlmError, match="Anthropic API key is not set"):
            services.llm.complete_json(request)

    def test_default_factories_use_the_right_tokens(self) -> None:
        secrets.set_secret(SecretRef(SecretKind.GITHUB_READ, "o"), READ_TOKEN)
        secrets.set_secret(SecretRef(SecretKind.GITHUB_WRITE, "o"), WRITE_TOKEN)
        secrets.set_secret(SecretRef(SecretKind.ANTHROPIC), ANTHROPIC_KEY)
        with default_github("o") as reader:
            assert reader._headers()["Authorization"] == f"Bearer {READ_TOKEN}"
        with default_writer("o") as writer:
            assert writer._headers()["Authorization"] == f"Bearer {WRITE_TOKEN}"
        env = default_git_env("o")
        assert READ_TOKEN not in "".join(env.values())
        assert default_remote_url("o", "r") == "https://github.com/o/r.git"

    def test_missing_tokens(self) -> None:
        with pytest.raises(SecretMissingError):
            default_github("nobody")
        with pytest.raises(SecretMissingError):
            default_writer("nobody")

    def test_change_feed(self) -> None:
        feed = ChangeFeed()
        assert feed.wait_for_change(0, timeout=0.01) == 0
        feed.bump()
        assert feed.wait_for_change(0, timeout=0.01) == 1
        assert feed.version == 1


class TestLogging:
    def test_filter_masks_message_args_and_tracebacks(self) -> None:
        error = RuntimeError(f"failed with {GH_TOKEN}")
        record = logging.LogRecord(
            "x", logging.ERROR, __file__, 1, "token %s", (GH_TOKEN,), (RuntimeError, error, None)
        )
        RedactingFilter().filter(record)
        assert GH_TOKEN not in record.getMessage()
        assert record.exc_text is not None
        assert GH_TOKEN not in record.exc_text

    def test_git_auth_header_is_redacted(self) -> None:
        record = logging.LogRecord(
            "x", logging.INFO, __file__, 1, "AUTHORIZATION: basic abc==", None, None
        )
        RedactingFilter().filter(record)
        assert record.getMessage() == "AUTHORIZATION: basic [redacted]"

    def test_session_token_in_access_log_is_redacted(self) -> None:
        record = logging.LogRecord(
            "uvicorn.access",
            logging.INFO,
            __file__,
            1,
            '%s - "%s %s HTTP/%s" %d',
            ("127.0.0.1:1", "GET", "/api/events?token=SeCrEt123&since=4", "1.1", 200),
            None,
        )
        RedactingFilter().filter(record)
        assert "SeCrEt123" not in record.getMessage()
        assert "/api/events?token=[redacted]&since=4" in record.getMessage()

    def test_configure_writes_redacted_file(self, tmp_path: Path) -> None:
        root = logging.getLogger()
        saved = list(root.handlers), root.level
        try:
            configure_logging(tmp_path / "logs")
            logging.getLogger("prwb.test").warning("leak %s", GH_TOKEN)
            for handler in root.handlers:
                handler.flush()
            text = (tmp_path / "logs" / "prwb.log").read_text(encoding="utf-8")
            assert "leak [REDACTED GitHub token]" in text
            assert GH_TOKEN not in text
        finally:
            for handler in list(root.handlers):
                handler.close()
                root.removeHandler(handler)
            for handler in saved[0]:
                root.addHandler(handler)
            root.setLevel(saved[1])


def test_lifespan_hooks_run(tmp_path: Path) -> None:
    services = build_services(Settings(data_dir=tmp_path / "data"))
    calls: list[str] = []
    app = create_app(
        services,
        SecurityConfig("t", frozenset({"testserver"}), frozenset()),
        lifespan_hooks=(lambda: calls.append("start"), lambda: calls.append("stop")),
    )
    with TestClient(app) as client:
        assert client.get("/api/session", headers={"x-prwb-token": "t"}).status_code == 200
        assert calls == ["start"]
    assert calls == ["start", "stop"]
