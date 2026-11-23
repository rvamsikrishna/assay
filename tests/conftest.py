from __future__ import annotations

import subprocess
from collections.abc import Iterator
from typing import Any

import keyring
import keyring.errors
import pytest
from keyring.backend import KeyringBackend

from assay import secrets
from assay.github_cli import GitHubCli


class MemoryKeyring(KeyringBackend):
    """In-memory stand-in, so tests never touch the real Windows Credential Manager."""

    priority = 1

    def __init__(self) -> None:
        super().__init__()  # type: ignore[no-untyped-call]
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.store.pop((service, username), None) is None:
            raise keyring.errors.PasswordDeleteError("not found")


@pytest.fixture(autouse=True)
def _isolated_data_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Never let a test find (or move) the real data folder under LOCALAPPDATA."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path_factory.mktemp("localappdata")))
    monkeypatch.delenv("ASSAY_DATA_DIR", raising=False)


@pytest.fixture(autouse=True)
def memory_keyring() -> Iterator[MemoryKeyring]:
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    try:
        yield backend
    finally:
        keyring.set_keyring(previous)


def _no_real_gh(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
    raise AssertionError("a test reached the real GitHub CLI; replace secrets.github_cli")


@pytest.fixture(autouse=True)
def _isolated_github_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never let a test read a token from the user's real gh logins."""
    monkeypatch.setattr(secrets, "github_cli", GitHubCli(run=_no_real_gh))


READ_TOKEN = "github_pat_11AAAAAAA0readreadreadreadread1234"
WRITE_TOKEN = "github_pat_11BBBBBBB0writewritewritewrite5678"
CLASSIC_TOKEN = "ghp_classicclassicclassicclassic9999"
ANTHROPIC_KEY = "sk-ant-api03-keykeykeykeykeykeykey4321"
