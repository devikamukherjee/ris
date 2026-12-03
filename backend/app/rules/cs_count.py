"""R-CS-COUNT: more people inside a confined space than the permit allows (PTW-6.1).

Occupancy comes from entries and exits detected at the manway. Holds once the count has
been above ``max_entrants`` for at least ``persistence_s``; the default is 0 because the
clause allows no excess at all, even briefly during a crew change.
"""

from __future__ import annotations

from app.models import PermitType, Severity
from app.rules.base import Finding, Rule, RuleSettings, detections, mean_confidence, measurement, permit_ref
from app.rules.state import SiteView


def check(view: SiteView, s: RuleSettings) -> list[Finding]:
    out = []
    for permit in view.active_permits(PermitType.confined_space):
        if permit.max_entrants is None:
            continue
        inside = sorted(view.occupants(permit.id).values(), key=lambda e: (e.time, e.id))
        if len(inside) <= permit.max_entrants:
            continue
        over_since = inside[permit.max_entrants].time  # the entry that took the count over the limit
        if (view.t - over_since).total_seconds() < s["persistence_s"]:
            continue
        out.append(RULE.finding(
            s, key=(permit.id,), permit_ids=[permit.id],
            evidence=[
                permit_ref(permit, "max_entrants"),
                measurement("people_inside", len(inside), "count"),
                *detections(inside),
            ],
            confidence=mean_confidence(inside),
        ))
    return out


RULE = Rule(
    rule_id="R-CS-COUNT",
    title="Too many people in a confined space",
    clause_ids=("PTW-6.1",),
    default_severity=Severity.critical,
    params=("persistence_s",),
    check=check,
)
