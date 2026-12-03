"""R-SIMOPS: a crane lift is in progress while its footprint overlaps the work area of an
active hot-work permit (PTW-7.1).

Holds when the lift's crane has been detected ``lift_in_progress`` for at least
``persistence_s`` within the lift plan's window, and the plan's footprint shares at
least ``min_overlap_m2`` with the work polygon of a hot-work permit that is active now.
"""

from __future__ import annotations

from app.models import Activity, PermitType, Severity
from app.rules.base import (
    Finding,
    Rule,
    RuleSettings,
    detections,
    lift_ref,
    mean_confidence,
    measurement,
    permit_ref,
    span_s,
)
from app.rules.geometry import overlap_area
from app.rules.state import SiteView


def check(view: SiteView, s: RuleSettings) -> list[Finding]:
    hot = view.active_permits(PermitType.hot_work)
    if not hot:
        return []
    out = []
    for lift in view.lifts_in_window():
        run = view.streak(lift.vehicle_id, lambda e: e.activity == Activity.lift_in_progress, since=lift.start)
        if not run or span_s(run) < s["persistence_s"]:
            continue
        for permit in hot:
            shared = overlap_area(lift.footprint, permit.work_polygon)
            if permit.id == lift.permit_id or shared < s["min_overlap_m2"]:
                continue
            out.append(RULE.finding(
                s, key=(lift.id, permit.id), permit_ids=[permit.id, lift.permit_id],
                evidence=[
                    permit_ref(permit, "work_polygon"),
                    lift_ref(lift),
                    measurement("overlap_m2", round(shared, 1), "m2"),
                    *detections(run),
                ],
                confidence=mean_confidence(run),
            ))
    return out


RULE = Rule(
    rule_id="R-SIMOPS",
    title="Crane lift over active hot work",
    clause_ids=("PTW-7.1",),
    default_severity=Severity.critical,
    params=("persistence_s", "min_overlap_m2"),
    check=check,
)
