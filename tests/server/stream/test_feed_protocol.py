"""The subprotocol answer of both live feeds, over real connections."""

import contextlib
import json
import logging

import pytest
import websockets
from aiohttp import web

from aragora.billing.auth.tokens import create_access_token
from aragora.server.auth import get_auth_config
from aragora.server.stream.debate_stream_server import DebateStreamServer
from aragora.server.stream.servers import AiohttpUnifiedServer


@contextlib.asynccontextmanager
async def main_feed(_folder):
    """The feed of `aragora serve` (port 8765)."""
    server = DebateStreamServer()
    kwargs = server._websocket_serve_kwargs()
    async with websockets.serve(server.handler, "127.0.0.1", 0, **kwargs) as listener:
        yield listener.sockets[0].getsockname()[1]


@contextlib.asynccontextmanager
async def combined_feed(folder):
    """The feed of the combined HTTP and WebSocket server."""
    app = web.Application()
    app.router.add_get("/", AiohttpUnifiedServer(port=0, nomic_dir=folder)._websocket_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        yield runner.addresses[0][1]
    finally:
        await runner.cleanup()


@pytest.fixture(params=[main_feed, combined_feed], ids=["main", "combined"])
async def url(request, tmp_path):
    async with request.param(tmp_path) as port:
        yield f"ws://127.0.0.1:{port}/"


async def _next_type(socket):
    return json.loads(await socket.recv())["type"]


async def test_visitor_without_a_sign_in_connects(url):
    async with websockets.connect(url, subprotocols=["aragora-v1"]) as socket:
        assert socket.subprotocol == "aragora-v1"
        assert await _next_type(socket) == "connection_info"


async def test_answer_and_log_leave_out_the_sign_in(url, caplog):
    caplog.set_level(logging.INFO)
    token = create_access_token("user-1", "user@example.test", "org-1", "member")

    async with websockets.connect(
        url, subprotocols=["aragora-v1", f"access_token.{token}"]
    ) as socket:
        assert await _next_type(socket) == "connection_info"
        answer = socket.response.headers

    assert answer.get_all("Sec-WebSocket-Protocol") == ["aragora-v1"]
    assert token not in str(answer)
    assert token not in caplog.text


@pytest.mark.parametrize("static_token", [None, "made-up-static-token-0123456789"])
async def test_a_sign_in_does_not_stop_a_subscription(url, monkeypatch, static_token):
    monkeypatch.setattr(get_auth_config(), "api_token", static_token)
    monkeypatch.setattr(get_auth_config(), "enabled", bool(static_token))
    token = create_access_token("user-1", "user@example.test", "org-1", "member")

    async with websockets.connect(
        url, subprotocols=["aragora-v1", f"access_token.{token}"]
    ) as socket:
        await socket.send(json.dumps({"type": "subscribe", "debate_id": "debate-1"}))
        answer = None
        while answer not in ("subscribed", "sync", "error"):
            answer = await _next_type(socket)

    assert answer != "error"


async def test_combined_feed_still_accepts_clients_without_a_protocol(tmp_path):
    async with combined_feed(tmp_path) as port:
        async with websockets.connect(f"ws://127.0.0.1:{port}/") as socket:
            assert socket.subprotocol is None
            assert await _next_type(socket) == "connection_info"
