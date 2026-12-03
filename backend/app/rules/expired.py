"""R-EXPIRED: work continues after the permit's end time (PTW-3.3).

Holds when, more than ``grace_s`` after ``valid_to``, a crew member who is not now on
another active permit is seen doing task work inside (or within ``tolerance_m`` of) the
expired permit's work area. Permits that expired more than ``lookback_min`` ago are no
longer checked.
"""

from __future__ import annotations

from datetime import timedelta

from app.models import Severity
from app.rules.base import (
    TASK_ACTIVITIES,
    Finding,
    Rule,
    RuleSettings,
    detections,
    mean_confidence,
    measurement,
    minutes,
    permit_ref,
)
from app.rules.geometry import distance_outside
from app.rules.state import SiteView


def check(view: SiteView, s: RuleSettings) -> list[Finding]:
    out = []
    for permit in view.expired_permits(timedelta(minutes=s["lookback_min"])):
        after = permit.valid_to + timedelta(seconds=s["grace_s"])
        if view.t < after:
            continue
        seen = []
        for worker in permit.crew:
            if view.permit_of(worker) is not None:
                continue
            work = [e for e in view.events(worker, since=after)
                    if e.activity in TASK_ACTIVITIES
                    and distance_outside(permit.work_polygon, e.x, e.y) <= s["tolerance_m"]]
            if work and view.t - work[-1].time <= view.max_gap:
                seen += work
        if not seen:
            continue
        seen.sort(key=lambda e: (e.time, e.id))
        out.append(RULE.finding(
            s, key=(permit.id,), permit_ids=[permit.id],
            evidence=[
                permit_ref(permit),
                measurement("min_after_expiry", minutes(seen[-1].time - permit.valid_to), "min"),
                measurement("workers_seen", len({e.worker_id for e in seen}), "count"),
                *detections(seen),
            ],
            confidence=mean_confidence(seen),
        ))
    return out


RULE = Rule(
    rule_id="R-EXPIRED",
    title="Work after the permit expired",
    clause_ids=("PTW-3.3",),
    default_severity=Severity.warning,
    params=("grace_s", "lookback_min", "tolerance_m"),
    check=check,
)
