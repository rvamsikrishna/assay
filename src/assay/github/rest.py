"""A small GitHub REST client: auth headers, pagination, retries, error mapping and ETags."""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import httpx2

from assay.config import GITHUB_API_URL, GITHUB_API_VERSION

_NEXT_LINK_RE = re.compile(r'<([^>]+)>;\s*rel="next"')
_RETRY_STATUSES = {502, 503, 504}
_READ_METHODS = frozenset({"GET", "HEAD"})
# GraphQL reads are POSTs too; a read client sends them only without a write or stream operation.
_GRAPHQL_WRITE_RE = re.compile(r"\b(?:mutation|subscription)\b", re.IGNORECASE)
_MAX_ATTEMPTS = 3
_MAX_RETRY_WAIT_SECONDS = 60.0
_TIMEOUT_SECONDS = 30.0
# Response headers kept with a cached body: enough to page through a cached list.
_CACHED_HEADERS = ("content-type", "link", "etag")
CACHE_HIT_HEADER = "x-assay-cache"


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


@dataclass(frozen=True)
class _Cached:
    etag: str
    content: bytes
    headers: dict[str, str]


class EtagCache:
    """Bodies of earlier GET responses by ETag, shared by every client in the process.

    A conditional request answered with 304 does not count against GitHub's rate limit, which
    is what makes polling open PRs every few minutes affordable. Entries are keyed by a digest
    of the token as well as the URL, so one token never sees a body fetched with another.
    """

    def __init__(self, max_entries: int = 2000) -> None:
        self._entries: OrderedDict[tuple[str, str], _Cached] = OrderedDict()
        self._max = max_entries
        self._lock = threading.Lock()
        self.hits = 0

    def get(self, key: tuple[str, str]) -> _Cached | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
            return entry

    def put(self, key: tuple[str, str], entry: _Cached) -> None:
        with self._lock:
            self._entries[key] = entry
            self._entries.move_to_end(key)
            while len(self._entries) > self._max:
                self._entries.popitem(last=False)

    def hit(self) -> None:
        with self._lock:
            self.hits += 1

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class GitHubRest:
    def __init__(
        self,
        token: str,
        *,
        http: httpx2.Client | None = None,
        base_url: str = GITHUB_API_URL,
        sleep: Callable[[float], None] = time.sleep,
        etags: EtagCache | None = None,
        writable: bool = False,
    ) -> None:
        # Read clients refuse anything but reads, so analysis cannot change GitHub even when
        # its token could (a GitHub CLI token has the repo scope). Only posting passes True.
        self._writable = writable
        self._token = token
        self._http = http if http is not None else httpx2.Client(timeout=_TIMEOUT_SECONDS)
        self._owns_http = http is None
        self._base_url = base_url.rstrip("/")
        self._sleep = sleep
        self._etags = etags
        self._token_key = hashlib.sha256(token.encode()).hexdigest()[:16]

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
            "User-Agent": "assay",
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
        if not self._writable and not _is_read(method, url, self._base_url, json):
            raise ValueError(f"refusing {method.upper()} from a read-only GitHub client")
        headers = self._headers()
        cache_key: tuple[str, str] | None = None
        cached: _Cached | None = None
        if self._etags is not None and method.upper() == "GET":
            query = "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
            cache_key = (self._token_key, f"{url}?{query}")
            cached = self._etags.get(cache_key)
            if cached is not None:
                headers["If-None-Match"] = cached.etag
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            response = self._http.request(method, url, headers=headers, json=json, params=params)
            # Only reads are retried. A POST that failed with a 5xx may still have taken effect
            # (GitHub can create a review and then time out), so retrying could post twice.
            wait = self._retry_wait(response) if method.upper() in ("GET", "HEAD") else None
            if wait is None or attempt == _MAX_ATTEMPTS:
                break
            self._sleep(wait)
        if response.status_code == 304 and cached is not None and self._etags is not None:
            self._etags.hit()
            return httpx2.Response(
                200,
                content=cached.content,
                headers={**cached.headers, CACHE_HIT_HEADER: "hit"},
                request=response.request,
            )
        self._raise_for_status(response, path)
        etag = response.headers.get("etag")
        if cache_key is not None and self._etags is not None and etag:
            kept = {h: response.headers[h] for h in _CACHED_HEADERS if h in response.headers}
            self._etags.put(cache_key, _Cached(etag, response.content, kept))
        return response

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
        return self.request("GET", path, params=params).json()

    def download(self, path: str, max_bytes: int) -> bytes:
        """A file GitHub serves by redirecting to its storage, such as a job log.

        The redirect target is a pre-signed https URL on another host: it is fetched without
        the token, which never leaves the API host. At most the last `max_bytes` are kept.
        """
        response = self.request("GET", path)
        location = response.headers.get("location", "")
        if response.status_code not in (301, 302, 307) or not location.startswith("https://"):
            return response.content[-max_bytes:]
        tail = b""
        with self._http.stream("GET", location, timeout=_TIMEOUT_SECONDS) as stored:
            if stored.status_code >= 400:
                raise GitHubError(stored.status_code, "download failed", path=path)
            for chunk in stored.iter_bytes():
                tail = (tail + chunk)[-max_bytes:]
        return tail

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


def _is_read(method: str, url: str, base_url: str, body: object) -> bool:
    """Whether a request only reads: GET or HEAD, or a GraphQL query with no mutation."""
    if method.upper() in _READ_METHODS:
        return True
    if method.upper() != "POST" or url != f"{base_url}/graphql" or not isinstance(body, dict):
        return False
    query = body.get("query")
    return isinstance(query, str) and _GRAPHQL_WRITE_RE.search(query) is None
