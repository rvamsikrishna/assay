"""Start an installed Assay and check it serves the app, the way a colleague would run it.

Run after `uv tool install dist/release/<wheel>`. Uses a fresh, empty data folder and a port
other than 8765, so it never touches a running app or its data.

    uv run python scripts/smoke_release.py [--command assay] [--port 8799]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

START_TIMEOUT_SECONDS = 60


class SmokeError(Exception):
    """The installed app did not start or did not serve what it should."""


def _get(url: str, token: str | None = None) -> str:
    headers = {"x-assay-token": token} if token else {}
    request = urllib.request.Request(url, headers=headers)  # noqa: S310 - local http only
    with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
        return str(response.read().decode("utf-8"))


def _wait_for_page(base: str, server: subprocess.Popen[bytes]) -> str:
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise SmokeError(f"assay serve exited with code {server.returncode}")
        try:
            return _get(base)
        except (urllib.error.URLError, ConnectionError):
            time.sleep(0.5)
    raise SmokeError(f"no answer from {base} within {START_TIMEOUT_SECONDS}s")


def check(page: str, base: str) -> None:
    if "frontend is not built" in page:
        raise SmokeError("the wheel has no frontend: the page says it is not built")
    token = re.search(r'name="assay-token" content="([^"]+)"', page)
    asset = re.search(r'src="/(assets/[^"]+\.js)"', page)
    if token is None or asset is None:
        raise SmokeError("the page has no session token or no script")
    _get(base + asset.group(1))
    # Lists PRs from the new database: proves the migrations ran from the installed package.
    prs = json.loads(_get(base + "api/prs", token.group(1)))
    if not isinstance(prs, dict | list):
        raise SmokeError(f"unexpected answer from /api/prs: {prs!r}")


def _remove(folder: str) -> None:
    # On Windows the app's Python outlives its launcher for a moment and keeps the log open.
    for _ in range(20):
        try:
            shutil.rmtree(folder)
        except FileNotFoundError:
            return
        except PermissionError:
            time.sleep(0.5)
        else:
            return
    print(f"warning: could not remove {folder}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description="Check an installed Assay starts and serves.")
    parser.add_argument("--command", default="assay", help="the installed assay command")
    parser.add_argument("--port", type=int, default=8799)
    args = parser.parse_args()
    if args.port == 8765:
        print("error: 8765 is the user's own app; pick another port", file=sys.stderr)
        return 1
    command = shutil.which(args.command)
    if command is None:
        print(f"error: {args.command} is not on PATH", file=sys.stderr)
        return 1
    base = f"http://127.0.0.1:{args.port}/"
    data = tempfile.mkdtemp(prefix="assay-smoke-")
    env = {**os.environ, "ASSAY_DATA_DIR": data}
    server = subprocess.Popen(  # noqa: S603 - the installed app, fixed arguments
        [command, "serve", "--port", str(args.port), "--no-browser"], env=env
    )
    try:
        check(_wait_for_page(base, server), base)
    except SmokeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        server.terminate()
        server.wait(timeout=30)
        _remove(data)
    print(f"OK: {command} served the app and its API from a fresh data folder.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
