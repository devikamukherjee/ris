"""Shared types and evidence helpers for the deterministic rules.

A rule is a pure function of the site state at one instant: the same state and time
always give the same findings. A rule returns ``Finding``s, not stored ``Flag``s. The
engine gives each new finding an ID, folds repeats of an episode it has already flagged
into that flag, and sets the status. Rules can't set or change a status, so nothing in
this package can resolve a flag; only a human decision does that (M3).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence

from app.models import Activity, DetectionEvent, Flag, FlagStatus, GasTest, LiftPlan, Permit, Severity

if TYPE_CHECKING:
    from app.rules.state import SiteView

# Activities that are part of doing a job, as opposed to idling, walking or standing by.
TASK_ACTIVITIES = frozenset({
    Activity.welding, Activity.grinding, Activity.cutting, Activity.fitting,
    Activity.signalling, Activity.lift_in_progress, Activity.entering_cs,
})

MAX_EVIDENCE_DETECTIONS = 6


@dataclass(frozen=True, slots=True)
class Detection:
    """An immutable copy of a ``DetectionEvent`` for the evaluation loop (plain attribute
    reads, no ORM instrumentation). Same fields and units."""

    id: int
    time: datetime
    camera_id: str
    area_id: str
    worker_id: str | None
    vehicle_id: str | None
    x: float
    y: float
    activity: Activity
    ppe: dict[str, bool] | None
    confidence: float

    @classmethod
    def of(cls, e: DetectionEvent) -> "Detection":
        return cls(e.id, e.time, e.camera_id, e.area_id, e.worker_id, e.vehicle_id, e.x, e.y, e.activity,
                   e.ppe, e.confidence)


@dataclass(frozen=True)
class RuleSettings:
    """A rule's severity and thresholds, from ``config/rules.yaml``."""

    severity: Severity
    params: Mapping[str, Any]

    def __getitem__(self, name: str) -> Any:
        return self.params[name]


@dataclass(frozen=True)
class Finding:
    """A rule condition that holds at the evaluated instant.

    ``key`` names the episode (e.g. permit and worker), so the engine raises one flag
    per episode rather than one per evaluation.
    """

    rule_id: str
    key: tuple[Any, ...]
    permit_ids: list[str]
    severity: Severity
    clause_ids: list[str]
    evidence: list[dict[str, Any]]
    detector_confidence: float | None = None

    def to_flag(self, flag_id: str, created_at: datetime) -> Flag:
        return Flag(
            id=flag_id, rule_id=self.rule_id, permit_ids=list(self.permit_ids), severity=self.severity,
            detector_confidence=self.detector_confidence, evidence=list(self.evidence),
            clause_ids=list(self.clause_ids), status=FlagStatus.open, created_at=created_at,
        )


Check = Callable[["SiteView", RuleSettings], list[Finding]]


@dataclass(frozen=True)
class Rule:
    """A rule's declaration: ID, the clauses it enforces, default severity, the
    threshold names it reads from config, and its check function."""

    rule_id: str
    title: str
    clause_ids: tuple[str, ...]
    default_severity: Severity
    params: tuple[str, ...]
    check: Check

    def finding(
        self,
        settings: RuleSettings,
        key: tuple[Any, ...],
        permit_ids: Sequence[str],
        evidence: list[dict[str, Any]],
        confidence: float | None = None,
        clause_ids: Sequence[str] | None = None,
        severity: Severity | None = None,
    ) -> Finding:
        return Finding(
            rule_id=self.rule_id, key=key, permit_ids=list(permit_ids),
            severity=severity or settings.severity, clause_ids=list(clause_ids or self.clause_ids),
            evidence=evidence, detector_confidence=confidence,
        )


# --- Evidence ---------------------------------------------------------------------
# Each item is a plain dict with a "kind". Numbers are the exact values the rule used,
# rounded for reading, so an explanation can quote them and a validator can check them.


def iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def detection(e: Detection) -> dict[str, Any]:
    return {
        "kind": "detection", "event_id": e.id, "time": iso(e.time), "camera_id": e.camera_id,
        "subject_id": e.worker_id or e.vehicle_id, "activity": e.activity.value,
        "x": e.x, "y": e.y, "confidence": e.confidence,
    }


def detections(events: Sequence[Detection], limit: int = MAX_EVIDENCE_DETECTIONS) -> list[dict[str, Any]]:
    """The first ``limit - 1`` events and the last one, so long streaks stay readable."""
    picked = list(events) if len(events) <= limit else [*events[: limit - 1], events[-1]]
    return [detection(e) for e in picked]


def permit_ref(p: Permit, *fields: str) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": "permit", "permit_id": p.id, "type": p.type.value, "area_id": p.area_id,
                           "valid_from": iso(p.valid_from), "valid_to": iso(p.valid_to)}
    for name in fields:
        out[name] = getattr(p, name)
    return out


def gas_ref(g: GasTest, now: datetime) -> dict[str, Any]:
    return {
        "kind": "gas_test", "gas_test_id": g.id, "taken_at": iso(g.time), "recorded_at": iso(g.recorded_at),
        "age_min": minutes(now - g.time), "lel_pct": g.lel_pct, "o2_pct": g.o2_pct, "h2s_ppm": g.h2s_ppm,
    }


def lift_ref(lp: LiftPlan) -> dict[str, Any]:
    return {"kind": "lift_plan", "lift_plan_id": lp.id, "permit_id": lp.permit_id, "vehicle_id": lp.vehicle_id,
            "start": iso(lp.start), "end": iso(lp.end), "footprint": lp.footprint}


def measurement(name: str, value: float | int, unit: str) -> dict[str, Any]:
    return {"kind": "measurement", "name": name, "value": value, "unit": unit}


def minutes(delta) -> int:
    """Whole minutes, rounded down."""
    return int(delta.total_seconds() // 60)


def span_s(events: Sequence[Detection]) -> float:
    """Seconds from the first to the last of ``events`` (0 for one event)."""
    return (events[-1].time - events[0].time).total_seconds() if events else 0.0


def mean_confidence(events: Sequence[Detection]) -> float | None:
    return round(sum(e.confidence for e in events) / len(events), 2) if events else None
