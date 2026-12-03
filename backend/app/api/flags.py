"""Flags: list, detail, and the one way a flag's status changes, a human decision.

There is no endpoint that creates, edits or deletes a flag. Only the rule engine
raises them (through the replay), and only ``POST /flags/{id}/decision`` moves a flag's
status, following ``TRANSITIONS``.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session, select

from app.api.deps import (
    flag_sort_key,
    flag_summary,
    get_session,
    open_flag_counts,
    parse_enum_list,
    permit_out,
    sim_now,
)
from app.api.schemas import DecisionIn, DecisionOut, FlagDetail, FlagSummary
from app.audit import commit_with_audit
from app.models import (
    AuditRecordType,
    Clause,
    Decision,
    DecisionAction,
    DetectionEvent,
    Flag,
    FlagStatus,
    Permit,
    Severity,
)

router = APIRouter(tags=["flags"])

# Status a decision moves a flag to, from each status that still accepts decisions.
# Confirmed and dismissed flags are closed. A re-test request leaves the flag where it is.
TRANSITIONS: dict[FlagStatus, dict[DecisionAction, FlagStatus]] = {
    FlagStatus.open: {
        DecisionAction.confirm: FlagStatus.confirmed,
        DecisionAction.dismiss: FlagStatus.dismissed,
        DecisionAction.escalate: FlagStatus.escalated,
        DecisionAction.request_retest: FlagStatus.open,
    },
    FlagStatus.escalated: {
        DecisionAction.confirm: FlagStatus.confirmed,
        DecisionAction.dismiss: FlagStatus.dismissed,
        DecisionAction.request_retest: FlagStatus.escalated,
    },
}
CONTEXT_WINDOW = timedelta(seconds=60)  # detections shown either side of the flag (the "2 minutes around it")


def _get_flag(session: Session, flag_id: str) -> Flag:
    flag = session.get(Flag, flag_id)
    if flag is None:
        raise HTTPException(404, f"No flag {flag_id}")
    return flag


@router.get("/flags", response_model=list[FlagSummary])
def list_flags(status: Optional[str] = None, severity: Optional[str] = None,
               session: Session = Depends(get_session)) -> list[dict]:
    """Flags, most severe first, then oldest first. ``status`` and ``severity`` take
    comma-separated values, e.g. ``?status=open,escalated``."""
    statuses = parse_enum_list(status, FlagStatus, "status")
    severities = parse_enum_list(severity, Severity, "severity")
    query = select(Flag)
    if statuses:
        query = query.where(Flag.status.in_(statuses))
    if severities:
        query = query.where(Flag.severity.in_(severities))
    return [flag_summary(session, f) for f in sorted(session.exec(query), key=flag_sort_key)]


@router.get("/flags/{flag_id}", response_model=FlagDetail)
def get_flag(flag_id: str, request: Request, session: Session = Depends(get_session)) -> dict:
    """A flag with its evidence, permits, the full text of its cited clauses, its
    decisions, and the detections around it for the site plan."""
    flag = _get_flag(session, flag_id)
    now = sim_now(request)
    counts = open_flag_counts(session)
    permits = [p for pid in flag.permit_ids if (p := session.get(Permit, pid))]
    clauses = [c for cid in flag.clause_ids if (c := session.get(Clause, cid))]
    decisions = session.exec(select(Decision).where(Decision.flag_id == flag.id).order_by(Decision.id)).all()

    start = flag.created_at - CONTEXT_WINDOW
    end = flag.created_at + CONTEXT_WINDOW
    if now is not None:
        end = min(end, max(now, flag.created_at))  # never show what hasn't happened yet
    areas = {p.area_id for p in permits}
    detections = session.exec(
        select(DetectionEvent)
        .where(DetectionEvent.time >= start, DetectionEvent.time <= end, DetectionEvent.area_id.in_(areas))
        .order_by(DetectionEvent.time, DetectionEvent.id)
    ).all()
    return {
        **flag_summary(session, flag),
        "evidence": flag.evidence, "clause_ids": flag.clause_ids,
        "clauses": [c.model_dump() for c in clauses],
        "permits": [permit_out(session, p, now, counts) for p in permits],
        "explanation": None,
        "decisions": [d.model_dump() for d in decisions],
        "context": {"start": start, "end": end, "detections": detections},
    }


@router.post("/flags/{flag_id}/decision", response_model=DecisionOut, status_code=201)
def decide(flag_id: str, body: DecisionIn, request: Request, session: Session = Depends(get_session)) -> dict:
    """Record a person's decision on a flag. A dismissal needs a written reason."""
    flag = _get_flag(session, flag_id)
    allowed = TRANSITIONS.get(flag.status)
    if allowed is None:
        raise HTTPException(409, f"{flag_id} is already {flag.status.value}; it takes no further decisions")
    if body.action not in allowed:
        raise HTTPException(409, f"Can't {body.action.value} a flag that is {flag.status.value}")
    previous, flag.status = flag.status, allowed[body.action]
    sim = request.app.state.sim
    decision = Decision(flag_id=flag.id, user_id=body.user_id, action=body.action, reason=body.reason,
                        time_to_decision_ms=body.time_to_decision_ms, ui_condition=body.ui_condition,
                        decided_at=sim_now(request) or flag.created_at)
    session.add(flag)
    session.add(decision)
    session.flush()
    commit_with_audit(session, AuditRecordType.decision_made, {
        "run_id": sim.run_id if sim else None, "decision_id": decision.id, "flag_id": flag.id,
        "rule_id": flag.rule_id, "permit_ids": flag.permit_ids, "action": body.action,
        "reason": body.reason, "user_id": body.user_id, "time_to_decision_ms": body.time_to_decision_ms,
        "ui_condition": body.ui_condition, "decided_at": decision.decided_at,
        "previous_status": previous, "new_status": flag.status,
    })
    session.refresh(decision)
    if sim is not None:
        sim.broadcaster.publish("decision", {"flag_id": flag.id, "action": body.action.value,
                                             "status": flag.status.value})
    return {**decision.model_dump(), "flag_status": flag.status}
