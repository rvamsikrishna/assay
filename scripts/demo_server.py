"""Run Assay against public pull requests, for the README's screenshots and walkthrough video.

    uv run python scripts/demo_server.py --data <empty folder> --owner encode --port 8792

The real app, real GitHub and the user's own Claude Code, with three differences from
`assay serve`: the data folder is a scratch one, secrets live in an in-memory keyring (the
machine's credential store is never read or written), and the only GitHub access is a
read-only link from --owner to the gh login named by --gh-user. With no write access stored,
posting is refused, so nothing recorded for the demo can reach GitHub.
"""

from __future__ import annotations

import argparse
import secrets
from pathlib import Path

import keyring
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

from assay import secrets as stored_secrets
from assay.app_settings import save_model_source
from assay.config import Settings, default_static_dir
from assay.db.engine import session_scope
from assay.jobs import Worker
from assay.services import build_services
from assay.web.app import create_app
from assay.web.security import SecurityConfig
from assay.web.serving import app_server


class MemoryKeyring(KeyringBackend):
    """Secrets for this run only, so the demo never touches the real credential store."""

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
            raise PasswordDeleteError("not found")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--data", type=Path, required=True, help="a scratch data folder")
    parser.add_argument("--owner", action="append", required=True, help="a public repo owner")
    parser.add_argument("--gh-user", default="rvamsikrishna", help="the gh login to read with")
    parser.add_argument("--port", type=int, default=8792)
    args = parser.parse_args()
    if args.port == Settings().port:
        parser.error("that port belongs to your own assay serve; pick another")

    keyring.set_keyring(MemoryKeyring())
    for owner in args.owner:
        stored_secrets.link_github_cli(owner, args.gh_user, post=False)

    settings = Settings(data_dir=args.data, port=args.port)
    services = build_services(settings)
    with session_scope(services.sessions) as session:
        save_model_source(session, "claude_code")
    worker = Worker(services)
    app = create_app(
        services,
        SecurityConfig.for_port(secrets.token_urlsafe(32), settings.port),
        static_dir=default_static_dir(),
        on_job_queued=worker.wake,
        lifespan_hooks=(worker.start, worker.stop),
    )
    print(f"Assay demo: http://127.0.0.1:{settings.port}/  (data in {settings.data_dir})")
    app_server(app, services.events, host=settings.host, port=settings.port).run()


if __name__ == "__main__":
    main()
