"""Unit tests for workbench.jobs.event_bus and workbench.api.routes_events SSE streaming."""
from __future__ import annotations

import asyncio
import json
import queue
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from workbench.api.routes_events import event_stream
from workbench.jobs.event_bus import EventBus, _enqueue_async_drop_oldest


class EventBusUnitTests(unittest.TestCase):
    def test_publish_increments_seq_copies_payload_and_respects_max_history(self):
        bus = EventBus(max_history=3)
        payload = {"k": "v1"}
        e1 = bus.publish("custom", payload)
        payload["k"] = "mutated"
        e2 = bus.publish("custom", {"k": "v2"})
        e3 = bus.publish("custom", {"k": "v3"})
        e4 = bus.publish("custom", {"k": "v4"})

        self.assertEqual([e1["seq"], e2["seq"], e3["seq"], e4["seq"]], [1, 2, 3, 4])
        self.assertEqual(e1["data"]["k"], "v1")
        self.assertIn("ts", e1)
        self.assertIn("epoch", e1)

        recent = bus.recent_events(limit=10)
        self.assertEqual([e["seq"] for e in recent], [2, 3, 4])

    def test_emit_log_truncates_message_calls_sink_and_swallows_sink_errors(self):
        recorded: list[dict] = []

        def ok_sink(**kwargs):
            recorded.append(kwargs)

        bus = EventBus(log_sink=ok_sink)
        long_msg = "x" * 1500
        evt = bus.emit_log(long_msg, level="warn", email="Alice@Example.com", task_id="t-1")

        self.assertEqual(evt["type"], "log")
        self.assertEqual(len(evt["data"]["message"]), 1000)
        self.assertEqual(evt["data"]["level"], "warn")
        self.assertEqual(evt["data"]["email"], "Alice@Example.com")
        self.assertEqual(evt["data"]["task_id"], "t-1")
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0]["message"], "x" * 1000)
        self.assertEqual(recorded[0]["task_id"], "t-1")

        # Sink failure must not break emit_log
        def bad_sink(**_kwargs):
            raise RuntimeError("disk full")

        bus2 = EventBus(log_sink=bad_sink)
        evt2 = bus2.emit_log("still works", level="error")
        self.assertEqual(evt2["data"]["message"], "still works")

    def test_recent_events_filters_and_preserves_chronological_order(self):
        bus = EventBus()
        bus.emit_log("m1", level="info", email="A@test.com", task_id="t1")
        bus.publish("task_updated", {"email": "a@test.com", "task_id": "t1"})
        bus.emit_log("m2", level="ERROR", email="a@test.com", task_id="t1")
        bus.emit_log("m3", level="error", email="b@test.com", task_id="t2")
        bus.emit_log("m4", level="error", email="A@TEST.COM", task_id="t1")

        filtered = bus.recent_events(event_type="log", email="a@test.com", task_id="t1", level="error", limit=10)
        self.assertEqual([e["data"]["message"] for e in filtered], ["m2", "m4"])

        limited = bus.recent_events(event_type="log", email="a@test.com", task_id="t1", level="error", limit=1)
        self.assertEqual([e["data"]["message"] for e in limited], ["m4"])

    def test_sync_subscribe_drop_oldest_and_unsubscribe(self):
        bus = EventBus()
        q = bus.subscribe(maxsize=2)
        bus.publish("ev", {"n": 1})
        bus.publish("ev", {"n": 2})
        # Queue is full -> publishing 3rd drops oldest (n=1) and keeps (2, 3)
        bus.publish("ev", {"n": 3})

        got = [q.get_nowait()["data"]["n"], q.get_nowait()["data"]["n"]]
        self.assertEqual(got, [2, 3])
        self.assertTrue(q.empty())

        bus.unsubscribe(q)
        bus.publish("ev", {"n": 4})
        with self.assertRaises(queue.Empty):
            q.get_nowait()

    def test_async_subscribe_cross_thread_drop_oldest_and_unsubscribe(self):
        bus = EventBus()

        async def scenario():
            aq, unsub = bus.subscribe_async(maxsize=2)
            # Publish 3 events from a worker thread while loop is idle so queue overflows and drops oldest
            published_all = threading.Event()

            def producer():
                bus.publish("job", {"n": 1})
                bus.publish("job", {"n": 2})
                bus.publish("job", {"n": 3})
                published_all.set()

            t = threading.Thread(target=producer)
            t.start()
            t.join(timeout=5)
            self.assertTrue(published_all.is_set())
            # Yield once so scheduled call_soon_threadsafe callbacks execute on this loop
            await asyncio.sleep(0)

            items = []
            while not aq.empty():
                items.append(aq.get_nowait()["data"]["n"])
            self.assertEqual(items, [2, 3])

            unsub()
            bus.publish("job", {"n": 4})
            await asyncio.sleep(0)
            self.assertTrue(aq.empty())

        asyncio.run(scenario())

    def test_async_enqueue_helper_and_stale_closed_loop_pruning(self):
        bus = EventBus()
        closed_loop = asyncio.new_event_loop()
        try:
            async def register():
                return bus.subscribe_async(maxsize=1)

            aq, _unsub = closed_loop.run_until_complete(register())
            _enqueue_async_drop_oldest(aq, {"seq": 1})
            _enqueue_async_drop_oldest(aq, {"seq": 2})
            self.assertEqual(aq.get_nowait()["seq"], 2)
        finally:
            closed_loop.close()

        self.assertEqual(len(bus._async_subscribers), 1)
        # Publishing after loop is closed must not raise and must prune the stale subscriber
        bus.publish("ping", {"ok": True})
        self.assertEqual(len(bus._async_subscribers), 0)

    def test_format_sse_utf8_and_fields(self):
        evt = {"seq": 42, "type": "log", "ts": "12:00:00", "epoch": 1.0, "data": {"message": "中文日志"}}
        formatted = EventBus.format_sse(evt)
        self.assertTrue(formatted.startswith("id: 42\nevent: log\ndata: "))
        self.assertTrue(formatted.endswith("\n\n"))
        data_line = formatted.splitlines()[2].removeprefix("data: ")
        self.assertIn("中文日志", data_line)
        self.assertEqual(json.loads(data_line), evt)


class SseRouteTests(unittest.TestCase):
    def test_sse_stream_sends_hello_events_keepalive_and_cleans_up_on_disconnect(self):
        bus = EventBus()

        async def scenario():
            disconnect_flag = {"done": False}

            class _FakeRequest:
                def __init__(self):
                    self.app = SimpleNamespace(state=SimpleNamespace(runtime=SimpleNamespace(bus=bus)))

                async def is_disconnected(self) -> bool:
                    return disconnect_flag["done"]

            req = _FakeRequest()
            resp = await event_stream(req)  # type: ignore[arg-type]
            self.assertEqual(resp.media_type, "text/event-stream")
            self.assertEqual(resp.headers["Cache-Control"], "no-cache")
            self.assertEqual(resp.headers["X-Accel-Buffering"], "no")
            self.assertEqual(len(bus._async_subscribers), 1)

            agen = resp.body_iterator
            first = await agen.__anext__()
            self.assertEqual(first, 'event: hello\ndata: {"ok":true}\n\n')

            # Publish a real event -> streamed in SSE format
            bus.publish("task_updated", {"task_id": "task-99", "status": "running"})
            second = await agen.__anext__()
            self.assertIn("event: task_updated\n", second)
            self.assertIn('"task_id": "task-99"', second)

            # Simulate timeout -> keepalive frame
            async def _raise_timeout(coro, timeout=None):
                coro.close()
                raise asyncio.TimeoutError()

            with patch("workbench.api.routes_events.asyncio.wait_for", side_effect=_raise_timeout):
                third = await agen.__anext__()
            self.assertEqual(third, ": keepalive\n\n")

            # Disconnect -> generator terminates cleanly and unsubscribes
            disconnect_flag["done"] = True
            with self.assertRaises(StopAsyncIteration):
                await agen.__anext__()
            self.assertEqual(len(bus._async_subscribers), 0)

        asyncio.run(scenario())

    def test_sse_stream_unsubscribes_when_consumer_closes_early(self):
        bus = EventBus()

        async def scenario():
            class _FakeRequest:
                def __init__(self):
                    self.app = SimpleNamespace(state=SimpleNamespace(runtime=SimpleNamespace(bus=bus)))

                async def is_disconnected(self) -> bool:
                    return False

            resp = await event_stream(_FakeRequest())  # type: ignore[arg-type]
            self.assertEqual(len(bus._async_subscribers), 1)
            agen = resp.body_iterator
            hello = await agen.__anext__()
            self.assertIn("event: hello", hello)
            await agen.aclose()
            self.assertEqual(len(bus._async_subscribers), 0)

        asyncio.run(scenario())

    def test_sse_stream_replays_missed_events_after_last_event_id(self):
        bus = EventBus()
        e1 = bus.publish("log", {"message": "first"})
        e2 = bus.publish("task_item", {"task_id": "t-1", "email": "a@b.test", "stage": "步骤2"})
        e3 = bus.publish("task_updated", {"task_id": "t-1", "status": "running"})

        async def scenario():
            class _ReplayRequest:
                def __init__(self):
                    self.app = SimpleNamespace(state=SimpleNamespace(runtime=SimpleNamespace(bus=bus)))
                    self.headers = {"last-event-id": str(e1["seq"])}
                    self.query_params = {}

                async def is_disconnected(self) -> bool:
                    return False

            resp = await event_stream(_ReplayRequest())  # type: ignore[arg-type]
            agen = resp.body_iterator
            hello = await agen.__anext__()
            self.assertIn("event: hello", hello)
            replayed_1 = await agen.__anext__()
            replayed_2 = await agen.__anext__()
            self.assertIn(f"id: {e2['seq']}\n", replayed_1)
            self.assertIn("event: task_item\n", replayed_1)
            self.assertIn(f"id: {e3['seq']}\n", replayed_2)
            self.assertIn("event: task_updated\n", replayed_2)
            await agen.aclose()
            self.assertEqual(bus.subscriber_count(), 0)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
