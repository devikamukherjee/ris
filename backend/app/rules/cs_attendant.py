"""R-CS-ATTENDANT: someone is inside a confined space and no attendant is at the entry
point (PTW-6.2).

Holds while the space is occupied and every attendant on the crew has been detected
``absent`` (with at least ``min_confidence``) for at least ``persistence_s``.
"""

from __future__ import annotations

from app.models import Activity, PermitType, Role, Severity
from app.rules.base import (
    Finding,
    Rule,
    RuleSettings,
    detections,
    mean_confidence,
    measurement,
    permit_ref,
    span_s,
)
from app.rules.state import SiteView


def check(view: SiteView, s: RuleSettings) -> list[Finding]:
    out = []
    for permit in view.active_permits(PermitType.confined_space):
        if not permit.attendant_required:
            continue
        inside = view.occupants(permit.id)
        if not inside:
            continue
        attendants = view.crew_with_role(permit, Role.attendant)
        runs = [view.streak(a, lambda e: e.activity == Activity.absent and e.confidence >= s["min_confidence"],
                            since=permit.valid_from) for a in attendants]
        if not attendants or not all(run and span_s(run) >= s["persistence_s"] for run in runs):
            continue
        absent = sorted((e for run in runs for e in run), key=lambda e: (e.time, e.id))
        out.append(RULE.finding(
            s, key=(permit.id,), permit_ids=[permit.id],
            evidence=[
                permit_ref(permit, "attendant_required"),
                measurement("people_inside", len(inside), "count"),
                measurement("absent_s", int(min(span_s(run) for run in runs)), "s"),
                *detections(absent),
            ],
            confidence=mean_confidence(absent),
        ))
    return out


RULE = Rule(
    rule_id="R-CS-ATTENDANT",
    title="No attendant at a confined space",
    clause_ids=("PTW-6.2",),
    default_severity=Severity.critical,
    params=("persistence_s", "min_confidence"),
    check=check,
)
