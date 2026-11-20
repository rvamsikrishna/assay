"""Running the app under uvicorn so that stopping it is prompt.

An open tab holds the event stream (/api/events) open for as long as it is open, and uvicorn's
graceful shutdown waits for open requests. So shutdown first closes the change feed, which ends
every stream at once, and anything still running after a short limit is cancelled.
"""

from __future__ import annotations

import socket

import uvicorn
from fastapi import FastAPI

from assay.services import ChangeFeed

# How long stopping the server waits for open requests before cancelling them.
SHUTDOWN_GRACE_SECONDS = 3


class AppServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, events: ChangeFeed) -> None:
        super().__init__(config)
        self._events = events

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._events.close()
        await super().shutdown(sockets)


def app_server(app: FastAPI, events: ChangeFeed, *, host: str, port: int) -> AppServer:
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_config=None,
        timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
    )
    return AppServer(config, events)
