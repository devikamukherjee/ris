"""Areas and permits. Permit state and gas tests are as of the current simulated time."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session, select

from app.api.deps import flag_sort_key, flag_summary, get_session, open_flag_counts, permit_out, sim_now
from app.api.schemas import PermitDetail, PermitOut
from app.models import Area, Flag, GasTest, LiftPlan, Permit

router = APIRouter(tags=["site"])


@router.get("/areas", response_model=list[Area])
def list_areas(session: Session = Depends(get_session)) -> list[Area]:
    """Site-plan areas (polygons in metres), for drawing the plan."""
    return list(session.exec(select(Area).order_by(Area.id)))


@router.get("/permits", response_model=list[PermitOut])
def list_permits(request: Request, session: Session = Depends(get_session)) -> list[dict]:
    now = sim_now(request)
    counts = open_flag_counts(session)
    permits = session.exec(select(Permit).order_by(Permit.valid_from, Permit.id))
    return [permit_out(session, p, now, counts) for p in permits]


@router.get("/permits/{permit_id}", response_model=PermitDetail)
def get_permit(permit_id: str, request: Request, session: Session = Depends(get_session)) -> dict:
    permit = session.get(Permit, permit_id)
    if permit is None:
        raise HTTPException(404, f"No permit {permit_id}")
    now = sim_now(request)
    gas = select(GasTest).where(GasTest.permit_id == permit_id).order_by(GasTest.time)
    if now is not None:
        gas = gas.where(GasTest.recorded_at <= now)
    flags = [f for f in session.exec(select(Flag)) if permit_id in f.permit_ids]
    return {
        "permit": permit_out(session, permit, now, open_flag_counts(session)),
        "area": session.get(Area, permit.area_id),
        "gas_tests": list(session.exec(gas)),
        "lift_plans": list(session.exec(select(LiftPlan).where(LiftPlan.permit_id == permit_id)
                                        .order_by(LiftPlan.start))),
        "flags": [flag_summary(session, f) for f in sorted(flags, key=flag_sort_key)],
    }
