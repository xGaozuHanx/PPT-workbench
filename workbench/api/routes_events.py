"""Server-Sent Events (SSE) real-time stream for logs, task updates, and account changes."""
from __future__ import annotations

import asyncio
import weakref

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from .context import WorkbenchRuntime

router = APIRouter(prefix="/api/events", tags=["events"])


@router.get("/stream")
async def event_stream(request: Request):
    rt: WorkbenchRuntime = request.app.state.runtime
    headers = getattr(request, "headers", None)
    query_params = getattr(request, "query_params", None)
    raw_last_id = str(
        (headers.get("last-event-id") if headers is not None else "")
        or (query_params.get("last_event_id") if query_params is not None else "")
        or ""
    ).strip()
    try:
        last_seq = max(0, int(raw_last_id)) if raw_last_id else 0
    except ValueError:
        last_seq = 0

    sub_q, unsubscribe = rt.bus.subscribe_async()
    replay_events = rt.bus.events_after(last_seq, limit=500) if last_seq > 0 else []

    async def generator():
        last_sent_seq = last_seq
        try:
            yield "event: hello\ndata: {\"ok\":true}\n\n"
            for evt in replay_events:
                seq = int(evt.get("seq") or 0)
                if seq > last_sent_seq:
                    last_sent_seq = seq
                    yield rt.bus.format_sse(evt)
            while True:
                if await request.is_disconnected():
                    break
                try:
                    evt = await asyncio.wait_for(sub_q.get(), timeout=15.0)
                    seq = int(evt.get("seq") or 0)
                    if seq and seq <= last_sent_seq:
                        continue
                    if seq:
                        last_sent_seq = seq
                    yield rt.bus.format_sse(evt)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            raise
        finally:
            unsubscribe()

    agen = generator()
    # Safety net: if the client disconnects before ASGI starts iterating `agen`,
    # garbage collection of the unstarted generator still invokes idempotent `unsubscribe()`.
    weakref.finalize(agen, unsubscribe)

    return StreamingResponse(
        agen,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
