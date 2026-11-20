from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

from assay.web.app import create_app
from assay.web.security import SecurityConfig
from assay.web.serving import SHUTDOWN_GRACE_SECONDS, app_server
from tests.harness import Harness

TOKEN = "test-session-token"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def test_stopping_does_not_wait_for_an_open_event_stream(tmp_path: Path) -> None:
    h = Harness(tmp_path)
    port = _free_port()
    app = create_app(h.services, SecurityConfig.for_port(TOKEN, port))
    server = app_server(app, h.services.events, host="127.0.0.1", port=port)
    thread = threading.Thread(target=server.run)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started

    # What an open tab holds: the event stream.
    with socket.create_connection(("127.0.0.1", port), timeout=5) as stream:
        request = (
            f"GET /api/events?token={TOKEN}&since=0 HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n"
        )
        stream.sendall(request.encode())
        assert stream.recv(200).startswith(b"HTTP/1.1 200")

        began = time.monotonic()
        server.should_exit = True  # what Ctrl+C does
        thread.join(timeout=SHUTDOWN_GRACE_SECONDS + 10)
        took = time.monotonic() - began

    assert not thread.is_alive()
    # The stream ended when shutdown began, so nothing had to be cancelled after the limit.
    assert took < SHUTDOWN_GRACE_SECONDS
    assert h.services.events.closed
