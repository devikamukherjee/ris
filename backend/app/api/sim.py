"""Simulation control and the live event stream."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.api.deps import get_sim
from app.api.schemas import SimStatus
from app.sim.service import Broadcaster, SimError, SimService

router = APIRouter(tags=["simulation"])

KEEPALIVE_S = 15.0


def _control_error(exc: SimError) -> HTTPException:
    return HTTPException(409, str(exc))


@router.get("/sim", response_model=SimStatus)
def sim_status(sim: SimService = Depends(get_sim)) -> dict:
    return sim.status()


@router.post("/sim/start", response_model=SimStatus)
async def sim_start(speed: Optional[float] = Query(None, gt=0, le=10000), sim: SimService = Depends(get_sim)) -> dict:
    """Start or resume the replay. ``speed`` = simulated seconds per real second."""
    try:
        await sim.start(speed)
    except SimError as exc:
        raise _control_error(exc) from None
    return sim.status()


@router.post("/sim/pause", response_model=SimStatus)
async def sim_pause(sim: SimService = Depends(get_sim)) -> dict:
    await sim.pause()
    return sim.status()


@router.post("/sim/reset", response_model=SimStatus)
async def sim_reset(sim: SimService = Depends(get_sim)) -> dict:
    """Back to the start of the shift. Flags and decisions of the current run are
    cleared; the audit log keeps them."""
    await sim.reset()
    return sim.status()


@router.post("/sim/advance", response_model=SimStatus)
def sim_advance(minutes: float = Query(gt=0, le=24 * 60), sim: SimService = Depends(get_sim)) -> dict:
    """Jump ahead while paused (demos). Flags raised on the way are stored as usual."""
    try:
        sim.advance(minutes)
    except SimError as exc:
        raise _control_error(exc) from None
    return sim.status()


def format_sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


async def event_stream(broadcaster: Broadcaster, initial: dict, is_disconnected,
                       keepalive_s: float = KEEPALIVE_S) -> AsyncIterator[str]:
    """Server-sent events: ``sim`` (status), ``flag`` (new flag), ``decision``. A comment
    line every ``keepalive_s`` keeps proxies from closing an idle connection."""
    queue = broadcaster.subscribe()
    try:
        yield format_sse("sim", initial)
        while not await is_disconnected():
            try:
                event, data = await asyncio.wait_for(queue.get(), timeout=keepalive_s)
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                continue
            yield format_sse(event, data)
    finally:
        broadcaster.unsubscribe(queue)


@router.get("/stream")
async def stream(request: Request, sim: SimService = Depends(get_sim)) -> StreamingResponse:
    """Live updates as server-sent events (``text/event-stream``)."""
    initial = json.loads(SimStatus(**sim.status()).model_dump_json())
    return StreamingResponse(event_stream(sim.broadcaster, initial, request.is_disconnected),
                             media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
