"""The audit log: read it and verify its hash chain. There is no way to write to it here;
records are only appended alongside the changes they describe."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func
from sqlmodel import Session, select

from app.api.deps import get_session, parse_enum_list
from app.api.schemas import AuditPage, VerifyOut
from app.audit import verify
from app.models import AuditRecord, AuditRecordType

router = APIRouter(tags=["audit"])


@router.get("/audit", response_model=AuditPage)
def list_audit(record_type: Optional[str] = None, before_seq: Optional[int] = None,
               limit: int = Query(100, ge=1, le=1000), session: Session = Depends(get_session)) -> dict:
    """Newest first. Page back with ``before_seq``; filter with comma-separated ``record_type``."""
    types = parse_enum_list(record_type, AuditRecordType, "record_type")
    query = select(AuditRecord)
    count = select(func.count()).select_from(AuditRecord)
    if types:
        query = query.where(AuditRecord.record_type.in_(types))
        count = count.where(AuditRecord.record_type.in_(types))
    if before_seq is not None:
        query = query.where(AuditRecord.seq < before_seq)
    records = session.exec(query.order_by(AuditRecord.seq.desc()).limit(limit)).all()
    return {"records": records, "total": session.exec(count).one()}


@router.get("/audit/verify", response_model=VerifyOut)
def verify_audit(session: Session = Depends(get_session)) -> dict:
    r = verify(session)
    return {"ok": r.ok, "records": r.records, "head_hash": r.head_hash, "first_bad_seq": r.first_bad_seq,
            "reason": r.reason}
