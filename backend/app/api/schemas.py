"""Request and response shapes for the HTTP API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models import (
    Area,
    AuditRecord,
    DecisionAction,
    DetectionEvent,
    FlagStatus,
    GasTest,
    LiftPlan,
    PermitStatus,
    PermitType,
    Role,
    Severity,
)

PermitState = Literal["not_started", "active", "expired"]


class CrewMember(BaseModel):
    worker_id: str
    role: Optional[Role]


class PermitOut(BaseModel):
    id: str
    type: PermitType
    area_id: str
    description: str
    work_polygon: list[list[float]]
    valid_from: datetime
    valid_to: datetime
    issuer: str
    crew: list[CrewMember]
    gas_test_required: bool
    gas_test_max_age_min: Optional[int]
    fire_watch_required: bool
    fire_watch_post_work_min: Optional[int]
    attendant_required: bool
    max_entrants: Optional[int]
    status: PermitStatus
    state: PermitState = Field(description="Relative to the current simulated time")
    open_flags: int


class FlagSummary(BaseModel):
    id: str
    rule_id: str
    rule_title: str
    permit_ids: list[str]
    area_id: Optional[str]
    severity: Severity
    detector_confidence: Optional[float]
    status: FlagStatus
    created_at: datetime


class ClauseOut(BaseModel):
    clause_id: str
    section: str
    title: str
    text: str


class DecisionIn(BaseModel):
    user_id: str = Field(min_length=1, max_length=64, description="Pseudonymous ID of the person deciding")
    action: DecisionAction
    reason: Optional[str] = Field(default=None, max_length=2000)
    time_to_decision_ms: int = Field(ge=0)
    ui_condition: str = Field(default="standard", min_length=1, max_length=32)

    @field_validator("user_id", "reason")
    @classmethod
    def strip(cls, v: Optional[str]) -> Optional[str]:
        return v.strip() if isinstance(v, str) else v

    @model_validator(mode="after")
    def dismissal_needs_reason(self) -> "DecisionIn":
        if self.action == DecisionAction.dismiss and not self.reason:
            raise ValueError("A dismissal needs a written reason (PTW-9.3).")
        return self


class DecisionOut(BaseModel):
    id: int
    flag_id: str
    user_id: str
    action: DecisionAction
    reason: Optional[str]
    time_to_decision_ms: int
    ui_condition: str
    decided_at: datetime
    flag_status: Optional[FlagStatus] = None


class DetectionContext(BaseModel):
    start: datetime
    end: datetime
    detections: list[DetectionEvent]


class FlagDetail(FlagSummary):
    evidence: list[dict[str, Any]]
    clause_ids: list[str]
    clauses: list[ClauseOut]
    permits: list[PermitOut]
    explanation: Optional[dict[str, Any]] = Field(default=None, description="AI explanation (M4); null until then")
    decisions: list[DecisionOut]
    context: DetectionContext


class PermitDetail(BaseModel):
    permit: PermitOut
    area: Area
    gas_tests: list[GasTest] = Field(description="Tests whose record had arrived by the current simulated time")
    lift_plans: list[LiftPlan]
    flags: list[FlagSummary]


class VerifyOut(BaseModel):
    ok: bool
    records: int
    head_hash: str
    first_bad_seq: Optional[int]
    reason: Optional[str]


class AuditPage(BaseModel):
    records: list[AuditRecord]
    total: int


class SimStatus(BaseModel):
    run_id: str
    running: bool
    finished: bool
    sim_time: datetime
    speed: float
    shift_start: datetime
    shift_end: datetime
    flags_raised: int


class HandoverItem(BaseModel):
    flag_id: str
    rule_title: str
    permit_ids: list[str]
    severity: Severity
    status: FlagStatus
    created_at: datetime


class HandoverPermit(BaseModel):
    permit_id: str
    type: PermitType
    area_id: str
    description: str
    valid_to: datetime
    open_flags: int


class Handover(BaseModel):
    sim_time: datetime
    open_risks: list[HandoverItem]
    continuing_permits: list[HandoverPermit]
    ended_permits: list[HandoverPermit]
    decisions: list[DecisionOut]
    brief: Optional[dict[str, Any]] = Field(default=None, description="AI-written brief (M4); null until then")
