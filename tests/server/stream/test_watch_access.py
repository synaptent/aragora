"""Who may watch a debate on the live feed, over real connections to both servers."""

import asyncio
import contextlib
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
import websockets
from aiohttp import web

from aragora.billing.auth.blacklist import get_token_blacklist
from aragora.billing.auth.tokens import JWTPayload, _encode_jwt, create_access_token
from aragora.events.types import StreamEvent, StreamEventType
from aragora.server.auth import get_auth_config
from aragora.server.debate_controller import DebateController
from aragora.server.debate_factory import DebateConfig
from aragora.server.state import get_state_manager
from aragora.server.storage import DebateStorage
from aragora.server.stream import watch_access
from aragora.server.stream.debate_stream_server import DebateStreamServer
from aragora.server.stream.servers import AiohttpUnifiedServer
from aragora.server.stream.state_manager import get_active_debates
from aragora.server.stream.watch_access import DebateWatch
from tests.server.stream.test_stream_sign_in import (  # noqa: F401
    API_KEY,
    _no_leftover_stores,
    accounts,
    start_debate,
)

SECRET = "made-up private answer"


class MainFeed:
    """The feed of `aragora serve` (port 8765)."""

    def __init__(self, folder):
        self.storage = DebateStorage(str(folder / "debates.db"))
        self.server = DebateStreamServer(storage=self.storage)

    @contextlib.asynccontextmanager
    async def listening(self):
        kwargs = self.server._websocket_serve_kwargs()
        async with websockets.serve(self.server.handler, "127.0.0.1", 0, **kwargs) as listener:
            yield listener.sockets[0].getsockname()[1]

    def run_debate(self, debate_id, org_id):
        metadata = {"org_id": org_id}
        get_state_manager().register_debate(debate_id, "Question?", [], metadata=metadata)

    def forget_debate(self, debate_id):
        get_state_manager().unregister_debate(debate_id)


class CombinedFeed:
    """The feed of the combined HTTP and WebSocket server."""

    def __init__(self, folder):
        self.server = AiohttpUnifiedServer(port=0, nomic_dir=folder)

    @contextlib.asynccontextmanager
    async def listening(self):
        app = web.Application()
        app.router.add_get("/", self.server._websocket_handler)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            yield runner.addresses[0][1]
        finally:
            await runner.cleanup()

    def run_debate(self, debate_id, org_id):
        get_active_debates()[debate_id] = {"id": debate_id, "org_id": org_id}

    def forget_debate(self, debate_id):
        get_active_debates().pop(debate_id, None)


@contextlib.asynccontextmanager
async def running(feed):
    async with feed.listening() as port:
        feed.url = f"ws://127.0.0.1:{port}/"
        feed.server._running = True
        drain = asyncio.create_task(feed.server._drain_loop())
        yield feed
        feed.server._running = False
        await asyncio.wait_for(drain, 5)
    for debate_id in ("private", "ownerless", "second"):
        feed.forget_debate(debate_id)


@pytest.fixture(params=[MainFeed, CombinedFeed], ids=["main", "combined"])
async def feed(request, tmp_path):
    async with running(request.param(tmp_path)) as feed:
        yield feed


@pytest.fixture
async def main_feed(tmp_path):
    async with running(MainFeed(tmp_path)) as feed:
        yield feed


class Viewer:
    def __init__(self, socket):
        self.socket = socket

    async def ask(self, debate_id, **extra):
        """Subscribe and return the server's answer."""
        await self.socket.send(
            json.dumps({"type": "subscribe", "debate_id": debate_id, **extra}),
        )
        return await self.next("error", "sync", "subscribed", "replay_end")

    async def next(self, *types):
        async with asyncio.timeout(5):
            while True:
                received = json.loads(await self.socket.recv())
                for message in received if isinstance(received, list) else [received]:
                    if message["type"] in types:
                        return message

    async def hears(self, feed, debate_id):
        """Whether something said in the debate now reaches this viewer."""
        say(feed, debate_id, SECRET)
        try:
            message = await asyncio.wait_for(self.next("agent_message"), 0.6)
        except (TimeoutError, websockets.ConnectionClosed):
            return False
        return message["data"]["content"] == SECRET

    async def closed(self):
        async with asyncio.timeout(5):
            await self.socket.wait_closed()
        return self.socket.close_code


@contextlib.asynccontextmanager
async def viewer(feed, token=None, *, as_browser=False):
    protocols, headers = ["aragora-v1"], {}
    if token and as_browser:
        protocols.append(f"access_token.{token}")
    elif token:
        headers["Authorization"] = f"Bearer {token}"
    async with websockets.connect(
        feed.url, subprotocols=protocols, additional_headers=headers
    ) as socket:
        yield Viewer(socket)


def say(feed, debate_id, text):
    data = {"content": text}
    event = StreamEvent(type=StreamEventType.AGENT_MESSAGE, data=data, loop_id=debate_id)
    feed.server._emitter.emit(event)


def start_private_debate(feed, accounts, debate_id="private"):  # noqa: F811
    feed.run_debate(debate_id, accounts.org_id)
    data = {"task": SECRET, "agents": ["a"]}
    event = StreamEvent(type=StreamEventType.DEBATE_START, data=data, loop_id=debate_id)
    feed.server._emitter.emit(event)


def person_elsewhere(accounts, organization=None):  # noqa: F811
    """A sign-in for someone else, whose token names the debate's organization anyway."""
    user = accounts.store.create_user(f"{organization}@example.test", "hash", "salt")
    if organization:
        accounts.store.create_organization(organization, owner_id=user.id)
    return create_access_token(user.id, user.email, accounts.org_id, "owner")


def expired_sign_in(accounts):  # noqa: F811
    return _encode_jwt(JWTPayload(accounts.user_id, "", accounts.org_id, "member", iat=1, exp=2))


@pytest.fixture
def server_token(monkeypatch):
    config = get_auth_config()
    monkeypatch.setattr(config, "api_token", "made-up-server-token")
    monkeypatch.setattr(config, "enabled", True)
    return config


@pytest.fixture
def checks_every_moment(monkeypatch):
    monkeypatch.setattr(watch_access, "WS_TOKEN_REVALIDATION_INTERVAL", 0.05)


@pytest.mark.parametrize("server_token_set", [False, True])
@pytest.mark.parametrize("as_browser", [True, False], ids=["browser", "header"])
@pytest.mark.parametrize("sign_in", ["jwt", "key"])
async def test_member_watches_a_private_debate(
    feed,
    accounts,  # noqa: F811
    request,
    sign_in,
    as_browser,
    server_token_set,
):
    if server_token_set:
        request.getfixturevalue("server_token")
    start_private_debate(feed, accounts)
    async with viewer(feed, accounts.sign_ins[sign_in], as_browser=as_browser) as member:
        answer = await member.ask("private")
        assert (answer["type"], answer["data"]["task"]) == ("sync", SECRET)
        assert await member.hears(feed, "private")


@pytest.mark.parametrize("server_token_set", [False, True])
@pytest.mark.parametrize(
    "caller, code",
    [
        ("signed out", 401),
        ("made-up key", 401),
        ("expired", 401),
        ("other organization", 404),
        ("no organization", 403),
        ("server token", 403),
        ("signed by the server", 403),
    ],
)
async def test_nobody_else_does(feed, accounts, request, caller, code, server_token_set):  # noqa: F811
    config = request.getfixturevalue("server_token") if server_token_set else None
    if "server" in caller and config is None:
        code = 401
    token = {
        "signed out": lambda: None,
        "made-up key": lambda: "ara_nobody_has_this_key",
        "expired": lambda: expired_sign_in(accounts),
        "other organization": lambda: person_elsewhere(accounts, "Org B"),
        "no organization": lambda: person_elsewhere(accounts),
        "server token": lambda: "made-up-server-token",
        "signed by the server": lambda: config.generate_token("private")
        if config
        else "private:1:x",
    }[caller]()
    start_private_debate(feed, accounts)
    async with viewer(feed, token) as stranger:
        for extra in ({}, {"replay_from_seq": 0}):
            answer = await stranger.ask("private", **extra)
            assert (answer["type"], answer["data"]["code"]) == ("error", code)
            assert answer["data"]["fatal"] is True
            assert SECRET not in json.dumps(answer) and accounts.org_id not in json.dumps(answer)
        assert not await stranger.hears(feed, "private")


async def test_debate_without_an_organization_is_open(feed, accounts):  # noqa: F811
    feed.run_debate("ownerless", None)
    async with viewer(feed) as visitor:
        assert (await visitor.ask("ownerless"))["type"] != "error"
        assert await visitor.hears(feed, "ownerless")


async def test_another_organizations_debate_looks_like_a_missing_one(feed, accounts):  # noqa: F811
    start_private_debate(feed, accounts)
    async with viewer(feed, person_elsewhere(accounts, "Org B")) as stranger:
        assert await stranger.ask("private") == await stranger.ask("missing")


@pytest.mark.parametrize("bad_id", [None, "", 7, ["private"], {"id": "private"}, "../x", "x" * 129])
async def test_malformed_debate_id(feed, accounts, bad_id):  # noqa: F811
    async with viewer(feed, accounts.sign_ins["jwt"]) as member:
        assert "debate_id" in (await member.ask(bad_id))["data"]["message"]


async def test_refused_request_ends_the_earlier_one(feed, accounts):  # noqa: F811
    feed.run_debate("ownerless", None)
    start_private_debate(feed, accounts)
    async with viewer(feed) as visitor:
        await visitor.ask("ownerless")
        await visitor.ask("private")
        assert not await visitor.hears(feed, "ownerless")


async def test_switching_debates_while_the_first_is_checked_again(
    feed, checks_every_moment, monkeypatch
):
    feed.run_debate("ownerless", None)
    feed.run_debate("second", None)
    async with viewer(feed) as visitor:
        await visitor.ask("ownerless")

        def slow_check(_, debate_id, known_org):
            time.sleep(0.4)
            return watch_access._NOT_FOUND if debate_id == "ownerless" else ""

        monkeypatch.setattr(DebateWatch, "_check", slow_check)
        await asyncio.sleep(0.2)
        assert (await visitor.ask("second"))["type"] != "error"
        assert await visitor.hears(feed, "second")


async def test_accounts_that_cannot_be_read(feed, accounts):  # noqa: F811
    start_private_debate(feed, accounts)
    accounts.sql("ALTER TABLE users RENAME TO users_gone")
    async with viewer(feed, accounts.sign_ins["jwt"]) as member:
        answer = (await member.ask("private"))["data"]
        assert (answer["code"], answer["fatal"]) == (503, False)
        assert await member.closed() == 1013


async def test_nomic_loop_is_open_and_its_folder_is_not_shown(feed):
    notices = []
    feed.server._emitter.subscribe(notices.append)
    feed.server.register_loop("nomic-1", "A loop", path="/made/up/folder")
    async with viewer(feed) as visitor:
        listed = await visitor.next("loop_list")
        assert [loop["loop_id"] for loop in listed["data"]["loops"]] == ["nomic-1"]
        assert (await visitor.ask("nomic-1"))["type"] != "error"
    assert "/made/up/folder" not in json.dumps([listed, *(n.to_dict() for n in notices)])


class TestStoredDebates:
    """Only the main feed has the store of finished debates."""

    async def ask(self, feed, token=None):
        async with viewer(feed, token) as someone:
            answer = await someone.ask("private")
            return answer["data"].get("code", "open")

    async def test_the_stored_owner_decides(self, main_feed, accounts):  # noqa: F811
        main_feed.run_debate("private", None)
        main_feed.storage.save_dict({"id": "private", "task": "?"}, org_id=accounts.org_id)
        stranger = person_elsewhere(accounts, "Org B")
        assert await self.ask(main_feed) == 401
        assert await self.ask(main_feed, stranger) == 404
        assert await self.ask(main_feed, accounts.sign_ins["jwt"]) == "open"

        main_feed.storage.set_public("private", True)
        assert await self.ask(main_feed) == await self.ask(main_feed, stranger) == "open"

    async def test_debate_stored_without_an_organization(self, main_feed):
        main_feed.storage.save_dict({"id": "private", "task": "?"})
        assert await self.ask(main_feed) == "open"

    async def test_owner_that_cannot_be_read(self, main_feed, accounts):  # noqa: F811
        main_feed.run_debate("private", None)
        main_feed.server._storage = MagicMock()
        main_feed.server._storage.get_read_access.side_effect = ConnectionError
        for token in (None, accounts.sign_ins["jwt"]):
            assert await self.ask(main_feed, token) == 503

    @pytest.mark.parametrize("has_owner", [True, False])
    async def test_debate_running_for_over_an_hour(self, main_feed, accounts, has_owner):  # noqa: F811
        started, failing = threading.Event(), threading.Event()

        def run_until_it_fails(*_, **__):
            started.set()
            failing.wait(10)
            raise RuntimeError("made-up failure")

        factory = MagicMock()
        factory.create_arena.side_effect = run_until_it_fails
        controller = DebateController(factory, main_feed.server._emitter)
        config = DebateConfig(question="?", org_id=accounts.org_id if has_owner else None)
        main_feed.run_debate("private", config.org_id)
        running = asyncio.create_task(
            asyncio.to_thread(controller._run_debate, config, "private"),
        )
        assert await asyncio.to_thread(started.wait, 5)
        get_state_manager().get_debate("private").start_time -= 62 * 60
        assert get_state_manager().cleanup_stale_debates() == 1

        member, stranger = accounts.sign_ins["jwt"], person_elsewhere(accounts, "Org B")
        assert await self.ask(main_feed, member) == "open"
        assert await self.ask(main_feed, stranger) == (404 if has_owner else "open")
        failing.set()
        await running
        assert await self.ask(main_feed, member) == 404

    async def test_member_gets_what_they_missed(self, main_feed, accounts):  # noqa: F811
        start_private_debate(main_feed, accounts)
        say(main_feed, "private", SECRET)
        async with viewer(main_feed, accounts.sign_ins["jwt"]) as member:
            assert (await member.ask("private", replay_from_seq=0))["data"]["replayed_count"] == 2


class TestWhileConnected:
    """The access is checked again every few minutes, and the connection closed when it ends."""

    @pytest.mark.parametrize("sign_in", ["jwt", "key"])
    @pytest.mark.parametrize(
        "change",
        [
            lambda a: a.store.remove_user_from_org(a.user_id),
            lambda a: a.store.update_user(a.user_id, is_active=False),
        ],
        ids=["removed from the organization", "deactivated"],
    )
    async def test_account(self, feed, accounts, checks_every_moment, sign_in, change):  # noqa: F811
        start_private_debate(feed, accounts)
        async with viewer(feed, accounts.sign_ins[sign_in]) as member:
            await member.ask("private")
            await asyncio.sleep(0.3)
            assert await member.hears(feed, "private")
            change(accounts)
            assert await member.closed() == 1008
        assert not feed.server._client_subscriptions

    async def test_signed_out(self, feed, accounts, checks_every_moment):  # noqa: F811
        start_private_debate(feed, accounts)
        async with viewer(feed, accounts.sign_ins["jwt"]) as member:
            await member.ask("private")
            get_token_blacklist().revoke_token(accounts.sign_ins["jwt"])
            assert await member.closed() == 1008

    async def test_expired_key(self, feed, accounts, checks_every_moment):  # noqa: F811
        start_private_debate(feed, accounts)
        async with viewer(feed, API_KEY) as member:
            await member.ask("private")
            yesterday = datetime.now(timezone.utc) - timedelta(days=1)
            accounts.store.update_user(accounts.user_id, api_key_expires_at=yesterday)
            assert await member.closed() == 1008

    async def test_accounts_that_cannot_be_read(self, feed, accounts, checks_every_moment):  # noqa: F811
        start_private_debate(feed, accounts)
        async with viewer(feed, accounts.sign_ins["jwt"]) as member:
            await member.ask("private")
            accounts.sql("ALTER TABLE users RENAME TO users_gone")
            assert await member.closed() == 1013

    async def test_debate_made_private(self, main_feed, accounts, checks_every_moment):  # noqa: F811
        main_feed.storage.save_dict({"id": "private", "task": "?"}, org_id=accounts.org_id)
        main_feed.storage.set_public("private", True)
        async with viewer(main_feed) as visitor:
            await visitor.ask("private")
            assert await visitor.hears(main_feed, "private")
            main_feed.storage.set_public("private", False)
            assert await visitor.closed() == 1008

    async def test_debate_the_server_no_longer_lists(self, feed, accounts, checks_every_moment):  # noqa: F811
        start_private_debate(feed, accounts)
        async with viewer(feed, accounts.sign_ins["jwt"]) as member:
            await member.ask("private")
            feed.forget_debate("private")
            await asyncio.sleep(0.3)
            assert await member.hears(feed, "private")
            accounts.store.remove_user_from_org(accounts.user_id)
            assert await member.closed() == 1008


async def test_combined_feed_reads_the_sign_in_from_the_address(
    tmp_path,
    accounts,  # noqa: F811
    server_token,
):
    async with running(CombinedFeed(tmp_path)) as feed:
        start_private_debate(feed, accounts)
        address = feed.url
        for token, answer in ((accounts.sign_ins["jwt"], "sync"), ("made.up.token", "error")):
            feed.url = f"{address}?token={token}"
            async with viewer(feed) as someone:
                assert (await someone.ask("private"))["type"] == answer


async def test_combined_server_records_the_organization(tmp_path, accounts):  # noqa: F811
    debates = get_active_debates()
    before = set(debates)
    await start_debate(tmp_path, accounts.sign_ins["jwt"])
    (started,) = set(debates) - before
    assert debates.pop(started)["org_id"] == accounts.org_id
