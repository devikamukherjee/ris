"""R-ACTIVITY-MISMATCH: hot work (welding, cutting, grinding) under a permit that isn't a
hot-work permit (PTW-8.1, PTW-5.1).

Holds when a crew member's recent detections have all been hot-work activities, each
with at least ``min_confidence``, for at least ``persistence_s``. A hand wire brush can
read as grinding; the persistence window filters short misreads but not long ones.
"""

from __future__ import annotations

from app.models import HOT_ACTIVITIES, PermitType, Severity
from app.rules.base import Finding, Rule, RuleSettings, detections, mean_confidence, measurement, permit_ref, span_s
from app.rules.state import SiteView

NOT_HOT = tuple(t for t in PermitType if t != PermitType.hot_work)


def check(view: SiteView, s: RuleSettings) -> list[Finding]:
    out = []
    for permit in view.active_permits(*NOT_HOT):
        for worker in permit.crew:
            run = view.streak(worker, lambda e: e.activity in HOT_ACTIVITIES and e.confidence >= s["min_confidence"],
                              since=permit.valid_from)
            if not run or span_s(run) < s["persistence_s"]:
                continue
            out.append(RULE.finding(
                s, key=(permit.id, worker), permit_ids=[permit.id],
                evidence=[
                    permit_ref(permit, "description"),
                    measurement("hot_activity_s", int(span_s(run)), "s"),
                    *detections(run),
                ],
                confidence=mean_confidence(run),
            ))
    return out


RULE = Rule(
    rule_id="R-ACTIVITY-MISMATCH",
    title="Hot work under a non-hot-work permit",
    clause_ids=("PTW-8.1", "PTW-5.1"),
    default_severity=Severity.critical,
    params=("persistence_s", "min_confidence"),
    check=check,
)
