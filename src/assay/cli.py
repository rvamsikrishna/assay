"""Command-line entry point: `uv run assay ...`."""

from __future__ import annotations

import argparse
import getpass
import socket
import sys
from collections.abc import Callable, Sequence

import keyring.errors

from assay import pragent, secrets, secrets_check
from assay.config import LegacyDataError, Settings, adopt_legacy_data_dir
from assay.secrets import SecretFormatError, SecretKind, SecretRef

_MAX_ATTEMPTS = 3

# Replaced in tests. Hidden input, so pasted secrets never appear on screen or in history.
prompt_secret: Callable[[str], str] = getpass.getpass


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    handler: Callable[[argparse.Namespace], int] = args.handler
    try:
        moved = adopt_legacy_data_dir()
    except LegacyDataError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if moved is not None:
        print(f"Moved the data folder from its old name to {moved}.")
    try:
        return handler(args)
    except keyring.errors.KeyringError as exc:
        print(f"error: the OS credential store failed: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="assay", description="Assay")
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    secrets_parser = commands.add_parser("secrets", help="manage tokens and API keys")
    secret_commands = secrets_parser.add_subparsers(required=True, metavar="ACTION")

    setup = secret_commands.add_parser(
        "setup", help="ask for every secret needed for one GitHub owner"
    )
    setup.add_argument("--owner", required=True, help="GitHub user or organisation")
    setup.add_argument("--replace", action="store_true", help="ask again for values already set")
    setup.set_defaults(handler=_cmd_setup)

    set_cmd = secret_commands.add_parser("set", help="set or replace one secret")
    set_cmd.add_argument("kind", choices=[k.value for k in SecretKind])
    set_cmd.add_argument("--owner", help="GitHub owner (GitHub tokens only)")
    set_cmd.set_defaults(handler=_cmd_set)

    delete = secret_commands.add_parser("delete", help="delete one secret")
    delete.add_argument("kind", choices=[k.value for k in SecretKind])
    delete.add_argument("--owner", help="GitHub owner (GitHub tokens only)")
    delete.set_defaults(handler=_cmd_delete)

    status = secret_commands.add_parser("status", help="show what is stored, masked")
    status.set_defaults(handler=_cmd_status)

    check = secret_commands.add_parser("check", help="verify stored secrets against the services")
    check.add_argument("--owner", help="only this GitHub owner (default: all stored owners)")
    check.set_defaults(handler=_cmd_check)

    pr_agent = commands.add_parser("pr-agent", help="the optional PR-Agent baseline agent")
    pr_agent_commands = pr_agent.add_subparsers(required=True, metavar="ACTION")
    install = pr_agent_commands.add_parser(
        "install", help=f"install PR-Agent {pragent.PR_AGENT_VERSION} in its own environment"
    )
    install.set_defaults(handler=_cmd_pr_agent_install)
    pr_status = pr_agent_commands.add_parser("status", help="show whether PR-Agent is installed")
    pr_status.set_defaults(handler=_cmd_pr_agent_status)

    probe = commands.add_parser("probe", help="the sandbox that probes functions from a PR")
    probe_commands = probe.add_subparsers(required=True, metavar="ACTION")
    probe_status = probe_commands.add_parser(
        "status", help="list the language adapters and sandboxes, and whether each works"
    )
    probe_status.set_defaults(handler=_cmd_probe_status)
    probe_check = probe_commands.add_parser(
        "check", help="run the conformance kit against the installed adapters"
    )
    probe_check.add_argument("--backend", default="docker", help="sandbox to check (docker)")
    probe_check.add_argument("--adapter", help="only this language adapter")
    probe_check.set_defaults(handler=_cmd_probe_check)

    serve = commands.add_parser("serve", help="start the local web app")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    serve.add_argument(
        "--dev",
        action="store_true",
        help="accept requests from the frontend dev server (npm run dev) for hot reload",
    )
    serve.set_defaults(handler=_cmd_serve)

    return parser


def port_is_free(host: str, port: int) -> bool:
    """True when nothing listens on host:port.

    Checked before anything else, because the database migration and the job worker start
    before the server binds its port: a second instance would otherwise claim queued jobs
    and then exit halfway through them.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:  # Windows: refuse to share a port someone else holds
            probe.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def _cmd_probe_status(_args: argparse.Namespace) -> int:
    from assay.probe import plugins  # noqa: PLC0415 - only this command needs it

    registry = plugins.discover()
    for info in registry.plugins():
        line = f"{info.kind:8} {info.name:12} {info.label} (version {info.version}, {info.source})"
        if info.kind == "backend":
            availability = registry.backends[info.name].available()
            line += f": {availability.detail}"
        print(line)
    for problem in registry.problems:
        print(f"problem  {problem}")
    return 1 if registry.problems else 0


def _cmd_probe_check(args: argparse.Namespace) -> int:
    from assay.probe import plugins  # noqa: PLC0415 - only this command needs it
    from assay.probe.conformance import run_conformance, summarise  # noqa: PLC0415

    registry = plugins.discover()
    backend = registry.backends.get(args.backend)
    if backend is None:
        print(f"error: no sandbox named {args.backend!r}", file=sys.stderr)
        return 2
    availability = backend.available()
    if not availability.ok:
        print(f"error: {availability.detail}", file=sys.stderr)
        return 1
    adapters = [a for a in registry.adapters.values() if args.adapter in (None, a.name)]
    if not adapters:
        print(f"error: no language adapter named {args.adapter!r}", file=sys.stderr)
        return 2
    work = Settings().data_dir / "probe" / "conformance"
    failed = False
    for adapter in adapters:
        print(f"{adapter.label} on {backend.label}:")
        checks = run_conformance(adapter, backend, work / adapter.name)
        for check in checks:
            print(f"  {check}")
        ok, words = summarise(checks)
        print(f"  {words}")
        failed = failed or not ok
    return 1 if failed else 0


def _cmd_pr_agent_install(_args: argparse.Namespace) -> int:
    data_dir = Settings().data_dir
    print(f"Installing PR-Agent {pragent.PR_AGENT_VERSION} into {pragent.venv_dir(data_dir)}…")
    try:
        version = pragent.install(data_dir)
    except pragent.PrAgentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"PR-Agent {version} is installed. Enable the agent on the Agents page.")
    return 0


def _cmd_pr_agent_status(_args: argparse.Namespace) -> int:
    version = pragent.installed_version(Settings().data_dir)
    if version is None:
        print("PR-Agent is not installed. Run: uv run assay pr-agent install")
        return 1
    pinned = (
        ""
        if version == pragent.PR_AGENT_VERSION
        else f" (the app expects {pragent.PR_AGENT_VERSION})"
    )
    print(f"PR-Agent {version} is installed{pinned}.")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    if not port_is_free("127.0.0.1", args.port):
        print(
            f"error: port {args.port} is already in use. Is Assay already running? "
            f"Open http://127.0.0.1:{args.port}/ or choose another port with --port.",
            file=sys.stderr,
        )
        return 1
    return _serve(args.port, open_browser=not args.no_browser, dev=args.dev)


def _serve(
    port: int, *, open_browser: bool, dev: bool = False
) -> int:  # pragma: no cover - starts a server; e2e tested
    import secrets as token_source  # noqa: PLC0415
    import threading  # noqa: PLC0415
    import webbrowser  # noqa: PLC0415

    from assay.config import Settings, default_static_dir  # noqa: PLC0415
    from assay.jobs import Worker  # noqa: PLC0415
    from assay.logging_setup import configure_logging  # noqa: PLC0415
    from assay.services import build_services  # noqa: PLC0415
    from assay.updates import UpdatePoller  # noqa: PLC0415
    from assay.web.app import create_app  # noqa: PLC0415
    from assay.web.security import DEV_SERVER_PORT, SecurityConfig  # noqa: PLC0415
    from assay.web.serving import app_server  # noqa: PLC0415

    settings = Settings(port=port)
    configure_logging(settings.logs_dir)
    services = build_services(settings)
    worker = Worker(services)
    poller = UpdatePoller(services, worker.wake)

    def start() -> None:
        worker.start()
        poller.start()

    def stop() -> None:
        poller.stop()
        worker.stop()

    token = token_source.token_urlsafe(32)
    app = create_app(
        services,
        SecurityConfig.for_port(token, settings.port, dev=dev),
        static_dir=default_static_dir(),
        on_job_queued=worker.wake,
        lifespan_hooks=(start, stop),
    )
    url = f"http://127.0.0.1:{settings.port}/"
    print(f"Assay: {url}  (data in {settings.data_dir})")
    if dev:
        # The dev server may not be up yet, so there is no tab to open.
        print(
            f"Dev mode: run `npm run dev` in frontend/, then open "
            f"http://127.0.0.1:{DEV_SERVER_PORT}/ (it reloads as you edit)."
        )
    elif open_browser:
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    app_server(app, services.events, host=settings.host, port=settings.port).run()
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    owner: str = args.owner
    refs = [
        SecretRef(SecretKind.GITHUB_READ, owner),
        SecretRef(SecretKind.GITHUB_WRITE, owner),
        SecretRef(SecretKind.ANTHROPIC),
    ]
    missing = 0
    for ref in refs:
        current = secrets.masked_value(ref)
        if current is not None and not args.replace:
            print(f"{ref.describe()}: already set ({current}); skipping. Use --replace to change.")
            continue
        if not _prompt_and_store(ref, allow_skip=True):
            missing += 1
    print()
    if missing:
        print(f"{missing} secret(s) still missing. Run setup again when you have them.")
    print("Next: uv run assay secrets check")
    return 0


def _cmd_set(args: argparse.Namespace) -> int:
    ref = SecretRef(SecretKind(args.kind), args.owner)
    return 0 if _prompt_and_store(ref, allow_skip=False) else 1


def _cmd_delete(args: argparse.Namespace) -> int:
    ref = SecretRef(SecretKind(args.kind), args.owner)
    if secrets.delete_secret(ref):
        print(f"Deleted {ref.describe()}.")
        return 0
    print(f"{ref.describe()} was not set.")
    return 1


def _cmd_status(_args: argparse.Namespace) -> int:
    owners = secrets.github_owners()
    if not owners:
        print("No GitHub tokens stored. Run: uv run assay secrets setup --owner <owner>")
    for owner in owners:
        for kind in (SecretKind.GITHUB_READ, SecretKind.GITHUB_WRITE):
            _print_status(SecretRef(kind, owner))
    _print_status(SecretRef(SecretKind.ANTHROPIC))
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    owners = [args.owner] if args.owner else secrets.github_owners()
    if not owners:
        print("No GitHub owner to check. Run: uv run assay secrets setup --owner <owner>")
    results = secrets_check.run_all(owners)
    for result in results:
        mark = "ok  " if result.ok else "FAIL"
        print(f"[{mark}] {result.name}: {result.detail}")
    return 0 if owners and all(r.ok for r in results) else 1


def _print_status(ref: SecretRef) -> None:
    print(f"{ref.describe()}: {secrets.masked_value(ref) or 'not set'}")


def _prompt_and_store(ref: SecretRef, *, allow_skip: bool) -> bool:
    skip_hint = " (Enter to skip)" if allow_skip else ""
    for _ in range(_MAX_ATTEMPTS):
        value = prompt_secret(f"{ref.describe()}{skip_hint}: ")
        if not value.strip():
            if allow_skip:
                print("  skipped")
                return False
            print("  empty input; try again")
            continue
        try:
            warnings = secrets.set_secret(ref, value)
        except SecretFormatError as exc:
            print(f"  not stored: {exc}")
            continue
        for warning in warnings:
            print(f"  warning: {warning}")
        print(f"  stored ({secrets.masked_value(ref)})")
        return True
    print(f"  giving up on {ref.describe()} after {_MAX_ATTEMPTS} attempts")
    return False


if __name__ == "__main__":
    sys.exit(main())
