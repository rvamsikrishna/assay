from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from assay import config, secrets
from assay.config import (
    LegacyDataError,
    Settings,
    adopt_legacy_data_dir,
    default_data_dir,
    default_static_dir,
)
from assay.github.posting import default_writer
from assay.llm.gateway import LlmError, LlmRequest, SystemBlock
from assay.logging_setup import RedactingFilter, configure_logging
from assay.secrets import SecretKind, SecretMissingError, SecretRef
from assay.services import (
    ChangeFeed,
    build_services,
    default_git_env,
    default_github,
    default_remote_url,
)
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from tests.conftest import ANTHROPIC_KEY, READ_TOKEN, WRITE_TOKEN

GH_TOKEN = "ghp_" + "A1b2C3d4E5" * 4


class TestConfig:
    def test_data_dir_override(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.setenv("ASSAY_DATA_DIR", str(tmp_path))
        assert default_data_dir() == tmp_path

    def test_data_dir_windows(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.delenv("ASSAY_DATA_DIR", raising=False)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        assert default_data_dir() == tmp_path / "assay"

    def test_data_dir_macos(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ASSAY_DATA_DIR", raising=False)
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        monkeypatch.setattr(sys, "platform", "darwin")
        expected = Path.home() / "Library" / "Application Support" / "assay"
        assert default_data_dir() == expected

    def test_data_dir_linux(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        monkeypatch.delenv("ASSAY_DATA_DIR", raising=False)
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        assert default_data_dir() == Path.home() / ".local" / "share" / "assay"
        monkeypatch.setenv("XDG_DATA_HOME", "relative/ignored")
        assert default_data_dir() == Path.home() / ".local" / "share" / "assay"
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
        assert default_data_dir() == tmp_path / "assay"

    def test_static_dir_is_repo_frontend(self) -> None:
        assert default_static_dir().parts[-2:] == ("frontend", "dist")
        assert (default_static_dir().parent.parent / "pyproject.toml").is_file()

    def test_static_dir_of_an_installed_wheel(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Installed, the package sits in site-packages with no pyproject.toml two levels up.
        package = tmp_path / "lib" / "site-packages" / "assay"
        package.mkdir(parents=True)
        monkeypatch.setattr(config, "__file__", str(package / "config.py"))
        assert default_static_dir() == package / "frontend_dist"


class TestLegacyDataFolder:
    """The app was called prwb; its data folder moves to the new name on the first start."""

    @pytest.fixture
    def base(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        return tmp_path

    def test_moves_the_folder_and_database_files(self, base: Path) -> None:
        old = base / "prwb"
        (old / "mirrors").mkdir(parents=True)
        for name in ("prwb.sqlite3", "prwb.sqlite3-wal", "prwb.before-migration.sqlite3"):
            (old / name).write_text(name)

        assert adopt_legacy_data_dir() == base / "assay"

        new = base / "assay"
        assert not old.exists()
        assert (new / "mirrors").is_dir()
        assert (new / "assay.sqlite3").read_text() == "prwb.sqlite3"
        assert (new / "assay.sqlite3-wal").read_text() == "prwb.sqlite3-wal"
        assert (new / "assay.before-migration.sqlite3").is_file()
        assert Settings().db_path == new / "assay.sqlite3"
        assert adopt_legacy_data_dir() is None

    def test_finishes_a_half_done_move(self, base: Path) -> None:
        new = base / "assay"
        new.mkdir()
        (new / "prwb.sqlite3").write_text("db")
        assert adopt_legacy_data_dir() == new
        assert (new / "assay.sqlite3").read_text() == "db"

    def test_leaves_an_existing_database_alone(self, base: Path) -> None:
        (base / "prwb").mkdir()
        new = base / "assay"
        new.mkdir()
        (new / "assay.sqlite3").write_text("current")
        (new / "prwb.sqlite3").write_text("stale")
        assert adopt_legacy_data_dir() is None
        assert (base / "prwb").is_dir()
        assert (new / "assay.sqlite3").read_text() == "current"

    def test_nothing_to_move(self, base: Path) -> None:
        assert adopt_legacy_data_dir() is None
        assert not (base / "assay").exists()

    def test_explicit_data_folder_is_never_touched(
        self, base: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (base / "prwb").mkdir()
        monkeypatch.setenv("ASSAY_DATA_DIR", str(base / "elsewhere"))
        assert adopt_legacy_data_dir() is None
        assert (base / "prwb").is_dir()

    def test_a_failed_move_says_what_to_do(
        self, base: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (base / "prwb").mkdir()

        def locked(*_args: object) -> Path:
            raise PermissionError("in use")

        monkeypatch.setattr(Path, "rename", locked)
        with pytest.raises(LegacyDataError, match="Stop any running `prwb serve`"):
            adopt_legacy_data_dir()


class TestServices:
    def test_build_services_starts_without_keys(self, tmp_path: Path) -> None:
        services = build_services(Settings(data_dir=tmp_path / "data"))
        assert (tmp_path / "data" / "assay.sqlite3").is_file()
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

    def test_closing_the_change_feed_wakes_waiters_at_once(self) -> None:
        feed = ChangeFeed()
        woke: list[int] = []
        waiter = threading.Thread(target=lambda: woke.append(feed.wait_for_change(0, timeout=30)))
        waiter.start()
        feed.close()
        waiter.join(timeout=5)
        assert not waiter.is_alive()
        assert woke == [0]
        assert feed.closed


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
            logging.getLogger("assay.test").warning("leak %s", GH_TOKEN)
            for handler in root.handlers:
                handler.flush()
            text = (tmp_path / "logs" / "assay.log").read_text(encoding="utf-8")
            assert "leak [REDACTED GitHub token]" in text
            assert GH_TOKEN not in text
            # Each request is not logged: the page polls and streams.
            assert logging.getLogger("uvicorn.access").level == logging.WARNING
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
        assert client.get("/api/session", headers={"x-assay-token": "t"}).status_code == 200
        assert calls == ["start"]
    assert calls == ["start", "stop"]
