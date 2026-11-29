"""Everything the pipeline and the web app need, in one place, so tests can swap any part."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from assay import secrets
from assay.app_settings import (
    MODEL_ROLES,
    all_repo_models,
    model_choices,
    model_source,
    repo_model_choices,
)
from assay.config import GITHUB_WEB_URL, Settings
from assay.db.engine import make_engine, make_session_factory, migrate
from assay.git.mirror import Mirror
from assay.git.runner import token_auth_env
from assay.github.rest import EtagCache, GitHubRest
from assay.llm.claude_code import ClaudeCode
from assay.llm.gateway import LlmGateway, make_anthropic_client
from assay.probe.plugins import ProbeRegistry, discover


class ChangeFeed:
    """A version counter that waiters can block on; drives server-sent events."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._version = 0
        self._closed = False
        self._condition = threading.Condition()
        self._clock = clock
        # Throttled bumps: when each key last bumped, and the keys with a bump scheduled.
        self._last: dict[object, float] = {}
        self._pending: set[object] = set()

    @property
    def version(self) -> int:
        with self._condition:
            return self._version

    @property
    def closed(self) -> bool:
        with self._condition:
            return self._closed

    def bump(self) -> None:
        with self._condition:
            self._version += 1
            self._condition.notify_all()

    def bump_soon(self, key: object, interval: float = 1.0, *, final: bool = False) -> None:
        """Bump at most once per `interval` for `key`, such as a running analysis.

        Live progress changes many times a second; every bump makes open pages refetch. A bump
        that comes too soon is held and sent once the interval has passed, so the last change
        always shows. `final` bumps now whatever the interval.
        """
        with self._condition:
            now = self._clock()
            wait = interval - (now - self._last.get(key, -interval))
            if final or wait <= 0:
                self._last[key] = now
                self._version += 1
                self._condition.notify_all()
                return
            if key in self._pending:
                return
            self._pending.add(key)
        timer = threading.Timer(wait, self._held_bump, args=(key,))
        timer.daemon = True
        timer.start()

    def _held_bump(self, key: object) -> None:
        with self._condition:
            self._pending.discard(key)
            self._last[key] = self._clock()
            self._version += 1
            self._condition.notify_all()

    def close(self) -> None:
        """Wake every waiter for good: the server is shutting down."""
        with self._condition:
            self._closed = True
            self._condition.notify_all()

    def wait_for_change(self, since: int, timeout: float) -> int:
        with self._condition:
            self._condition.wait_for(
                lambda: self._closed or self._version != since, timeout=timeout
            )
            return self._version


@dataclass
class Services:
    settings: Settings
    sessions: sessionmaker[Session]
    llm: LlmGateway
    # Read-only GitHub client for an owner. The write client lives in github.posting.
    github: Callable[[str], GitHubRest]
    github_writer: Callable[[str], GitHubRest]
    remote_url: Callable[[str, str], str]
    git_env: Callable[[str], dict[str, str]]
    events: ChangeFeed
    # Owners with a GitHub token stored (assay.secrets), for automatic intake.
    github_owners: Callable[[], list[str]] = secrets.github_owners
    # Language adapters and sandboxes for probing: built in, plus installed plugins.
    probing: ProbeRegistry = field(default_factory=discover)

    def model(self, role: str, repo_id: int | None = None) -> str:
        """The model for a role: the repository's own choice when one is named
        (app_settings.REPO_MODEL_ROLES), else the user's choice in Settings > Models, else the
        default from settings.

        small, specialist, combined, verifier, advisor or deep (app_settings.MODEL_ROLES);
        "" for the advisor when none is chosen. Deep reviews (security and correctness on a
        risky PR under Auto effort) left unchosen follow the reviewers' model, so a repository
        on a stronger reviewer model is never reviewed on a weaker one for being risky. On the
        bench, Opus reviewers found less than Sonnet (F1 0.336 against 0.407) at 75% more cost,
        so a stronger deep model is the user's choice to try.
        """
        with self.sessions() as session:
            own = repo_model_choices(session, repo_id).get(role) if repo_id is not None else None
            chosen = own or model_choices(session).get(role)
        if chosen:
            return chosen
        if role == "deep":
            return self.model("specialist", repo_id)
        return self.default_model(role)

    def default_model(self, role: str) -> str:
        """What a role uses when nothing is chosen for it: the settings' default, or for deep
        reviews the reviewers' model."""
        if role == "deep":
            return self.model("specialist")
        return str(getattr(self.settings, f"{role}_model"))

    def models_in_use(self) -> list[str]:
        """Every model a call may use: each role's, then the ones repositories chose."""
        with self.sessions() as session:
            chosen = all_repo_models(session)
        return list(dict.fromkeys(filter(None, [*(self.model(r) for r in MODEL_ROLES), *chosen])))

    def mirror_path(self, owner: str, repo: str) -> Path:
        return self.settings.mirrors_dir / owner.lower() / f"{repo.lower()}.git"

    def mirror(self, owner: str, repo: str, remote_url: str, *, network: bool = False) -> Mirror:
        """A mirror handle. `network=True` adds credentials for fetching."""
        env = self.git_env(owner) if network else {}
        return Mirror(self.mirror_path(owner, repo), remote_url, env=env)


def default_remote_url(owner: str, repo: str) -> str:
    return f"{GITHUB_WEB_URL}/{owner}/{repo}.git"


def default_git_env(owner: str) -> dict[str, str]:
    """Fetch with the read-only token, passed through the environment and never stored."""
    return token_auth_env(secrets.get_github_read_token(owner))


# One cache for the whole process: clients are created per call, ETags must outlive them.
GITHUB_ETAGS = EtagCache()


def default_github(owner: str) -> GitHubRest:
    return GitHubRest(secrets.get_github_read_token(owner), etags=GITHUB_ETAGS)


def build_services(settings: Settings) -> Services:
    from assay.github.posting import default_writer  # noqa: PLC0415 - avoids an import cycle

    settings.ensure_dirs()
    engine = make_engine(settings.db_path)
    migrate(engine)
    sessions = make_session_factory(engine)

    def source() -> str:
        with sessions() as session:
            return model_source(session)

    llm = LlmGateway(
        lambda: make_anthropic_client(secrets.get_anthropic_api_key()),
        sessions,
        max_concurrent=settings.max_concurrent_llm_calls,
        source=source,
        claude_code=ClaudeCode(settings.claude_code_dir, settings.claude_code_command),
    )
    return Services(
        settings=settings,
        sessions=sessions,
        llm=llm,
        github=default_github,
        github_writer=default_writer,
        remote_url=default_remote_url,
        git_env=default_git_env,
        events=ChangeFeed(),
    )
