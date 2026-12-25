"""The loopback client of the workload benchmark (tools/session_workload_benchmark.py) leaves no connection open over a
stretch without requests. One that waits there for minutes is reset by Windows, and the client's own event loop then
reports ``ConnectionResetError`` when it closes it: seen on stderr of measured runs, and never the application's."""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from typing import Any

import httpx2 as httpx

import _wire as W

sys.path.insert(0, str(W.REPO / "software" / "backend" / "tools"))

from session_workload_benchmark import loopback, wait_for


async def app(scope: Any, _receive: Any, send: Any) -> None:
    assert scope["type"] == "http"
    await send(
        {"type": "http.response.start", "status": 200, "headers": [(b"x-request-id", b"1"), (b"content-length", b"0")]}
    )
    await send({"type": "http.response.body", "body": b""})


def test_no_connection_waits_out_a_stretch_without_requests():
    async def main() -> None:
        reported: list[Any] = []
        asyncio.get_running_loop().set_exception_handler(lambda _loop, context: reported.append(context))
        inside = object()
        b: Any = SimpleNamespace(app=app, client=inside)
        async with loopback(b) as server:
            first: httpx.AsyncClient = b.client
            answers = await asyncio.gather(*(b.client.get("/") for _ in range(4)))
            assert {r.status_code for r in answers} == {200}
            assert server.connections > 0  # kept alive for the next request
            await server.renew()
            await wait_for(lambda: server.connections == 0, timeout=2)  # sooner than the server would close them
            assert first.is_closed
            assert (await b.client.get("/")).status_code == 200  # and the next request opens a new one
        assert b.client is inside
        assert reported == []

    asyncio.run(main())
