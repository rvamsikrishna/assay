"""Secrets held in the OS credential store, through `keyring`: Windows Credential Manager on
Windows, the Keychain on macOS. They are entered with `assay secrets` or in Settings > Credentials.

Secrets are never written to the database, config files or logs.

GitHub tokens are stored per owner, because a fine-grained token covers exactly one user or
organisation. The write token is reachable only through `get_github_write_token`, and a test
restricts which modules may call it, so "nothing is posted without my action" rests on token
permissions and not only on a config flag.

An owner can instead be linked to an account of the user's GitHub CLI (`assay.github_cli`):
its token is then read from gh when needed and never stored here. A stored token still wins for
its role; the link covers the roles without one (reading always, posting only when allowed).
A gh token can write, so for those owners the read-only side rests on the read client refusing
writes (`GitHubRest(writable=False)`) rather than on token permissions.
"""

from __future__ import annotations

import contextlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

import keyring
import keyring.errors

from assay.github_cli import GitHubCli, GitHubCliError

SERVICE = "assay"
# The app was called prwb before; values stored under that name are copied over when first read.
LEGACY_SERVICE = "prwb"
_OWNERS_INDEX_KEY = "_index:github-owners"
_CLI_LINK_PREFIX = "github-cli:"

# GitHub logins: alphanumeric or single hyphens, no leading/trailing hyphen, at most 39 chars.
_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")
_FINE_GRAINED_PREFIX = "github_pat_"
_CLASSIC_PREFIX = "ghp_"
_ANTHROPIC_PREFIX = "sk-ant-"


class SecretKind(StrEnum):
    GITHUB_READ = "github-read"
    GITHUB_WRITE = "github-write"
    ANTHROPIC = "anthropic"

    @property
    def is_github(self) -> bool:
        return self in (SecretKind.GITHUB_READ, SecretKind.GITHUB_WRITE)

    @property
    def label(self) -> str:
        return _LABELS[self]


_LABELS = {
    SecretKind.GITHUB_READ: "GitHub read-only token",
    SecretKind.GITHUB_WRITE: "GitHub write token (post reviews)",
    SecretKind.ANTHROPIC: "Anthropic API key",
}


class SecretError(Exception):
    """Base class for secret handling errors."""


class SecretFormatError(SecretError, ValueError):
    """The value cannot be the kind of secret it claims to be."""


class SecretMissingError(SecretError, LookupError):
    """No value is stored for the requested secret."""


@dataclass(frozen=True)
class GitHubCliLink:
    """An owner whose GitHub access comes from an account of the user's GitHub CLI."""

    account: str
    # Whether posting may use the gh token too, when no write token is stored.
    post: bool


# The user's gh; tests replace it.
github_cli = GitHubCli()


@dataclass(frozen=True)
class SecretRef:
    kind: SecretKind
    owner: str | None = None

    def __post_init__(self) -> None:
        if self.kind.is_github:
            if self.owner is None or not _OWNER_RE.fullmatch(self.owner):
                raise ValueError(
                    f"{self.kind.label} needs a valid GitHub owner, got {self.owner!r}"
                )
            # GitHub logins are case-insensitive; store one spelling.
            object.__setattr__(self, "owner", self.owner.lower())
        elif self.owner is not None:
            raise ValueError(f"{self.kind.label} is not per-owner")

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.owner}" if self.owner else str(self.kind)

    def describe(self) -> str:
        return f"{self.kind.label} for {self.owner}" if self.owner else self.kind.label


def validate(kind: SecretKind, value: str) -> tuple[str, list[str]]:
    """Return the cleaned value and any warnings, or raise `SecretFormatError`."""
    cleaned = value.strip()
    if not cleaned:
        raise SecretFormatError("value is empty")
    if any(ch.isspace() for ch in cleaned):
        raise SecretFormatError("value contains whitespace; was more than one line pasted?")

    warnings: list[str] = []
    if kind.is_github:
        if cleaned.startswith(_CLASSIC_PREFIX):
            warnings.append(
                "This is a classic token. Classic tokens cannot be limited to read-only access, "
                "so the no-posting guarantee then rests on code alone. Prefer a fine-grained "
                "token (github_pat_...)."
            )
        elif not cleaned.startswith(_FINE_GRAINED_PREFIX):
            raise SecretFormatError(
                "expected a personal access token starting with 'github_pat_' (fine-grained) "
                "or 'ghp_' (classic)"
            )
    elif not cleaned.startswith(_ANTHROPIC_PREFIX):
        raise SecretFormatError("expected an Anthropic API key starting with 'sk-ant-'")
    return cleaned, warnings


def mask(value: str) -> str:
    """Show enough of a secret to recognise it, and no more."""
    if len(value) <= 12:
        return "****"
    prefix = next(
        (
            p
            for p in (_FINE_GRAINED_PREFIX, _CLASSIC_PREFIX, _ANTHROPIC_PREFIX)
            if value.startswith(p)
        ),
        "",
    )
    return f"{prefix}****{value[-4:]}"


def set_secret(ref: SecretRef, value: str) -> list[str]:
    """Validate and store a secret. Returns warnings for the user."""
    cleaned, warnings = validate(ref.kind, value)
    if ref.kind.is_github and ref.owner is not None:
        other_kind = (
            SecretKind.GITHUB_WRITE
            if ref.kind is SecretKind.GITHUB_READ
            else SecretKind.GITHUB_READ
        )
        if _load(SecretRef(other_kind, ref.owner)) == cleaned:
            raise SecretFormatError(
                "the read and write tokens must be different tokens; using one token for both "
                "removes the guarantee that analysis cannot post"
            )
    keyring.set_password(SERVICE, ref.key, cleaned)
    if ref.owner:
        _add_owner(ref.owner)
    return warnings


def delete_secret(ref: SecretRef) -> bool:
    """Delete a secret. Returns False when nothing was stored."""
    deleted = False
    for service in (SERVICE, LEGACY_SERVICE):
        with contextlib.suppress(keyring.errors.PasswordDeleteError):
            keyring.delete_password(service, ref.key)
            deleted = True
    if not deleted:
        return False
    if ref.owner:
        _drop_owner_if_unused(ref.owner)
    return True


def link_github_cli(owner: str, account: str, *, post: bool) -> None:
    """Take `owner`'s GitHub access from gh's login for `account`."""
    key = _owner(owner)
    # Kept as spelled, to show as gh shows it; gh matches account names in any case.
    _owner(account, what="GitHub CLI account")
    login = account
    keyring.set_password(
        SERVICE, f"{_CLI_LINK_PREFIX}{key}", json.dumps({"account": login, "post": post})
    )
    _add_owner(key)


def unlink_github_cli(owner: str) -> bool:
    """Stop using gh for `owner`. Returns False when it was not linked."""
    key = _owner(owner)
    try:
        keyring.delete_password(SERVICE, f"{_CLI_LINK_PREFIX}{key}")
    except keyring.errors.PasswordDeleteError:
        return False
    _drop_owner_if_unused(key)
    return True


def github_cli_link(owner: str) -> GitHubCliLink | None:
    raw = keyring.get_password(SERVICE, f"{_CLI_LINK_PREFIX}{_owner(owner)}")
    if raw is None:
        return None
    try:
        data = json.loads(raw)
        return GitHubCliLink(account=str(data["account"]), post=bool(data["post"]))
    except (ValueError, KeyError, TypeError) as exc:
        raise SecretError(
            f"the GitHub CLI link for {owner} is unreadable; connect it again"
        ) from exc


def is_set(ref: SecretRef) -> bool:
    return _load(ref) is not None


def masked_value(ref: SecretRef) -> str | None:
    value = _load(ref)
    return mask(value) if value is not None else None


def github_owners() -> list[str]:
    """Owners with a GitHub token stored or a GitHub CLI link."""
    raw = _get(_OWNERS_INDEX_KEY) or ""
    return sorted({o for o in raw.split(",") if o})


def github_source(ref: SecretRef) -> Literal["token", "github-cli"] | None:
    """Where a GitHub role's credential comes from, by the same rules as the token getters."""
    if not ref.kind.is_github or ref.owner is None:
        raise ValueError(f"not a GitHub token reference: {ref}")
    if _load(ref) is not None:
        return "token"
    link = github_cli_link(ref.owner)
    if link is not None and (ref.kind is SecretKind.GITHUB_READ or link.post):
        return "github-cli"
    return None


def github_cli_token(account: str) -> str:
    """An account's gh token, for read-only lookups (its orgs, a check). Never for posting."""
    return _cli_token(_owner(account, what="GitHub CLI account"))


def get_github_read_token(owner: str) -> str:
    ref = SecretRef(SecretKind.GITHUB_READ, owner)
    stored = _load(ref)
    if stored is not None:
        return stored
    link = github_cli_link(owner)
    if link is None:
        return _require(ref)
    return _cli_token(link.account)


def get_anthropic_api_key() -> str:
    return _require(SecretRef(SecretKind.ANTHROPIC))


def get_github_write_token(owner: str) -> str:
    """The only way to read a write token. Callers are restricted by a test; see module doc."""
    ref = SecretRef(SecretKind.GITHUB_WRITE, owner)
    stored = _load(ref)
    if stored is not None:
        return stored
    link = github_cli_link(owner)
    if link is None:
        return _require(ref)
    if not link.post:
        raise SecretMissingError(
            f"Posting through the GitHub CLI is off for {ref.owner}. Turn it on in "
            "Settings > Credentials, or add a write token."
        )
    return _cli_token(link.account)


def store_name() -> str:
    """The credential store keyring uses here, in words."""
    backend = keyring.get_keyring()
    module = type(backend).__module__
    for part, name in (
        ("Windows", "Windows Credential Manager"),
        ("macOS", "macOS Keychain"),
        ("SecretService", "Secret Service (GNOME Keyring or KWallet)"),
        ("kwallet", "KWallet"),
    ):
        if part in module:
            return name
    return type(backend).__name__


def _require(ref: SecretRef) -> str:
    value = _load(ref)
    if value is None:
        hint = f" --owner {ref.owner}" if ref.owner else ""
        raise SecretMissingError(
            f"{ref.describe()} is not set. Add it in Settings > Credentials, or run: "
            f"uv run assay secrets set {ref.kind}{hint}"
        )
    return value


def _cli_token(account: str) -> str:
    try:
        return github_cli.token(account)
    except GitHubCliError as exc:
        raise SecretMissingError(str(exc)) from exc


def _owner(name: str, what: str = "GitHub owner") -> str:
    if not _OWNER_RE.fullmatch(name):
        raise ValueError(f"needs a valid {what}, got {name!r}")
    return name.lower()


def _load(ref: SecretRef) -> str | None:
    return _get(ref.key)


def _get(key: str) -> str | None:
    value = keyring.get_password(SERVICE, key)
    if value is None:
        value = keyring.get_password(LEGACY_SERVICE, key)
        if value is not None:
            keyring.set_password(SERVICE, key, value)
    return value


def _add_owner(owner: str) -> None:
    owners = set(github_owners()) | {owner}
    keyring.set_password(SERVICE, _OWNERS_INDEX_KEY, ",".join(sorted(owners)))


def _drop_owner_if_unused(owner: str) -> None:
    """Take the owner off the index once it has neither a stored token nor a gh link."""
    if any(
        _load(SecretRef(kind, owner)) for kind in (SecretKind.GITHUB_READ, SecretKind.GITHUB_WRITE)
    ):
        return
    if keyring.get_password(SERVICE, f"{_CLI_LINK_PREFIX}{owner}") is not None:
        return
    _remove_owner(owner)


def _remove_owner(owner: str) -> None:
    owners = set(github_owners()) - {owner}
    if owners:
        keyring.set_password(SERVICE, _OWNERS_INDEX_KEY, ",".join(sorted(owners)))
    else:
        for service in (SERVICE, LEGACY_SERVICE):
            with contextlib.suppress(keyring.errors.PasswordDeleteError):
                keyring.delete_password(service, _OWNERS_INDEX_KEY)
