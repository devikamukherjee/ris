"""The HTTP API on a database seeded from the committed fixtures."""

import asyncio
import shutil
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.api.sim import event_stream, format_sse
from app.audit.log import TABLE
from app.config import Settings
from app.db import make_engine
from app.fixtures import Dataset, load_ground_truth, load_manifest, load_site
from app.main import create_app
from app.models import AuditRecord, Flag
from app.sim.seed import write_db
from app.sim.service import Broadcaster

FOUR_HOURS = 240  # 06:00 -> 10:00 raises 15 flags on seed 42


@pytest.fixture(scope="module")
def seeded_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("seed") / "seeded.db"
    write_db(Dataset(load_site(), load_ground_truth(), load_manifest()), make_engine(path))
    return path


@pytest.fixture
def db_path(seeded_db, tmp_path):
    path = tmp_path / "pg.db"
    shutil.copy(seeded_db, path)
    return path


@pytest.fixture
def client(db_path):
    with TestClient(create_app(Settings(db_path=db_path))) as c:
        yield c


@pytest.fixture
def advanced(client):
    assert client.post(f"/sim/advance?minutes={FOUR_HOURS}").status_code == 200
    return client


def audit_types(client):
    return [r["record_type"] for r in client.get("/audit?limit=1000").json()["records"]]


def decide(client, flag_id, action, reason=None, user="AA-02"):
    return client.post(f"/flags/{flag_id}/decision", json={
        "user_id": user, "action": action, "reason": reason, "time_to_decision_ms": 4200})


# --- Unseeded and startup -------------------------------------------------------


def test_unseeded_database_still_answers(tmp_path):
    with TestClient(create_app(Settings(db_path=tmp_path / "empty.db"))) as c:
        assert c.get("/health").status_code == 200
        assert c.get("/flags").json() == [] and c.get("/permits").json() == []
        r = c.get("/sim")
        assert r.status_code == 409 and "make seed" in r.json()["detail"]


def test_startup_state_and_audit(client):
    status = client.get("/sim").json()
    assert status["sim_time"] == "2026-03-10T06:00:00" and not status["running"]
    assert status["flags_raised"] == 0 and status["speed"] == 60
    assert audit_types(client) == ["sim_control", "config_changed", "data_seeded"]


# --- Flags ----------------------------------------------------------------------


def test_flags_listed_most_severe_then_oldest_and_filterable(advanced):
    flags = advanced.get("/flags").json()
    assert len(flags) == 15
    rank = {"critical": 0, "warning": 1, "info": 2}
    assert flags == sorted(flags, key=lambda f: (rank[f["severity"]], f["created_at"], f["id"]))
    assert all(f["rule_title"] and f["area_id"] for f in flags)
    warnings = advanced.get("/flags?severity=warning").json()
    assert warnings and all(f["severity"] == "warning" for f in warnings)
    assert len(advanced.get("/flags?status=open,escalated").json()) == 15
    assert advanced.get("/flags?status=confirmed").json() == []
    assert advanced.get("/flags?status=bogus").status_code == 422


def test_flag_detail_has_evidence_clauses_permits_and_context(advanced):
    detail = advanced.get("/flags/F-0001").json()
    assert detail["evidence"] and detail["explanation"] is None and detail["decisions"] == []
    assert [c["clause_id"] for c in detail["clauses"]] == detail["clause_ids"]
    assert all(len(c["text"]) > 40 for c in detail["clauses"])
    assert [p["id"] for p in detail["permits"]] == detail["permit_ids"]
    assert all(p["crew"] and p["state"] in ("active", "expired") for p in detail["permits"])
    ctx = detail["context"]
    times = [d["time"] for d in ctx["detections"]]
    assert times and all(ctx["start"] <= t <= ctx["end"] for t in times)
    assert ctx["end"] <= "2026-03-10T10:00:00"
    assert advanced.get("/flags/F-9999").status_code == 404


def test_dismissal_needs_a_reason_and_is_audited(advanced):
    r = decide(advanced, "F-0001", "dismiss")
    assert r.status_code == 422 and "reason" in r.text
    assert decide(advanced, "F-0001", "dismiss", reason="   ").status_code == 422
    r = decide(advanced, "F-0001", "dismiss", reason="Fire watch visible on the second camera")
    assert r.status_code == 201
    body = r.json()
    assert body["flag_status"] == "dismissed" and body["decided_at"] == "2026-03-10T10:00:00"
    assert advanced.get("/flags/F-0001").json()["status"] == "dismissed"
    [rec] = advanced.get("/audit?record_type=decision_made").json()["records"]
    assert rec["payload"]["reason"] == "Fire watch visible on the second camera"
    assert rec["payload"]["previous_status"] == "open" and rec["payload"]["new_status"] == "dismissed"
    assert advanced.get("/audit/verify").json()["ok"]


def test_decision_transitions(advanced):
    assert decide(advanced, "F-0002", "request_retest").json()["flag_status"] == "open"
    assert decide(advanced, "F-0002", "escalate").json()["flag_status"] == "escalated"
    assert decide(advanced, "F-0002", "escalate").status_code == 409
    assert decide(advanced, "F-0002", "confirm").json()["flag_status"] == "confirmed"
    r = decide(advanced, "F-0002", "dismiss", reason="changed my mind")
    assert r.status_code == 409 and "already confirmed" in r.json()["detail"]
    assert len(advanced.get("/flags/F-0002").json()["decisions"]) == 3
    assert decide(advanced, "F-9999", "confirm").status_code == 404


def api_routes(client):
    paths = client.get("/openapi.json").json()["paths"]
    return {(method.upper(), path) for path, ops in paths.items() for method in ops}


def test_no_route_can_create_edit_or_delete_a_flag_or_audit_record(client):
    writes = {(m, p) for m, p in api_routes(client) if m != "GET"}
    assert writes == {("POST", "/flags/{flag_id}/decision"), ("POST", "/sim/start"), ("POST", "/sim/pause"),
                      ("POST", "/sim/reset"), ("POST", "/sim/advance")}


# --- Permits, areas, handover ---------------------------------------------------


def test_permits_and_gas_tests_as_of_sim_time(advanced):
    permits = advanced.get("/permits").json()
    assert len(permits) == 28 and {p["state"] for p in permits} == {"not_started", "active", "expired"}
    hw = next(p for p in permits if p["type"] == "hot_work" and p["state"] == "active")
    detail = advanced.get(f"/permits/{hw['id']}").json()
    assert detail["area"]["id"] == hw["area_id"]
    assert all(g["recorded_at"] <= "2026-03-10T10:00:00" for g in detail["gas_tests"])
    assert advanced.get("/permits/XX-0000").status_code == 404
    assert len(advanced.get("/areas").json()) == 8


def test_handover_lists_open_risks_permits_and_notable_decisions_first(advanced):
    decide(advanced, "F-0003", "confirm")
    decide(advanced, "F-0004", "dismiss", reason="Record arrived late; retest was in time")
    decide(advanced, "F-0005", "escalate")
    h = advanced.get("/handover").json()
    assert h["sim_time"] == "2026-03-10T10:00:00"
    assert {r["flag_id"] for r in h["open_risks"]} == {f"F-{i:04d}" for i in range(1, 16)} - {"F-0003", "F-0004"}
    assert [d["action"] for d in h["decisions"]] == ["escalate", "dismiss", "confirm"]
    assert all(p["valid_to"] >= h["sim_time"] for p in h["continuing_permits"])
    assert all(p["valid_to"] < h["sim_time"] for p in h["ended_permits"])
    assert h["brief"] is None


# --- Simulation control ---------------------------------------------------------


def test_start_runs_in_simulated_time_and_pause_stops_it(client):
    r = client.post("/sim/start?speed=3000")
    assert r.status_code == 200 and r.json()["running"]
    time.sleep(1.0)
    paused = client.post("/sim/pause").json()
    assert not paused["running"] and paused["sim_time"] > "2026-03-10T06:20:00"
    assert client.get("/sim").json()["sim_time"] == paused["sim_time"]
    assert len(client.get("/flags").json()) == paused["flags_raised"]
    assert audit_types(client)[:2] == ["sim_control", "sim_control"]
    assert client.post("/sim/start?speed=0").status_code == 422


def test_advance_refused_while_running(client):
    client.post("/sim/start?speed=1")
    assert client.post("/sim/advance?minutes=5").status_code == 409
    client.post("/sim/pause")


def test_reset_clears_the_run_but_not_the_audit_log(advanced):
    decide(advanced, "F-0001", "confirm")
    run_id = advanced.get("/sim").json()["run_id"]
    before = len(audit_types(advanced))
    status = advanced.post("/sim/reset").json()
    assert status["run_id"] != run_id and status["flags_raised"] == 0
    assert status["sim_time"] == "2026-03-10T06:00:00"
    assert advanced.get("/flags").json() == []
    assert len(audit_types(advanced)) == before + 1
    new_run = advanced.get("/audit?record_type=sim_control&limit=1").json()["records"][0]["payload"]
    assert new_run["action"] == "new_run" and new_run["cleared_flags"] == 15 and new_run["cleared_decisions"] == 1
    assert advanced.get("/audit/verify").json()["ok"]


def test_finished_shift_must_be_reset_before_replaying(client):
    assert client.post("/sim/advance?minutes=1440").json()["finished"]
    assert client.post("/sim/start").status_code == 409


def test_restart_resumes_the_same_run(db_path):
    with TestClient(create_app(Settings(db_path=db_path))) as c:
        c.post(f"/sim/advance?minutes={FOUR_HOURS}")
        decide(c, "F-0001", "confirm")
        before = c.get("/sim").json()
    with TestClient(create_app(Settings(db_path=db_path))) as c:
        after = c.get("/sim").json()
        assert (after["run_id"], after["sim_time"], after["flags_raised"]) == \
               (before["run_id"], before["sim_time"], before["flags_raised"])
        assert c.get("/flags/F-0001").json()["status"] == "confirmed"
        c.post("/sim/advance?minutes=60")
        assert c.get("/sim").json()["flags_raised"] > before["flags_raised"]
        assert c.get("/audit/verify").json()["ok"]


# --- Audit endpoints ------------------------------------------------------------


def test_audit_paging_and_tamper_detection(advanced, db_path):
    page = advanced.get("/audit?limit=5").json()
    seqs = [r["seq"] for r in page["records"]]
    assert seqs == sorted(seqs, reverse=True) and page["total"] == 3 + 15 + 1
    older = advanced.get(f"/audit?limit=5&before_seq={seqs[-1]}").json()["records"]
    assert older[0]["seq"] == seqs[-1] - 1
    flag_records = advanced.get("/audit?record_type=flag_raised&limit=1000").json()["records"]
    assert len(flag_records) == 15 and all(len(r["payload"]["flag_hash"]) == 64 for r in flag_records)
    engine = make_engine(db_path)
    with engine.begin() as conn:
        conn.exec_driver_sql(f"DROP TRIGGER {TABLE}_no_update")
        conn.exec_driver_sql(f"UPDATE {TABLE} SET payload = json_set(payload, '$.flag.severity', 'info') "
                             f"WHERE seq = 5")
    v = advanced.get("/audit/verify").json()
    assert not v["ok"] and v["first_bad_seq"] == 5


def test_stored_flags_match_the_audit_records(advanced, db_path):
    with Session(make_engine(db_path)) as s:
        stored = {f.id: f.model_dump(mode="json") for f in s.exec(select(Flag))}
        logged = {r.payload["flag"]["id"]: r.payload["flag"]
                  for r in s.exec(select(AuditRecord).where(AuditRecord.record_type == "flag_raised"))}
    assert stored == logged


# --- Live stream ----------------------------------------------------------------


def test_event_stream_sends_status_events_and_keepalives():
    async def scenario():
        b = Broadcaster()
        disconnected = False

        async def is_disconnected():
            return disconnected

        gen = event_stream(b, {"running": False}, is_disconnected, keepalive_s=0.05)
        first = await gen.__anext__()
        assert first == format_sse("sim", {"running": False}) and b.subscribers == 1
        b.publish("flag", {"flag_id": "F-0001"})
        assert await gen.__anext__() == 'event: flag\ndata: {"flag_id":"F-0001"}\n\n'
        assert await gen.__anext__() == ": keepalive\n\n"
        disconnected = True
        with pytest.raises(StopAsyncIteration):
            await gen.__anext__()
        assert b.subscribers == 0

    asyncio.run(scenario())


def test_every_spec_endpoint_exists(client):
    assert {("GET", "/flags"), ("GET", "/flags/{flag_id}"), ("POST", "/flags/{flag_id}/decision"),
            ("GET", "/permits"), ("GET", "/permits/{permit_id}"), ("GET", "/handover"), ("GET", "/audit"),
            ("GET", "/audit/verify"), ("POST", "/sim/start"), ("POST", "/sim/pause"), ("POST", "/sim/reset"),
            ("GET", "/stream")} <= api_routes(client)


def test_decision_time_is_sim_time_not_wall_clock(advanced):
    body = decide(advanced, "F-0006", "confirm").json()
    assert datetime.fromisoformat(body["decided_at"]).date() == datetime(2026, 3, 10).date()
