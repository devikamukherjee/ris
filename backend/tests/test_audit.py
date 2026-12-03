"""The hash-chained audit log: appending, verifying, and catching every kind of tampering."""

from datetime import datetime

import pytest
from sqlalchemy.exc import DatabaseError
from sqlmodel import Session, select

from app.audit import GENESIS, canonical, commit_with_audit, verify
from app.audit.log import TABLE, record_hash
from app.audit.__main__ import main as verify_main
from app.db import init_db, make_engine
from app.models import AuditRecord, AuditRecordType

T = AuditRecordType


@pytest.fixture
def db(tmp_path):
    engine = make_engine(tmp_path / "audit.db")
    init_db(engine)
    with Session(engine) as s:
        for i in range(5):
            commit_with_audit(s, T.sim_control, {"action": "test", "i": i, "at": datetime(2026, 3, 10, 8, i)})
    return engine


def raw(engine, sql):
    """Change the table behind the app's back: drop the guard triggers first."""
    with engine.begin() as conn:
        conn.exec_driver_sql(f"DROP TRIGGER IF EXISTS {TABLE}_no_update")
        conn.exec_driver_sql(f"DROP TRIGGER IF EXISTS {TABLE}_no_delete")
        conn.exec_driver_sql(sql)


def check(engine):
    with Session(engine) as s:
        return verify(s)


def test_chain_links_each_record_to_the_previous(db):
    with Session(db) as s:
        recs = s.exec(select(AuditRecord).order_by(AuditRecord.seq)).all()
    assert [r.seq for r in recs] == [1, 2, 3, 4, 5]
    assert recs[0].prev_hash == GENESIS
    for prev, rec in zip(recs, recs[1:]):
        assert rec.prev_hash == prev.hash
    assert recs[2].payload == {"action": "test", "i": 2, "at": "2026-03-10T08:02:00"}
    result = check(db)
    assert result.ok and result.records == 5 and result.head_hash == recs[-1].hash


def test_hash_covers_type_time_and_payload():
    t = datetime(2026, 1, 1)
    base = record_hash(GENESIS, 1, "sim_control", t, {"a": 1})
    assert base != record_hash(GENESIS, 1, "decision_made", t, {"a": 1})
    assert base != record_hash(GENESIS, 1, "sim_control", datetime(2026, 1, 2), {"a": 1})
    assert base != record_hash(GENESIS, 1, "sim_control", t, {"a": 2})
    assert base != record_hash(GENESIS, 2, "sim_control", t, {"a": 1})
    assert canonical({"b": 1, "a": [1, 2]}) == '{"a":[1,2],"b":1}'


def test_database_refuses_updates_and_deletes(db):
    for sql in (f"UPDATE {TABLE} SET payload = '{{}}' WHERE seq = 2", f"DELETE FROM {TABLE} WHERE seq = 5"):
        with pytest.raises(DatabaseError, match="append-only"):
            with db.begin() as conn:
                conn.exec_driver_sql(sql)
    assert check(db).ok


@pytest.mark.parametrize("sql, bad_seq, reason", [
    (f"UPDATE {TABLE} SET payload = json_set(payload, '$.i', 99) WHERE seq = 3", 3, "content changed"),
    (f"UPDATE {TABLE} SET record_type = 'decision_made' WHERE seq = 2", 2, "content changed"),
    (f"UPDATE {TABLE} SET created_at = '2030-01-01 00:00:00.000000' WHERE seq = 4", 4, "content changed"),
    (f"DELETE FROM {TABLE} WHERE seq = 3", 4, "sequence gap"),
    (f"UPDATE {TABLE} SET hash = 'f' || substr(hash, 2) WHERE seq = 2", 2, "content changed"),
])
def test_verify_catches_tampering(db, sql, bad_seq, reason):
    raw(db, sql)
    result = check(db)
    assert not result.ok
    assert result.first_bad_seq == bad_seq and reason in result.reason


def test_verify_catches_a_rewritten_record_with_a_recomputed_hash(db):
    with Session(db) as s:
        rec = s.get(AuditRecord, 2)
        forged = record_hash(rec.prev_hash, 2, rec.record_type.value, rec.created_at, {"action": "forged"})
    raw(db, f"UPDATE {TABLE} SET payload = '{{\"action\":\"forged\"}}', hash = '{forged}' WHERE seq = 2")
    result = check(db)
    assert not result.ok and result.first_bad_seq == 3 and "link broken" in result.reason


def test_verify_cli_exit_codes(db, tmp_path, capsys):
    db_file = tmp_path / "audit.db"
    assert verify_main(["--db", str(db_file)]) == 0
    assert "OK: 5 records" in capsys.readouterr().out
    raw(db, f"UPDATE {TABLE} SET payload = '{{}}' WHERE seq = 1")
    assert verify_main(["--db", str(db_file)]) == 1
    assert "FAILED at record 1" in capsys.readouterr().err
    assert verify_main(["--db", str(tmp_path / "missing.db")]) == 1
