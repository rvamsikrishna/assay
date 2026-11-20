"""Parsing of pull request references pasted by the user."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from assay.config import GITHUB_WEB_URL

_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
_REPO = r"[A-Za-z0-9._-]{1,100}"
_PATH_RE = re.compile(rf"^/({_NAME})/({_REPO})/pull/(\d{{1,9}})(?:/[A-Za-z0-9/_-]*)?/?$")
_SHORT_RE = re.compile(rf"^({_NAME})/({_REPO})#(\d{{1,9}})$")


class PrUrlError(ValueError):
    pass


@dataclass(frozen=True)
class PrRef:
    owner: str
    repo: str
    number: int

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def html_url(self) -> str:
        return f"{GITHUB_WEB_URL}/{self.owner}/{self.repo}/pull/{self.number}"

    @property
    def key(self) -> str:
        """Case-insensitive identity: GitHub owner and repo names ignore case."""
        return f"{self.owner.lower()}/{self.repo.lower()}#{self.number}"


def parse_pr_ref(text: str) -> PrRef:
    """Accept a github.com PR URL (any tab: /files, /commits...) or the short form owner/repo#12."""
    value = text.strip()
    short = _SHORT_RE.fullmatch(value)
    if short:
        return _build(short[1], short[2], short[3])

    if "://" not in value and value.startswith("github.com/"):
        value = "https://" + value
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or parts.hostname not in (
        "github.com",
        "www.github.com",
    ):
        raise PrUrlError(f"not a github.com pull request URL: {text!r}")
    if parts.port is not None or parts.username or parts.password:
        raise PrUrlError(f"unexpected URL form: {text!r}")
    match = _PATH_RE.fullmatch(parts.path)
    if not match:
        raise PrUrlError(f"not a pull request URL: {text!r}")
    return _build(match[1], match[2], match[3])


def _build(owner: str, repo: str, number: str) -> PrRef:
    if repo in (".", "..") or repo.endswith(".git"):
        raise PrUrlError(f"invalid repository name: {repo!r}")
    if owner.endswith("-") or "--" in owner:
        raise PrUrlError(f"invalid owner: {owner!r}")
    value = int(number)
    if value <= 0:
        raise PrUrlError("pull request number must be positive")
    return PrRef(owner, repo, value)
