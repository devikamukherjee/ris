"""Runs the shift replay behind the API.

- Each new flag is stored with a ``flag_raised`` audit record in the same transaction,
  then published to live subscribers (``GET /stream``).
- Start, pause, advance and reset each leave a ``sim_control`` audit record.
- The latest ``SimRun`` row records how far the replay got. On startup the engine
  replays silently to that point, which rebuilds exactly the flags already stored
  because the engine is deterministic. If the rules config has changed since, or the
  stored flags don't match, it starts a new run instead (and logs why).
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Engine, delete
from sqlmodel import Session, select

from app.audit import canonical, commit_with_audit, sha256, utcnow
from app.fixtures import SiteData
from app.models import AuditRecord, AuditRecordType, Decision, Flag, SimRun
from app.rules.config import EngineConfig
from app.rules.engine import RuleEngine
from app.sim.replay import Replay


class SimError(RuntimeError):
    """A control request that doesn't fit the replay's current state."""


def config_dict(config: EngineConfig) -> dict[str, Any]:
    return {
        "engine": {"tick_s": config.tick_s, "max_gap_s": config.max_gap_s, "rearm_s": config.rearm_s},
        "rules": {rid: {"severity": s.severity.value, **s.params} for rid, s in sorted(config.rules.items())},
    }


def flag_hash(flag: Flag) -> str:
    """Hash of what a flag says (not its ID or status): the key explanations are cached on."""
    content = flag.model_dump(mode="json", exclude={"id", "status"})
    return sha256(canonical(content))


class Broadcaster:
    """Fan-out of live events to ``/stream`` subscribers. ``publish`` is safe from any thread."""

    MAX_QUEUED = 500

    def __init__(self) -> None:
        self._subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self.MAX_QUEUED)
        self._subs.add((asyncio.get_running_loop(), q))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs = {(loop, sub) for loop, sub in self._subs if sub is not q}

    def publish(self, event: str, data: dict[str, Any]) -> None:
        for loop, q in list(self._subs):
            loop.call_soon_threadsafe(self._put, q, (event, data))

    @staticmethod
    def _put(q: asyncio.Queue, item: tuple[str, dict[str, Any]]) -> None:
        if not q.full():  # a client that stops reading misses events rather than stalling the replay
            q.put_nowait(item)

    @property
    def subscribers(self) -> int:
        return len(self._subs)


class SimService:
    def __init__(self, db: Engine, site: SiteData, config: EngineConfig, speed: float):
        self.db = db
        self.config = config
        self.config_hash = sha256(canonical(config_dict(config)))
        earliest = min(p.valid_from for p in site.permits)
        self.engine = RuleEngine(site, config, start=earliest.replace(minute=0, second=0, microsecond=0))
        self.replay = Replay(self.engine, speed)
        self.broadcaster = Broadcaster()
        self.run_id = ""
        self._task: asyncio.Task | None = None
        self._record_config()
        self._restore_or_start_new_run()

    # -- state --
    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def now(self) -> datetime:
        return self.engine.now

    def status(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id, "running": self.running, "finished": self.replay.finished,
            "sim_time": self.engine.now, "speed": self.replay.speed, "shift_start": self.engine.start,
            "shift_end": self.engine.end, "flags_raised": len(self.engine.flags),
        }

    # -- control --
    async def start(self, speed: float | None = None) -> None:
        if self.running:
            return
        if self.replay.finished:
            raise SimError("The shift has finished. Reset to replay it.")
        if speed is not None:
            if speed <= 0:
                raise SimError("speed must be positive")
            self.replay.speed = speed
        self._log_control("start")
        self._task = asyncio.create_task(self._run())
        self._publish_status()

    async def pause(self) -> None:
        if self._task is None or self._task.done():
            self._task = None
            return
        task, self._task = self._task, None
        self.replay.pause()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self._save_position()
        self._log_control("pause")
        self._publish_status()

    def advance(self, minutes: float) -> list[Flag]:
        """Jump ahead instantly (demos and tests). Only while paused."""
        if self.running:
            raise SimError("Pause the replay before jumping ahead.")
        if minutes <= 0:
            raise SimError("minutes must be positive")
        new = self.engine.advance_to(self.engine.now + timedelta(minutes=minutes))
        self._store_flags(new)
        self._save_position()
        self._log_control("advance", minutes=minutes)
        self._publish_status()
        return new

    async def reset(self) -> None:
        await self.pause()
        self._start_new_run("reset requested")

    async def shutdown(self) -> None:
        if self._task is not None:
            task, self._task = self._task, None
            self.replay.pause()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._save_position()

    # -- internals --
    async def _run(self) -> None:
        try:
            await self.replay.run(self._store_flags)
        finally:
            self._save_position()
            if self.replay.finished:
                self._log_control("finished")
                self._publish_status()

    def _store_flags(self, flags: list[Flag]) -> None:
        if not flags:
            return
        with Session(self.db) as s:
            for f in flags:
                # A copy, so the engine's own flag objects never expire with this session.
                s.add(Flag.model_validate(f.model_dump()))
                commit_with_audit(s, AuditRecordType.flag_raised, {
                    "run_id": self.run_id, "flag_hash": flag_hash(f), "flag": f.model_dump(mode="json"),
                })
            run = s.get(SimRun, self.run_id)
            if run is not None:
                run.sim_time = self.engine.now
                s.add(run)
                s.commit()
        for f in flags:
            self.broadcaster.publish("flag", {"flag_id": f.id, "rule_id": f.rule_id, "severity": f.severity.value,
                                              "permit_ids": f.permit_ids, "created_at": f.created_at.isoformat()})

    def _save_position(self) -> None:
        with Session(self.db) as s:
            run = s.get(SimRun, self.run_id)
            if run is not None:
                run.sim_time = self.engine.now
                run.speed = self.replay.speed
                s.add(run)
                s.commit()

    def _restore_or_start_new_run(self) -> None:
        with Session(self.db) as s:
            run = s.exec(select(SimRun).order_by(SimRun.started_at.desc())).first()
            stored = list(s.exec(select(Flag.id).order_by(Flag.id)))
        if run is None:
            self._start_new_run("first start")
            return
        if run.config_hash != self.config_hash:
            self._start_new_run("rules config changed since the last run")
            return
        self.engine.advance_to(run.sim_time)
        if [f.id for f in self.engine.flags] != stored:
            self._start_new_run("stored flags did not match a replay to the saved time")
            return
        self.run_id = run.run_id
        self.replay.speed = run.speed

    def _start_new_run(self, reason: str) -> None:
        self.engine.reset()
        self.run_id = uuid.uuid4().hex[:12]
        with Session(self.db) as s:
            cleared_decisions = s.exec(delete(Decision)).rowcount
            cleared_flags = s.exec(delete(Flag)).rowcount
            s.add(SimRun(run_id=self.run_id, started_at=utcnow(), sim_time=self.engine.now,
                         speed=self.replay.speed, config_hash=self.config_hash))
            commit_with_audit(s, AuditRecordType.sim_control, {
                "action": "new_run", "reason": reason, "run_id": self.run_id, "sim_time": self.engine.now,
                "cleared_flags": cleared_flags, "cleared_decisions": cleared_decisions,
            })
        self._publish_status()

    def _record_config(self) -> None:
        """Log the rules config whenever it differs from the last one logged."""
        with Session(self.db) as s:
            last = s.exec(select(AuditRecord).where(AuditRecord.record_type == AuditRecordType.config_changed)
                          .order_by(AuditRecord.seq.desc())).first()
            if last is None or last.payload.get("config_hash") != self.config_hash:
                commit_with_audit(s, AuditRecordType.config_changed, {
                    "config_hash": self.config_hash, "rules_config": config_dict(self.config),
                })

    def _log_control(self, action: str, **extra: Any) -> None:
        with Session(self.db) as s:
            commit_with_audit(s, AuditRecordType.sim_control, {
                "action": action, "run_id": self.run_id, "sim_time": self.engine.now, "speed": self.replay.speed,
                **extra,
            })

    def _publish_status(self) -> None:
        self.broadcaster.publish("sim", {k: v.isoformat() if isinstance(v, datetime) else v
                                         for k, v in self.status().items()})
