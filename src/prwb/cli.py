"""Command-line entry point: `uv run prwb ...`."""

from __future__ import annotations

import argparse
import getpass
import sys
from collections.abc import Callable, Sequence

import keyring.errors

from prwb import secrets, secrets_check
from prwb.secrets import SecretFormatError, SecretKind, SecretRef

_MAX_ATTEMPTS = 3

# Replaced in tests. Hidden input, so pasted secrets never appear on screen or in history.
prompt_secret: Callable[[str], str] = getpass.getpass


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    handler: Callable[[argparse.Namespace], int] = args.handler
    try:
        return handler(args)
    except keyring.errors.KeyringError as exc:
        print(f"error: the OS credential store failed: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="prwb", description="PR Review Workbench")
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

    return parser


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
    print("Next: uv run prwb secrets check")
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
        print("No GitHub tokens stored. Run: uv run prwb secrets setup --owner <owner>")
    for owner in owners:
        for kind in (SecretKind.GITHUB_READ, SecretKind.GITHUB_WRITE):
            _print_status(SecretRef(kind, owner))
    _print_status(SecretRef(SecretKind.ANTHROPIC))
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    owners = [args.owner] if args.owner else secrets.github_owners()
    if not owners:
        print("No GitHub owner to check. Run: uv run prwb secrets setup --owner <owner>")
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
