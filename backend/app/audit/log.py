"""Append-only, hash-chained audit log (PTW-9.3, PTW-10.1).

Each record stores the hash of the record before it, and its own hash covers that
link plus its sequence number, type, time and payload:

    hash = sha256(prev_hash + canonical_json({seq, record_type, created_at, payload}))

Editing, deleting or reordering any record breaks every hash after it, which
``verify`` reports. Two layers protect the log:

1. SQLite triggers (``install_triggers``) refuse UPDATE and DELETE on the table, so the
   app itself can't change history.
2. The hash chain detects changes made by anyone who bypasses the app and drops the
   triggers.

The chain can't show that the newest records were cut off the end. ``verify`` reports
the head hash so it can be noted outside the system and compared later.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from sqlalchemy import Engine
from sqlmodel import Session, select

from app.models import AuditRecord, AuditRecordType

GENESIS = "0" * 64
TABLE = AuditRecord.__tablename__

# All writes go through one process, so a process lock is enough to keep seq and the
# chain consistent between the replay task and request threads.
_lock = threading.Lock()


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _default(o: Any) -> Any:
    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, Enum):
        return o.value
    raise TypeError(f"not JSON-serialisable: {type(o).__name__}")


def canonical(obj: Any) -> str:
    """Deterministic JSON: sorted keys, no spaces, datetimes as ISO strings."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_default)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def record_hash(prev_hash: str, seq: int, record_type: str, created_at: datetime, payload: Any) -> str:
    body = canonical({"seq": seq, "record_type": record_type, "created_at": created_at.isoformat(),
                      "payload": payload})
    return sha256(prev_hash + body)


def commit_with_audit(session: Session, record_type: AuditRecordType, payload: dict[str, Any],
                      now: datetime | None = None) -> AuditRecord:
    """Append one audit record and commit it in the same transaction as whatever else
    is pending in ``session``, so a change and its record land together or not at all."""
    with _lock:
        last = session.exec(select(AuditRecord).order_by(AuditRecord.seq.desc()).limit(1)).first()
        seq = (last.seq if last else 0) + 1
        prev = last.hash if last else GENESIS
        created = now or utcnow()
        payload = json.loads(canonical(payload))  # store exactly what was hashed
        rec = AuditRecord(seq=seq, record_type=record_type, payload=payload, prev_hash=prev,
                          hash=record_hash(prev, seq, record_type.value, created, payload), created_at=created)
        session.add(rec)
        session.commit()
        session.refresh(rec)
        return rec


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    records: int
    head_hash: str
    first_bad_seq: int | None = None
    reason: str | None = None


def verify(session: Session) -> VerifyResult:
    """Walk the chain from the first record and recompute every hash."""
    prev, expected, n = GENESIS, 1, 0
    for rec in session.exec(select(AuditRecord).order_by(AuditRecord.seq)):
        rtype = rec.record_type.value if isinstance(rec.record_type, Enum) else rec.record_type
        if rec.seq != expected:
            return VerifyResult(False, n, prev, rec.seq, f"sequence gap: expected {expected}, found {rec.seq}")
        if rec.prev_hash != prev:
            return VerifyResult(False, n, prev, rec.seq, "link broken: prev_hash is not the previous record's hash")
        if record_hash(rec.prev_hash, rec.seq, rtype, rec.created_at, rec.payload) != rec.hash:
            return VerifyResult(False, n, prev, rec.seq, "content changed: record does not match its hash")
        prev, expected, n = rec.hash, expected + 1, n + 1
    return VerifyResult(True, n, prev)


def install_triggers(engine: Engine) -> None:
    """Make the audit table append-only at the database level."""
    with engine.begin() as conn:
        for op in ("UPDATE", "DELETE"):
            conn.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS {TABLE}_no_{op.lower()} BEFORE {op} ON {TABLE} "
                f"BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END"
            )
