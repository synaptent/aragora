"""Each live feed event reaches only the clients watching its debate."""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from aragora.events.context import get_current_stream_debate_id, streaming_debate_context
from aragora.events.types import StreamEvent, StreamEventType
from aragora.server.debate_controller import DebateController
from aragora.server.debate_factory import DebateConfig
from aragora.server.stream.arena_hooks import wrap_agent_for_streaming
from aragora.server.stream.broadcaster import WebSocketBroadcaster
from aragora.server.stream.debate_stream_server import DebateStreamServer
from aragora.server.stream.emitter import SyncEventEmitter
from aragora.server.stream.servers import AiohttpUnifiedServer


def _message(debate_id: str, text: str) -> StreamEvent:
    return StreamEvent(
        type=StreamEventType.AGENT_MESSAGE, data={"content": text}, loop_id=debate_id
    )


def _received(client) -> list[dict]:
    events: list[dict] = []
    for call in client.send.call_args_list:
        payload = json.loads(call.args[0])
        events.extend(payload if isinstance(payload, list) else [payload])
    return events


def _texts(client) -> list[str]:
    return [event["data"].get("content") for event in _received(client)]


class _StreamServerFeed:
    """The feed of the main server (port 8765)."""

    def __init__(self) -> None:
        self.server = DebateStreamServer()

    def watch(self, debate_id, **send):
        client = AsyncMock()
        client.send = AsyncMock(**send)
        self.server.clients.add(client)
        if debate_id is not None:
            self.server._client_subscriptions[id(client)] = debate_id
        return client


class _BroadcasterFeed:
    """The reusable broadcaster."""

    def __init__(self) -> None:
        self.server = WebSocketBroadcaster()

    def watch(self, debate_id, **send):
        client = MagicMock()
        client.send = AsyncMock(**send)
        client._bound_loop_id = debate_id
        self.server.client_manager.add_client(client)
        return client


@pytest.fixture(params=[_StreamServerFeed, _BroadcasterFeed], ids=["stream", "broadcaster"])
def feed(request):
    return request.param()


class TestBatchIsolation:
    @pytest.mark.asyncio
    async def test_mixed_batch_is_split_by_debate(self, feed):
        viewer_a, viewer_b = feed.watch("debate-a"), feed.watch("debate-b")
        bystander, connected_only = feed.watch("debate-c"), feed.watch(None)

        await feed.server.broadcast_batch(
            [_message("debate-a", "a1"), _message("debate-b", "b1"), _message("debate-a", "a2")]
        )

        assert _texts(viewer_a) == ["a1", "a2"]
        assert _texts(viewer_b) == ["b1"]
        bystander.send.assert_not_called()
        connected_only.send.assert_not_called()

    @pytest.mark.asyncio
    async def test_batch_stays_one_json_array(self, feed):
        viewer = feed.watch("debate-a")

        await feed.server.broadcast_batch([_message("debate-b", "b1"), _message("debate-a", "a1")])

        viewer.send.assert_awaited_once()
        payload = json.loads(viewer.send.call_args.args[0])
        assert isinstance(payload, list)
        assert [event["loop_id"] for event in payload] == ["debate-a"]

    @pytest.mark.asyncio
    async def test_event_without_a_debate_is_withheld(self, feed):
        viewer, connected_only = feed.watch("debate-a"), feed.watch(None)
        unlabelled = StreamEvent(
            type=StreamEventType.MEMORY_RECALL, data={"query": "private question"}
        )

        await feed.server.broadcast(unlabelled)
        await feed.server.broadcast_batch([unlabelled, _message("debate-a", "a1")])
        await feed.server.broadcast_batch([unlabelled])

        assert _texts(viewer) == ["a1"]
        connected_only.send.assert_not_called()

    @pytest.mark.asyncio
    async def test_loop_notices_still_reach_everyone(self, feed):
        viewer, connected_only = feed.watch("debate-a"), feed.watch(None)
        notices = [
            StreamEvent(type=StreamEventType.LOOP_REGISTER, data={"loop_id": "nomic-1"}),
            StreamEvent(type=StreamEventType.LOOP_UNREGISTER, data={"loop_id": "nomic-1"}),
        ]

        await feed.server.broadcast_batch(notices)

        for client in (viewer, connected_only):
            assert [e["type"] for e in _received(client)] == ["loop_register", "loop_unregister"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad_id", [["debate-a"], {"id": "debate-a"}, 7])
    async def test_client_with_a_malformed_debate_id_does_not_stop_the_feed(self, feed, bad_id):
        malformed, viewer = feed.watch(bad_id), feed.watch("debate-a")

        await feed.server.broadcast_batch([_message("debate-a", "a1")])

        assert _texts(viewer) == ["a1"]
        malformed.send.assert_not_called()

    @pytest.mark.asyncio
    async def test_dropped_client_loses_its_subscription(self):
        """A later connection can reuse the same id(), so the entry must not survive."""
        feed = _StreamServerFeed()
        dropped = feed.watch("debate-a", side_effect=ConnectionError("gone"))

        await feed.server.broadcast_batch([_message("debate-a", "a1")])

        assert dropped not in feed.server.clients
        assert id(dropped) not in feed.server._client_subscriptions


class TestUnifiedServerDrainLoop:
    @pytest.mark.asyncio
    async def test_only_watchers_receive_events(self):
        server = AiohttpUnifiedServer(port=0)
        viewer_a, viewer_b, connected_only = object(), object(), object()
        server.clients = {viewer_a, viewer_b, connected_only}
        server._client_subscriptions = {id(viewer_a): "debate-a", id(viewer_b): "debate-b"}
        sent: list[tuple[list, dict]] = []

        async def send_many(clients, message):
            sent.append((clients, json.loads(message)))
            server._running = len(sent) < 3
            return len(clients), []

        server._timeout_sender = SimpleNamespace(send_many=send_many)
        server._emitter.emit(StreamEvent(type=StreamEventType.MEMORY_RECALL, data={"query": "x"}))
        server._emitter.emit(_message("debate-a", "a1"))
        server._emitter.emit(StreamEvent(type=StreamEventType.LOOP_REGISTER, data={}))
        server._running = True

        await asyncio.wait_for(server._drain_loop(), timeout=5)

        assert sent[0][0] == []
        assert sent[1][0] == [viewer_a]
        assert set(sent[2][0]) == {viewer_a, viewer_b, connected_only}


class TestEventLabels:
    def test_running_debate_wins_over_the_emitter_default(self):
        emitter = SyncEventEmitter(loop_id="default")
        with streaming_debate_context("debate-a"):
            emitter.emit(StreamEvent(type=StreamEventType.BELIEF_CONVERGED, data={}))
            emitter.emit(_message("debate-b", "keeps its own id"))
        emitter.emit(StreamEvent(type=StreamEventType.BELIEF_CONVERGED, data={}))

        assert [e.loop_id for e in emitter.drain()] == ["debate-a", "debate-b", "default"]
        assert get_current_stream_debate_id() == ""

    def test_emit_sync_uses_the_id_viewers_subscribe_to(self):
        emitter = SyncEventEmitter()
        with streaming_debate_context("adhoc_1234"):
            emitter.emit_sync("debate_early_terminated", debate_id="internal-uuid", reason="done")
        emitter.emit_sync("debate_early_terminated", debate_id="standalone", reason="done")

        assert [e.loop_id for e in emitter.drain()] == ["adhoc_1234", "standalone"]

    @pytest.mark.asyncio
    async def test_label_follows_tasks_and_worker_threads(self):
        emitter = SyncEventEmitter()

        def emit() -> None:
            emitter.emit(StreamEvent(type=StreamEventType.MEMORY_RECALL, data={}))

        async def emit_async() -> None:
            emit()

        loop = asyncio.get_running_loop()
        handed_over = threading.Event()
        futures = []

        def debate_thread() -> None:
            with streaming_debate_context("debate-a"):
                futures.append(asyncio.run_coroutine_threadsafe(emit_async(), loop))
            handed_over.set()

        with streaming_debate_context("debate-a"):
            task = asyncio.create_task(emit_async())
        await task
        with streaming_debate_context("debate-a"):
            await asyncio.to_thread(emit)
        threading.Thread(target=debate_thread).start()
        await asyncio.to_thread(handed_over.wait, 5)
        await asyncio.wrap_future(futures[0])

        assert [e.loop_id for e in emitter.drain()] == ["debate-a"] * 3

    @pytest.mark.asyncio
    async def test_token_events_name_their_debate(self):
        emitter = SyncEventEmitter(loop_id="debate-started-later")

        class _Agent:
            name = "claude"

            async def generate(self, prompt, context=None):
                return ""

            async def generate_stream(self, prompt, context=None):
                yield "private "
                yield "text"

        agent = wrap_agent_for_streaming(_Agent(), emitter, "debate-a")
        assert await agent.generate("question") == "private text"

        events = emitter.drain()
        assert {"token_start", "token_delta", "token_end"} <= {e.type.value for e in events}
        assert {e.loop_id for e in events} == {"debate-a"}


class TestConcurrentDebates:
    """Two debates share the server's emitter, as they do in production."""

    def _controller(self, server: DebateStreamServer, both_running: threading.Barrier):
        def create_arena(config, event_hooks=None, stream_wrapper=None):
            async def run():
                both_running.wait(timeout=10)
                server.emitter.emit(
                    StreamEvent(
                        type=StreamEventType.MEMORY_RECALL, data={"content": config.question}
                    )
                )
                server.emitter.emit_sync(
                    "debate_early_terminated",
                    debate_id=f"internal-{config.debate_id}",
                    content=config.question,
                )
                if config.question == "fails":
                    raise RuntimeError("agent crashed")
                return SimpleNamespace(
                    final_answer=config.question,
                    consensus_reached=True,
                    confidence=0.9,
                    grounded_verdict=None,
                    status="consensus_reached",
                    agent_failures={},
                    participants=["a", "b"],
                    rounds_used=1,
                    messages=[],
                )

            return SimpleNamespace(run=run, protocol=SimpleNamespace(timeout_seconds=0))

        factory = MagicMock()
        factory.create_arena.side_effect = create_arena
        elo = MagicMock()
        elo.get_leaderboard.return_value = []
        return DebateController(factory=factory, emitter=server.emitter, elo_system=elo)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("question_b", ["question b", "fails"])
    async def test_viewers_and_replay_see_only_their_own_debate(self, question_b):
        feed = _StreamServerFeed()
        server = feed.server
        viewers = {name: feed.watch(name) for name in ("debate-a", "debate-b")}
        connected_only = feed.watch(None)
        questions = {"debate-a": "question a", "debate-b": question_b}
        controller = self._controller(server, threading.Barrier(2))

        with (
            patch.object(controller, "_generate_debate_receipt"),
            patch.object(controller, "_collect_agent_calibration", return_value={}),
        ):
            threads = [
                threading.Thread(
                    target=controller._run_debate,
                    args=(
                        DebateConfig(
                            question=question, agents_str="a,b", rounds=1, debate_id=debate_id
                        ),
                        debate_id,
                    ),
                )
                for debate_id, question in questions.items()
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                await asyncio.to_thread(thread.join, 30)

        events = server.emitter.drain()
        assert {e.loop_id for e in events} == {"debate-a", "debate-b"}
        await server.broadcast_batch(events)

        for debate_id, viewer in viewers.items():
            live = _received(viewer)
            replayed = [json.loads(e) for e in server._replay_buffer.replay_since(debate_id, 0)]
            for seen in (live, replayed):
                assert {e["loop_id"] for e in seen} == {debate_id}
                texts = {e["data"]["content"] for e in seen if "content" in e["data"]}
                assert texts == {questions[debate_id]}
            last = "error" if questions[debate_id] == "fails" else "leaderboard_update"
            assert {"memory_recall", "debate_early_terminated", last} <= {e["type"] for e in live}
        connected_only.send.assert_not_called()

    def test_unified_server_labels_its_debate_thread(self):
        server = AiohttpUnifiedServer(port=0)
        seen = []
        with patch(
            "aragora.server.stream.servers.execute_debate_thread",
            side_effect=lambda **kwargs: seen.append(
                (kwargs["debate_id"], get_current_stream_debate_id())
            ),
        ):
            server._execute_debate_thread("debate-a", "question", "a,b", 1, "majority", None)

        assert seen == [("debate-a", "debate-a")]
