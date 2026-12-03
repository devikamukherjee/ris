"""R-GAS-AGE: work continues on a gas test older than the permit allows (PTW-4.2, PTW-4.3).

For hot work, work is in progress if a crew member was seen doing hot work in the last
``hot_work_lookback_s``. For a confined space, it is in progress while anyone is inside.
The test's age counts from when it was taken, but the rule can only see a test once its
record has arrived. So a valid re-test whose record is late looks overdue until the
record lands; that is how the late-record decoys trip.

With no test on record at all, work in progress is overdue from the permit's start.
"""

from __future__ import annotations

from datetime import timedelta

from app.models import HOT_ACTIVITIES, PermitType, Severity
from app.rules.base import (
    Finding,
    Rule,
    RuleSettings,
    detections,
    gas_ref,
    mean_confidence,
    measurement,
    minutes,
    permit_ref,
)
from app.rules.state import SiteView

CLAUSE_FOR = {PermitType.hot_work: "PTW-4.2", PermitType.confined_space: "PTW-4.3"}


def check(view: SiteView, s: RuleSettings) -> list[Finding]:
    out = []
    for permit in view.active_permits(*CLAUSE_FOR):
        if not permit.gas_test_required or permit.gas_test_max_age_min is None:
            continue
        if permit.type == PermitType.hot_work:
            since = max(permit.valid_from, view.t - timedelta(seconds=s["hot_work_lookback_s"]))
            work = [e for w in permit.crew for e in view.events(w, since) if e.activity in HOT_ACTIVITIES]
            work.sort(key=lambda e: (e.time, e.id))
        else:
            work = sorted(view.occupants(permit.id).values(), key=lambda e: (e.time, e.id))
        if not work:
            continue

        tests = view.gas_tests(permit.id)
        latest = tests[-1] if tests else None
        max_age = timedelta(minutes=permit.gas_test_max_age_min)
        due = latest.time + max_age if latest else permit.valid_from
        overdue = view.t - due
        if overdue.total_seconds() < s["grace_s"]:
            continue
        evidence = [permit_ref(permit, "gas_test_max_age_min")]
        evidence.append(gas_ref(latest, view.t) if latest else measurement("gas_tests_on_record", 0, "count"))
        evidence += [measurement("overdue_min", minutes(overdue), "min"), *detections(work)]
        out.append(RULE.finding(
            s, key=(permit.id, latest.id if latest else None), permit_ids=[permit.id], evidence=evidence,
            confidence=mean_confidence(work), clause_ids=[CLAUSE_FOR[permit.type]],
        ))
    return out


RULE = Rule(
    rule_id="R-GAS-AGE",
    title="Gas test out of date",
    clause_ids=("PTW-4.2", "PTW-4.3"),
    default_severity=Severity.critical,
    params=("grace_s", "hot_work_lookback_s"),
    check=check,
)
