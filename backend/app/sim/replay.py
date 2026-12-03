"""Plays the shift through the rule engine in simulated time.

``speed`` is simulated seconds per real second: at 60x one shift hour takes one real
minute and the whole 12-hour shift about 12 minutes. ``run`` waits between evaluations
so flags appear the way they would on a live site, only faster. ``step_to`` jumps ahead
with no waiting (tests, ``make evaluate``, and the study's precomputed flag set).
"""

from __future__ import annotations

import asyncio
import inspect
from datetime import datetime
from typing import Any, Awaitable, Callable

from app.models import Flag
from app.rules.engine import RuleEngine

OnFlags = Callable[[list[Flag]], Any]


class Replay:
    def __init__(self, engine: RuleEngine, speed: float = 60.0,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if speed <= 0:
            raise ValueError("speed must be positive")
        self.engine = engine
        self.speed = speed
        self._sleep = sleep
        self.running = False

    @property
    def now(self) -> datetime:
        """The simulated time the replay has reached."""
        return self.engine.now

    @property
    def finished(self) -> bool:
        return self.engine.next_time() is None

    def step_to(self, t: datetime) -> list[Flag]:
        return self.engine.advance_to(t)

    async def run(self, on_flags: OnFlags | None = None) -> None:
        """Advance in simulated time until the shift ends or ``pause`` is called.
        ``on_flags`` (sync or async) receives each batch of newly raised flags."""
        self.running = True
        try:
            while self.running and (nxt := self.engine.next_time()) is not None:
                wait = (nxt - self.engine.now).total_seconds() / self.speed
                if wait > 0:
                    await self._sleep(wait)
                if not self.running:
                    break
                new = self.engine.advance_to(nxt)
                if new and on_flags is not None:
                    result = on_flags(new)
                    if inspect.isawaitable(result):
                        await result
        finally:
            self.running = False

    def pause(self) -> None:
        """Stop after the current wait; ``run`` again to resume from the same time."""
        self.running = False

    def reset(self) -> None:
        """Pause and go back to the start of the shift with no flags."""
        self.pause()
        self.engine.reset()
