"""A tiny hand-built site for rule tests: one work area, a few permits, scripted detections."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from app.fixtures import SiteData
from app.models import Activity, Area, DetectionEvent, GasTest, LiftPlan, Permit, PermitType, Role, Worker
from app.rules import RULES_BY_ID
from app.rules.base import RuleSettings
from app.rules.config import EngineConfig, load_config
from app.rules.engine import RuleEngine

T0 = datetime(2026, 3, 10, 8, 0)
WORK = [[10.0, 10.0], [20.0, 10.0], [20.0, 20.0], [10.0, 20.0]]  # 10 x 10 m work area
INSIDE = (15.0, 15.0)


def at(h: int = 8, m: int = 0, s: int = 0) -> datetime:
    return T0.replace(hour=h, minute=m, second=s)


class Site:
    def __init__(self):
        self.workers: dict[str, Worker] = {}
        self.permits: list[Permit] = []
        self.gas_tests: list[GasTest] = []
        self.lift_plans: list[LiftPlan] = []
        self.events: list[DetectionEvent] = []

    def permit(self, pid: str, ptype: PermitType, crew: dict[str, Role], start: datetime = at(8),
               end: datetime = at(14), polygon=WORK, **conditions) -> Permit:
        for w, role in crew.items():
            self.workers[w] = Worker(id=w, role=role)
        p = Permit(id=pid, type=ptype, area_id="A01", description=f"test {ptype.value}", work_polygon=polygon,
                   valid_from=start, valid_to=end, issuer="AA-01", crew=list(crew), **conditions)
        self.permits.append(p)
        return p

    def hot_work(self, pid: str = "HW-1", welder: str = "W-1", fire_watch: str = "W-2", **kw) -> Permit:
        return self.permit(pid, PermitType.hot_work, {welder: Role.welder, fire_watch: Role.fire_watch},
                           gas_test_required=True, gas_test_max_age_min=120, fire_watch_required=True,
                           fire_watch_post_work_min=60, **kw)

    def confined_space(self, pid: str = "CS-1", entrants=("W-1", "W-2", "W-3"), attendant: str = "W-4",
                       max_entrants: int = 2, **kw) -> Permit:
        crew = {e: Role.fitter for e in entrants} | {attendant: Role.attendant}
        return self.permit(pid, PermitType.confined_space, crew, gas_test_required=True, gas_test_max_age_min=60,
                           attendant_required=True, max_entrants=max_entrants, **kw)

    def event(self, subject: str, t: datetime, activity: Activity, pos=INSIDE, conf: float = 0.9,
              vehicle: bool = False) -> None:
        self.events.append(DetectionEvent(
            id=0, time=t, camera_id="CAM-01", area_id="A01", worker_id=None if vehicle else subject,
            vehicle_id=subject if vehicle else None, x=pos[0], y=pos[1], activity=activity, ppe=None,
            confidence=conf,
        ))

    def series(self, subject: str, start: datetime, end: datetime, activity: Activity, every_s: int = 60,
               **kw) -> None:
        """One detection every ``every_s`` seconds in ``[start, end)``."""
        t = start
        while t < end:
            self.event(subject, t, activity, **kw)
            t += timedelta(seconds=every_s)

    def gas(self, pid: str, taken: datetime, recorded: datetime | None = None) -> None:
        self.gas_tests.append(GasTest(id=f"GT-{len(self.gas_tests) + 1:04d}", permit_id=pid, time=taken,
                                      recorded_at=recorded or taken + timedelta(seconds=30), lel_pct=0.1,
                                      o2_pct=20.8, h2s_ppm=0.0, tester="AGT-01"))

    def lift(self, pid: str, vehicle: str, footprint, start: datetime, end: datetime) -> LiftPlan:
        lp = LiftPlan(id=f"LP-{len(self.lift_plans) + 1:02d}", permit_id=pid, vehicle_id=vehicle, area_id="A01",
                      footprint=footprint, start=start, end=end)
        self.lift_plans.append(lp)
        return lp

    def data(self) -> SiteData:
        events = sorted(self.events, key=lambda e: (e.time, e.worker_id or e.vehicle_id or ""))
        for i, e in enumerate(events, start=1):
            e.id = i
        area = Area(id="A01", name="Test area", polygon=[[0, 0], [40, 0], [40, 30], [0, 30]],
                    hazard_tags=["hydrocarbon"], camera_ids=["CAM-01"])
        return SiteData(areas=[area], workers=list(self.workers.values()), permits=self.permits,
                        gas_tests=self.gas_tests, lift_plans=self.lift_plans, events=events)


def config(rule_id: str | None = None, **overrides) -> EngineConfig:
    """The real config/rules.yaml, with ``overrides`` applied to one rule's thresholds."""
    cfg = load_config()
    if rule_id and overrides:
        s = cfg.rules[rule_id]
        cfg.rules[rule_id] = RuleSettings(s.severity, {**s.params, **overrides})
    return cfg


def run(site: Site, rule_id: str, start: datetime = at(7, 50), end: datetime = at(15), **overrides):
    """Replay ``site`` through one rule and return its flags."""
    engine = RuleEngine(site.data(), config(rule_id, **overrides), rules=[RULES_BY_ID[rule_id]],
                        start=start, end=end)
    return engine.run()


def with_config(cfg: EngineConfig, **engine_fields) -> EngineConfig:
    return replace(cfg, **engine_fields)
