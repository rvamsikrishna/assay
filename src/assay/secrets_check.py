"""Live checks that stored secrets work. Read-only calls only; nothing here costs tokens.

This is the second of the two modules allowed to read the GitHub write token (the other is the
post-review handler). It sends the token only to `GET /user`, which cannot change anything.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

import anthropic
import httpx2

from assay import secrets
from assay.config import DEFAULT_MODELS, GITHUB_API_URL, GITHUB_API_VERSION
from assay.github.rest import GitHubRest
from assay.secrets import SecretError, SecretKind, SecretMissingError, SecretRef

_TIMEOUT_SECONDS = 20.0


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str


def check_github_token(ref: SecretRef, http: httpx2.Client) -> CheckResult:
    """Confirm the token authenticates, and report whose it is and when it expires.

    For an owner linked to the GitHub CLI the token comes from gh; the check also reports the
    OAuth scopes, since a gh login without `repo` cannot read private repositories.
    """
    if not ref.kind.is_github or ref.owner is None:
        raise ValueError(f"not a GitHub token reference: {ref}")
    name = ref.describe()
    try:
        source = secrets.github_source(ref)
        link = secrets.github_cli_link(ref.owner) if source != "token" else None
    except SecretError as exc:
        return CheckResult(name, ok=False, detail=str(exc))
    if source is None and link is not None:
        # Linked, with posting through gh left off: a choice, not a fault.
        return CheckResult(name, ok=True, detail="posting through the GitHub CLI is off")
    if link is not None:
        name = f"{name} (GitHub CLI: {link.account})"
    try:
        token = (
            secrets.get_github_write_token(ref.owner)
            if ref.kind is SecretKind.GITHUB_WRITE
            else secrets.get_github_read_token(ref.owner)
        )
    except SecretMissingError as exc:
        return CheckResult(name, ok=False, detail=str(exc))
    return _check_user(name, token, http, from_cli=link is not None)


def _check_user(name: str, token: str, http: httpx2.Client, *, from_cli: bool) -> CheckResult:
    """GET /user with the token: the only call a check makes, and it cannot change anything."""
    try:
        response = http.get(
            f"{GITHUB_API_URL}/user",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": GITHUB_API_VERSION,
            },
        )
    except httpx2.HTTPError as exc:
        return CheckResult(name, ok=False, detail=f"could not reach GitHub: {type(exc).__name__}")

    if response.status_code == 401:
        return CheckResult(name, ok=False, detail="GitHub rejected the token (401). Is it expired?")
    if response.status_code != 200:
        return CheckResult(
            name, ok=False, detail=f"unexpected GitHub status {response.status_code}"
        )

    login = str(response.json().get("login", "?"))
    expiry = response.headers.get("github-authentication-token-expiration")
    detail = f"authenticates as {login}; " + (f"expires {expiry}" if expiry else "no expiry date")
    # Only OAuth tokens (gh, classic) carry scopes; fine-grained tokens have permissions instead.
    scopes = response.headers.get("x-oauth-scopes")
    if scopes is not None:
        detail += f"; scopes: {scopes or 'none'}"
        if from_cli and "repo" not in {s.strip() for s in scopes.split(",")}:
            detail += (
                ". Without the repo scope private repositories cannot be read; "
                "run: gh auth refresh --scopes repo"
            )
    return CheckResult(name, ok=True, detail=detail)


def account_owners(account: str, http: httpx2.Client) -> list[str]:
    """The owners a gh account can link: its own login, then its organisations.

    Organisations need the read:org scope, which `gh auth login` asks for by default.
    Raises SecretMissingError when gh has no token for the account, GitHubError on a failed call.
    """
    token = secrets.github_cli_token(account)
    with GitHubRest(token, http=http) as rest:
        login = str(rest.get_json("/user")["login"])
        orgs = sorted(
            (str(org["login"]) for org in rest.paginate("/user/orgs", {"per_page": 100})),
            key=str.lower,
        )
    return [login, *orgs]


def check_anthropic_key(
    client_factory: Callable[[str], anthropic.Anthropic], models: Iterable[str]
) -> list[CheckResult]:
    """Confirm the key authenticates and that every configured model ID exists."""
    label = SecretKind.ANTHROPIC.label
    try:
        key = secrets.get_anthropic_api_key()
    except SecretMissingError as exc:
        return [CheckResult(label, ok=False, detail=str(exc))]

    client = client_factory(key)
    results: list[CheckResult] = []
    for model_id in models:
        name = f"{label}: model {model_id}"
        try:
            model = client.models.retrieve(model_id)
        except anthropic.AuthenticationError:
            return [CheckResult(label, ok=False, detail="Anthropic rejected the key (401)")]
        except anthropic.PermissionDeniedError:
            results.append(CheckResult(name, ok=False, detail="key has no access to this model"))
        except anthropic.NotFoundError:
            results.append(CheckResult(name, ok=False, detail="model ID not found"))
        except anthropic.APIConnectionError:
            return [CheckResult(label, ok=False, detail="could not reach the Anthropic API")]
        except anthropic.APIStatusError as exc:
            results.append(CheckResult(name, ok=False, detail=f"API status {exc.status_code}"))
        else:
            results.append(CheckResult(name, ok=True, detail=f"available ({model.display_name})"))
    return results


def default_anthropic_client(api_key: str) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=api_key, max_retries=1, timeout=_TIMEOUT_SECONDS)


def run_all(
    owners: Iterable[str],
    http: httpx2.Client | None = None,
    anthropic_factory: Callable[[str], anthropic.Anthropic] = default_anthropic_client,
) -> list[CheckResult]:
    owned_http = http is None
    client = http if http is not None else httpx2.Client(timeout=_TIMEOUT_SECONDS)
    try:
        results = [
            check_github_token(SecretRef(kind, owner), client)
            for owner in owners
            for kind in (SecretKind.GITHUB_READ, SecretKind.GITHUB_WRITE)
        ]
    finally:
        if owned_http:
            client.close()
    results.extend(check_anthropic_key(anthropic_factory, DEFAULT_MODELS.values()))
    return results
