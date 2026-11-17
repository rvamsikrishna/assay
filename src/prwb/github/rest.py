"""A small GitHub REST client: auth headers, pagination, retries and error mapping."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx2

from prwb.config import GITHUB_API_URL, GITHUB_API_VERSION

_NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')
_RETRY_STATUSES = {502, 503, 504}
_MAX_ATTEMPTS = 3
_MAX_RETRY_WAIT_SECONDS = 60.0
_TIMEOUT_SECONDS = 30.0


class GitHubError(Exception):
    def __init__(self, status: int, message: str, *, path: str = "") -> None:
        self.status = status
        self.path = path
        super().__init__(f"GitHub {status} on {path}: {message}" if path else message)


class GitHubNotFoundError(GitHubError):
    """404. For private repos this also means the token cannot see the repo."""


class GitHubAuthError(GitHubError):
    """401, or 403 without rate limiting: bad token or missing permission."""


class GitHubRateLimitError(GitHubError):
    def __init__(self, status: int, message: str, *, path: str, reset_at: float | None) -> None:
        super().__init__(status, message, path=path)
        self.reset_at = reset_at


class GitHubRest:
    def __init__(
        self,
        token: str,
        *,
        http: httpx2.Client | None = None,
        base_url: str = GITHUB_API_URL,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token = token
        self._http = http if http is not None else httpx2.Client(timeout=_TIMEOUT_SECONDS)
        self._owns_http = http is None
        self._base_url = base_url.rstrip("/")
        self._sleep = sleep

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> GitHubRest:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": "prwb",
        }

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,  # noqa: ANN401 - any JSON body
        params: dict[str, Any] | None = None,
    ) -> httpx2.Response:
        url = path if path.startswith("https://") else f"{self._base_url}{path}"
        if not url.startswith(self._base_url + "/"):
            raise ValueError(f"refusing to send the token to {url!r}")
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            response = self._http.request(
                method, url, headers=self._headers(), json=json, params=params
            )
            # Only reads are retried. A POST that failed with a 5xx may still have taken effect
            # (GitHub can create a review and then time out), so retrying could post twice.
            wait = self._retry_wait(response) if method.upper() in ("GET", "HEAD") else None
            if wait is None or attempt == _MAX_ATTEMPTS:
                break
            self._sleep(wait)
        self._raise_for_status(response, path)
        return response

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
        return self.request("GET", path, params=params).json()

    def paginate(self, path: str, params: dict[str, Any] | None = None) -> Iterator[Any]:
        """Yield items across pages, following Link: rel="next"."""
        query = {"per_page": 100, **(params or {})}
        next_url: str | None = path
        while next_url is not None:
            response = self.request("GET", next_url, params=query if next_url == path else None)
            page = response.json()
            if isinstance(page, dict):
                # Some list endpoints wrap items: {"total_count": n, "check_runs": [...]}
                page = next((v for v in page.values() if isinstance(v, list)), [])
            yield from page
            match = _NEXT_LINK_RE.search(response.headers.get("link", ""))
            next_url = match[1] if match else None

    @staticmethod
    def _retry_wait(response: httpx2.Response) -> float | None:
        if response.status_code in _RETRY_STATUSES:
            return 2.0
        if response.status_code in (403, 429):
            retry_after = response.headers.get("retry-after")
            if retry_after and retry_after.isdigit():
                seconds = float(retry_after)
                return seconds if seconds <= _MAX_RETRY_WAIT_SECONDS else None
        return None

    @staticmethod
    def _raise_for_status(response: httpx2.Response, path: str) -> None:
        status = response.status_code
        if status < 400:
            return
        try:
            message = str(response.json().get("message", ""))
        except ValueError:
            message = response.text[:200]
        if status == 404:
            raise GitHubNotFoundError(status, message or "not found", path=path)
        rate_limited = status == 429 or (
            status == 403
            and (
                response.headers.get("x-ratelimit-remaining") == "0"
                or "rate limit" in message.lower()
            )
        )
        if rate_limited:
            reset = response.headers.get("x-ratelimit-reset")
            raise GitHubRateLimitError(
                status,
                message or "rate limited",
                path=path,
                reset_at=float(reset) if reset else None,
            )
        if status in (401, 403):
            raise GitHubAuthError(status, message or "not authorised", path=path)
        raise GitHubError(status, message or "request failed", path=path)
