"""R-AREA: a crew member works outside the permit's work area (PTW-3.2).

Holds when a crew member's recent detections have all been more than ``tolerance_m``
outside the work polygon for at least ``persistence_s``. The persistence window is what
stops tracker jitter (a single reading just outside the line) from raising a flag.
"""

from __future__ import annotations

from app.models import Activity, Severity
from app.rules.base import Finding, Rule, RuleSettings, detections, mean_confidence, measurement, permit_ref, span_s
from app.rules.geometry import distance_outside
from app.rules.state import SiteView


def check(view: SiteView, s: RuleSettings) -> list[Finding]:
    out = []
    for permit in view.active_permits():
        def outside(e, poly=permit.work_polygon):
            return e.activity != Activity.absent and distance_outside(poly, e.x, e.y) > s["tolerance_m"]

        for worker in permit.crew:
            run = view.streak(worker, outside, since=permit.valid_from)
            if not run or span_s(run) < s["persistence_s"]:
                continue
            furthest = max(distance_outside(permit.work_polygon, e.x, e.y) for e in run)
            out.append(RULE.finding(
                s, key=(permit.id, worker), permit_ids=[permit.id],
                evidence=[
                    permit_ref(permit, "work_polygon"),
                    measurement("max_distance_outside_m", round(furthest, 1), "m"),
                    measurement("time_outside_s", int(span_s(run)), "s"),
                    *detections(run),
                ],
                confidence=mean_confidence(run),
            ))
    return out


RULE = Rule(
    rule_id="R-AREA",
    title="Work outside the permitted area",
    clause_ids=("PTW-3.2",),
    default_severity=Severity.warning,
    params=("tolerance_m", "persistence_s"),
    check=check,
)
