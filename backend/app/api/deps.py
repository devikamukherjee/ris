"""Shared dependencies and lookups for the routers."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from enum import Enum
from typing import TypeVar

from fastapi import HTTPException, Request
from sqlmodel import Session, select

from app.models import Flag, FlagStatus, Permit, Severity, Worker
from app.rules import RULES_BY_ID
from app.sim.service import SimService

E = TypeVar("E", bound=Enum)

SEVERITY_RANK = {Severity.critical: 0, Severity.warning: 1, Severity.info: 2}
OPEN_STATUSES = (FlagStatus.open, FlagStatus.escalated)
NOT_SEEDED = "No site data yet. Run: make seed"


def get_session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as session:
        yield session


def get_sim(request: Request) -> SimService:
    sim = request.app.state.sim
    if sim is None:
        raise HTTPException(409, NOT_SEEDED)
    return sim


def sim_now(request: Request) -> datetime | None:
    sim = request.app.state.sim
    return sim.now if sim is not None else None


def parse_enum_list(raw: str | None, enum: type[E], name: str) -> list[E] | None:
    """``"open,escalated"`` -> [FlagStatus.open, FlagStatus.escalated]; None when absent."""
    if raw is None or not raw.strip():
        return None
    try:
        return [enum(part.strip()) for part in raw.split(",") if part.strip()]
    except ValueError:
        allowed = ", ".join(m.value for m in enum)
        raise HTTPException(422, f"{name} must be a comma-separated list of: {allowed}") from None


def flag_sort_key(f: Flag) -> tuple:
    """Most severe first, then oldest first."""
    return SEVERITY_RANK[f.severity], f.created_at, f.id


def rule_title(rule_id: str) -> str:
    rule = RULES_BY_ID.get(rule_id)
    return rule.title if rule else rule_id


def permit_state(p: Permit, now: datetime | None) -> str:
    if now is None or now < p.valid_from:
        return "not_started"
    return "active" if now <= p.valid_to else "expired"


def permit_out(session: Session, p: Permit, now: datetime | None, open_counts: dict[str, int]) -> dict:
    roles = {w.id: w.role for w in session.exec(select(Worker).where(Worker.id.in_(p.crew)))}
    return {**p.model_dump(), "crew": [{"worker_id": w, "role": roles.get(w)} for w in p.crew],
            "state": permit_state(p, now), "open_flags": open_counts.get(p.id, 0)}


def open_flag_counts(session: Session) -> dict[str, int]:
    counts: dict[str, int] = {}
    for f in session.exec(select(Flag).where(Flag.status.in_(OPEN_STATUSES))):
        for pid in f.permit_ids:
            counts[pid] = counts.get(pid, 0) + 1
    return counts


def flag_summary(session: Session, f: Flag) -> dict:
    first = session.get(Permit, f.permit_ids[0]) if f.permit_ids else None
    return {**f.model_dump(include={"id", "rule_id", "permit_ids", "severity", "detector_confidence", "status",
                                    "created_at"}),
            "rule_title": rule_title(f.rule_id), "area_id": first.area_id if first else None}
