"""Shift handover: the facts a brief is written from, as of the current simulated time.

M4 adds an AI-written brief on top (``brief``), validated against these facts. Until
then, and whenever the LLM is unavailable, this structured list is the handover.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from app.api.deps import OPEN_STATUSES, flag_sort_key, get_session, get_sim, open_flag_counts, rule_title
from app.api.schemas import Handover
from app.models import Decision, DecisionAction, Flag, Permit
from app.sim.service import SimService

router = APIRouter(tags=["handover"])

# Dismissals and escalations matter most to the next shift.
DECISION_ORDER = {DecisionAction.escalate: 0, DecisionAction.dismiss: 1, DecisionAction.request_retest: 2,
                  DecisionAction.confirm: 3}


def build_handover(session: Session, sim: SimService) -> dict:
    now = sim.now
    counts = open_flag_counts(session)
    open_flags = sorted(session.exec(select(Flag).where(Flag.status.in_(OPEN_STATUSES))), key=flag_sort_key)
    permits = session.exec(select(Permit).where(Permit.valid_from <= now).order_by(Permit.valid_to, Permit.id))

    def permit_item(p: Permit) -> dict:
        return {"permit_id": p.id, "type": p.type, "area_id": p.area_id, "description": p.description,
                "valid_to": p.valid_to, "open_flags": counts.get(p.id, 0)}

    continuing, ended = [], []
    for p in permits:
        (continuing if p.valid_to >= now else ended).append(permit_item(p))
    decisions = sorted(session.exec(select(Decision)), key=lambda d: (DECISION_ORDER[d.action], d.decided_at, d.id))
    status = {f.id: f.status for f in session.exec(select(Flag))}
    return {
        "sim_time": now,
        "open_risks": [{"flag_id": f.id, "rule_title": rule_title(f.rule_id), "permit_ids": f.permit_ids,
                        "severity": f.severity, "status": f.status, "created_at": f.created_at} for f in open_flags],
        "continuing_permits": continuing,
        "ended_permits": ended,
        "decisions": [{**d.model_dump(), "flag_status": status.get(d.flag_id)} for d in decisions],
        "brief": None,
    }


@router.get("/handover", response_model=Handover)
def handover(session: Session = Depends(get_session), sim: SimService = Depends(get_sim)) -> dict:
    """Open risks first, then permits continuing past now, then decisions (escalations
    and dismissals first). Every item names its flag and permit IDs."""
    return build_handover(session, sim)
