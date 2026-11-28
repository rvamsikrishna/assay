"""Settings > Credentials: the secrets in the OS credential store, entered and checked in the UI.

Write-only. A stored value never comes back to the browser, only a masked hint
("github_pat_****9f2c"), so a page or a screenshot cannot read it out. Values stay in the OS
store (assay.secrets); the database never sees them.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

import anthropic
import httpx2
import keyring.errors
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from assay import secrets, secrets_check
from assay.app_settings import MODEL_ROLES
from assay.github.rest import GitHubError
from assay.github_cli import GitHubCliError
from assay.secrets import SecretError, SecretFormatError, SecretKind, SecretRef
from assay.web.api import ServicesDep

router = APIRouter(prefix="/api/secrets")

Kind = Literal["github-read", "github-write", "anthropic"]


def _default_http_client() -> httpx2.Client:
    return httpx2.Client(timeout=20.0)


# The clients the checks use; tests replace them.
http_client: Callable[[], httpx2.Client] = _default_http_client
anthropic_client: Callable[[str], anthropic.Anthropic] = secrets_check.default_anthropic_client


class SecretBody(BaseModel):
    owner: str | None = None
    # Long enough for any real token; a paste of a whole file is refused.
    value: str = Field(min_length=1, max_length=1000)


class SecretTarget(BaseModel):
    owner: str | None = None


class CliLinkBody(BaseModel):
    owner: str
    account: str
    # Whether posting may use the gh token when no write token is stored.
    post: bool


def _ref(kind: Kind, owner: str | None) -> SecretRef:
    try:
        return SecretRef(SecretKind(kind), owner)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _store_error(exc: keyring.errors.KeyringError) -> HTTPException:
    return HTTPException(503, f"the OS credential store failed: {exc}")


def _owner_view(owner: str) -> dict[str, Any]:
    link = secrets.github_cli_link(owner)
    return {
        "owner": owner,
        "read": secrets.masked_value(SecretRef(SecretKind.GITHUB_READ, owner)),
        "write": secrets.masked_value(SecretRef(SecretKind.GITHUB_WRITE, owner)),
        "cli": {"account": link.account, "post": link.post} if link is not None else None,
    }


@router.get("")
def list_secrets() -> dict[str, Any]:
    """What is stored, masked: each GitHub owner's tokens or GitHub CLI link, the Anthropic key."""
    try:
        github = [_owner_view(owner) for owner in secrets.github_owners()]
        anthropic = secrets.masked_value(SecretRef(SecretKind.ANTHROPIC))
    except keyring.errors.KeyringError as exc:
        raise _store_error(exc) from exc
    except SecretError as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"store": secrets.store_name(), "github": github, "anthropic": anthropic}


@router.get("/github-cli")
def github_cli_status() -> dict[str, Any]:
    """Whether gh can be used (installed, new enough), and its github.com accounts. No tokens."""
    cli = secrets.github_cli
    try:
        version = cli.version()
        accounts = cli.accounts()
    except GitHubCliError as exc:
        return {"available": False, "version": None, "accounts": [], "error": str(exc)}
    return {
        "available": True,
        "version": ".".join(map(str, version)) if version else None,
        "accounts": [
            {"login": a.login, "active": a.active, "ok": a.ok, "scopes": list(a.scopes)}
            for a in accounts
        ],
        "error": None,
    }


@router.get("/github-cli/{account}/owners")
def github_cli_owners(account: str) -> dict[str, Any]:
    """The owners an account can link: its own login and its organisations."""
    try:
        with http_client() as http:
            owners = secrets_check.account_owners(account, http)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except SecretError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (GitHubError, httpx2.HTTPError) as exc:
        raise HTTPException(502, f"GitHub could not list the account's owners: {exc}") from exc
    return {"owners": owners}


@router.put("/github-cli")
def link_github_cli(body: CliLinkBody) -> dict[str, Any]:
    """Link an owner to a gh account, once gh has shown it holds a login for that account."""
    try:
        secrets.github_cli_token(body.account)
        secrets.link_github_cli(body.owner, body.account, post=body.post)
        return _owner_view(body.owner.lower())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except SecretError as exc:
        raise HTTPException(409, str(exc)) from exc
    except keyring.errors.KeyringError as exc:
        raise _store_error(exc) from exc


@router.delete("/github-cli")
def unlink_github_cli(owner: str) -> dict[str, Any]:
    try:
        return {"deleted": secrets.unlink_github_cli(owner)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except keyring.errors.KeyringError as exc:
        raise _store_error(exc) from exc


@router.put("/{kind}")
def save_secret(kind: Kind, body: SecretBody) -> dict[str, Any]:
    ref = _ref(kind, body.owner)
    try:
        warnings = secrets.set_secret(ref, body.value)
    except SecretFormatError as exc:
        raise HTTPException(422, str(exc)) from exc
    except keyring.errors.KeyringError as exc:
        raise _store_error(exc) from exc
    return {"masked": secrets.masked_value(ref), "warnings": warnings}


@router.delete("/{kind}")
def remove_secret(kind: Kind, owner: str | None = None) -> dict[str, Any]:
    ref = _ref(kind, owner)
    try:
        return {"deleted": secrets.delete_secret(ref)}
    except keyring.errors.KeyringError as exc:
        raise _store_error(exc) from exc


@router.post("/{kind}/check")
def check_secret(kind: Kind, body: SecretTarget, services: ServicesDep) -> dict[str, Any]:
    """Read-only calls that show whether a stored secret works (as `assay secrets check`)."""
    ref = _ref(kind, body.owner)
    if ref.kind.is_github:
        with http_client() as http:
            results = [secrets_check.check_github_token(ref, http)]
    else:
        models = list(dict.fromkeys(filter(None, (services.model(r) for r in MODEL_ROLES))))
        results = secrets_check.check_anthropic_key(anthropic_client, models)
    return {
        "ok": all(r.ok for r in results),
        "results": [{"name": r.name, "ok": r.ok, "detail": r.detail} for r in results],
    }
