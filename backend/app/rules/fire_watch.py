"""R-FIRE-WATCH: no fire watch at a hot-work site (PTW-5.2), or the watch left before the
post-work period ended (PTW-5.3).

A fire watch is required from the first hot work seen on the permit until
``fire_watch_post_work_min`` after the last. The rule flags when every fire watch on the
crew has been detected ``absent`` (with at least ``min_confidence``) for at least
``persistence_s``. A fire watch with no recent detection at all is unknown, not absent:
the rule only acts on a positive absence reading.

Severity is the configured one while hot work is in progress and
``post_work_severity`` during the post-work watch.
"""

from __future__ import annotations

from datetime import timedelta

from app.models import HOT_ACTIVITIES, Activity, PermitType, Role, Severity
from app.rules.base import (
    Finding,
    Rule,
    RuleSettings,
    detection,
    detections,
    mean_confidence,
    measurement,
    minutes,
    permit_ref,
    span_s,
)
from app.rules.state import SiteView


def check(view: SiteView, s: RuleSettings) -> list[Finding]:
    out = []
    for permit in view.active_permits(PermitType.hot_work):
        if not permit.fire_watch_required:
            continue
        post_work = timedelta(minutes=permit.fire_watch_post_work_min or 0)
        # Only hot work within the post-work period can still require a fire watch.
        since = max(permit.valid_from, view.t - post_work)
        watchers = view.crew_with_role(permit, Role.fire_watch)
        last_hot = max(
            (e for w in permit.crew if w not in watchers
             and (e := view.last_matching(w, lambda e: e.activity in HOT_ACTIVITIES, since=since))),
            key=lambda e: e.time, default=None,
        )
        if last_hot is None:
            continue
        since_hot = view.t - last_hot.time
        runs = [view.streak(fw, lambda e: e.activity == Activity.absent and e.confidence >= s["min_confidence"],
                            since=permit.valid_from) for fw in watchers]
        if not watchers or not all(run and span_s(run) >= s["persistence_s"] for run in runs):
            continue

        during = since_hot.total_seconds() <= s["hot_work_lookback_s"]
        absent = sorted((e for run in runs for e in run), key=lambda e: (e.time, e.id))
        evidence = [
            permit_ref(permit, "fire_watch_post_work_min"),
            measurement("absent_s", int(min(span_s(run) for run in runs)), "s"),
            {**detection(last_hot), "note": "last hot work seen"},
        ]
        if not during:
            evidence.append(measurement("min_since_hot_work_ended", minutes(since_hot), "min"))
        evidence += detections(absent)
        out.append(RULE.finding(
            s, key=(permit.id,), permit_ids=[permit.id], evidence=evidence, confidence=mean_confidence(absent),
            clause_ids=["PTW-5.2"] if during else ["PTW-5.3"],
            severity=s.severity if during else Severity(s["post_work_severity"]),
        ))
    return out


RULE = Rule(
    rule_id="R-FIRE-WATCH",
    title="Fire watch absent",
    clause_ids=("PTW-5.2", "PTW-5.3"),
    default_severity=Severity.critical,
    params=("persistence_s", "min_confidence", "hot_work_lookback_s", "post_work_severity"),
    check=check,
)
