"""The server-sent-event wire: ``frame`` formats one frame, ``_live_frames`` is one subscriber's stream.

Moved out of the hosted routes so the local app serves the same wire. The hosted ``routes`` keeps a wrapper that passes its own
tunables at call time (a test that patches them there is honoured).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, AsyncIterator

from fastapi import HTTPException

log = logging.getLogger("agents_office.live")

HEARTBEAT_S = 15.0
PRESENCE_EVERY_S = 5.0   # a connection touches this often; the online window is 15 s
MEMBER_RECHECK_S = 60.0  # a tenant-world member's live memberships are read again this often (the front door's cache TTL)

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    # A buffered SSE stream fails as "the office never updates" rather than as an error, so disable buffering for any proxy in front.
    "X-Accel-Buffering": "no",
}


def frame(kind: str, payload: dict) -> str:
    head = f"event: {kind}\n"
    if kind in ("stats", "heartbeat") and "now" not in payload:
        payload = {**payload, "now": int(time.time() * 1000)}   # the world clock rides on every frame that repeats (worldclock.js)
    if kind in ("delta", "snapshot"):
        if "cursor" in payload:       # live: the opaque per-view cursor the browser returns as Last-Event-ID
            head += f"id: {payload['cursor']}\n"
        elif "seq" in payload:        # the fictional stress source keeps its plain counter
            head += f"id: {payload['seq']}\n"
    return head + "data: " + json.dumps(payload, separators=(",", ":")) + "\n\n"


async def _live_frames(hub: Any, access: Any, last_event_id: str | None, on_beat=None, player_id: str = "", person: str = "",
                       recheck=None, *, heartbeat_s: float | None = None, presence_every_s: float | None = None,
                       member_recheck_s: float | None = None) -> AsyncIterator[str]:
    heartbeat_s = HEARTBEAT_S if heartbeat_s is None else heartbeat_s
    presence_every_s = PRESENCE_EVERY_S if presence_every_s is None else presence_every_s
    member_recheck_s = MEMBER_RECHECK_S if member_recheck_s is None else member_recheck_s
    q = hub.subscribe(access, last_event_id, player_id=player_id, person=person) if player_id else hub.subscribe(access, last_event_id)
    loop = asyncio.get_running_loop()
    try:
        yield "retry: 3000\n\n"
        last_sent = next_beat = next_check = loop.time()
        while True:
            if recheck is not None and loop.time() - next_check >= member_recheck_s:
                next_check = loop.time()
                try:
                    hub.update_member(q, await recheck())   # lost membership closes that area's view here; losing all of them ends the stream
                except HTTPException:
                    return
                except Exception:  # noqa: BLE001 - a lookup hiccup keeps the stream; the next check tries again
                    log.info("member recheck failed", exc_info=True)
            # Connection presence is scheduled by the clock, not by silence: a stream that receives frames all the time must
            # still touch well inside the online window. ``on_beat`` throttles itself and never raises.
            wait = heartbeat_s - (loop.time() - last_sent)
            if on_beat is not None:
                wait = min(wait, max(0.0, next_beat - loop.time()))
            try:
                kind, payload = await asyncio.wait_for(q.get(), max(0.0, wait))
            except asyncio.TimeoutError:
                kind = None
            if on_beat is not None and loop.time() >= next_beat:
                next_beat = loop.time() + presence_every_s
                if await on_beat():   # truthy: the player was kicked, this stream ends (the tab reconnects into a 403)
                    return
            if kind is None:
                if loop.time() - last_sent >= heartbeat_s:
                    last_sent = loop.time()
                    yield frame("heartbeat", {})
                continue
            if kind == "close":
                return
            last_sent = loop.time()
            yield frame(kind, payload)
    finally:
        hub.unsubscribe(q)
