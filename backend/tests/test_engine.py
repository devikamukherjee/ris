"""The engine around the rules: episodes, config validation, what a view can see, and the
boundaries the rules must keep (no ground truth, no LLM, real clauses only)."""

import asyncio
import re
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from app.models import Activity, FlagStatus, PermitType, Role
from app.procedure import load_clauses
from app.rules import ALL_RULES, RULES_BY_ID
from app.rules import geometry as geo
from app.rules.config import CONFIG_PATH, RuleConfigError, parse_config
from app.rules.engine import RuleEngine
from app.rules.state import SiteState
from app.sim.replay import Replay
from tests.rulekit import Site, at, config, run, with_config

A = Activity
RULES_DIR = Path(__file__).resolve().parents[1] / "app" / "rules"


def breach_site(*windows):
    """A fitter on CW-1 who steps 4 m outside the work area during each (start, end) window."""
    s = Site()
    s.permit("CW-1", PermitType.cold_work, {"W-1": Role.fitter})
    t = at(8, 10)
    for start, end in windows:
        s.series("W-1", t, start, A.fitting)
        s.series("W-1", start, end, A.fitting, pos=(24.0, 15.0))
        t = end
    s.series("W-1", t, at(12), A.fitting)
    return s


# --- Episodes and flags ---------------------------------------------------------


def test_one_flag_per_episode_with_sequential_ids_and_open_status():
    flags = run(breach_site((at(8, 30), at(8, 50))), "R-AREA")
    assert [f.id for f in flags] == ["F-0001"]
    assert flags[0].status == FlagStatus.open


def test_condition_must_clear_for_rearm_before_flagging_again():
    close = run(breach_site((at(8, 30), at(8, 35)), (at(8, 40), at(8, 45))), "R-AREA")  # clear 5 min
    apart = run(breach_site((at(8, 30), at(8, 35)), (at(9), at(9, 5))), "R-AREA")  # clear 25 min
    assert len(close) == 1
    assert [f.id for f in apart] == ["F-0001", "F-0002"]


def test_engine_refuses_to_go_back_in_time_and_reset_starts_over():
    engine = RuleEngine(breach_site((at(8, 30), at(8, 40))).data(), config(), rules=[RULES_BY_ID["R-AREA"]],
                        start=at(7, 50), end=at(12))
    first = [f.model_dump() for f in engine.run()]
    with pytest.raises(ValueError):
        engine.evaluate(at(8))
    engine.reset()
    assert engine.flags == [] and engine.now == at(7, 50)
    assert [f.model_dump() for f in engine.run()] == first


# --- What a view can see --------------------------------------------------------


def test_view_never_shows_future_detections_or_unarrived_gas_records():
    s = breach_site((at(8, 30), at(8, 40)))
    s.gas("CW-1", at(8, 25), recorded=at(8, 35))
    view = SiteState(s.data()).at(at(8, 32))
    assert view.events("W-1") and all(e.time <= at(8, 32) for e in view.events("W-1"))
    assert view.gas_tests("CW-1") == []
    assert len(SiteState(s.data()).at(at(8, 35)).gas_tests("CW-1")) == 1


def test_streak_ends_at_a_gap_and_goes_stale():
    s = Site()
    s.permit("CW-1", PermitType.cold_work, {"W-1": Role.fitter})
    s.event("W-1", at(9), A.grinding)
    s.event("W-1", at(9, 10), A.grinding)  # 10 min gap > max_gap
    state = SiteState(s.data())
    grinding = lambda e: e.activity == A.grinding  # noqa: E731
    assert len(state.at(at(9, 10), timedelta(minutes=3)).streak("W-1", grinding)) == 1
    assert state.at(at(9, 20), timedelta(minutes=3)).streak("W-1", grinding) == []


def test_rules_are_pure_functions_of_the_view():
    s = breach_site((at(8, 30), at(8, 40)))
    view = SiteState(s.data()).at(at(8, 35))
    cfg = config()
    for rule in ALL_RULES:
        assert rule.check(view, cfg.rules[rule.rule_id]) == rule.check(view, cfg.rules[rule.rule_id])


# --- Boundaries -----------------------------------------------------------------


def test_rules_package_never_touches_ground_truth_or_the_llm():
    for path in RULES_DIR.glob("*.py"):
        text = path.read_text()
        for banned in ("GroundTruth", "ground_truth", "scoring", "scenarios", "ollama", "app.llm"):
            assert banned not in text, f"{path.name} mentions {banned}"


def test_rule_ids_and_clauses_are_declared_and_real():
    clauses = {c.clause_id for c in load_clauses()}
    assert len(RULES_BY_ID) == len(ALL_RULES) == 8
    for rule in ALL_RULES:
        assert re.fullmatch(r"R-[A-Z-]+", rule.rule_id)
        assert rule.clause_ids and set(rule.clause_ids) <= clauses, rule.rule_id


# --- Config ---------------------------------------------------------------------


def raw_config():
    return yaml.safe_load(CONFIG_PATH.read_text())


def test_shipped_config_is_valid_and_complete():
    cfg = parse_config(raw_config(), ALL_RULES)
    assert set(cfg.rules) == set(RULES_BY_ID)
    for rule in ALL_RULES:
        assert set(cfg.rules[rule.rule_id].params) == set(rule.params)


@pytest.mark.parametrize("mutate, message", [
    (lambda c: c["rules"].update({"R-NOPE": {}}), "unknown rules"),
    (lambda c: c["rules"]["R-AREA"].pop("persistence_s"), "missing"),
    (lambda c: c["rules"]["R-AREA"].update({"persistance_s": 60}), "unknown"),
    (lambda c: c["rules"]["R-AREA"].update({"severity": "urgent"}), "severity"),
    (lambda c: c["engine"].pop("tick_s"), "engine"),
    (lambda c: c["engine"].update({"rearm_s": 0}), "positive"),
])
def test_config_errors_fail_loudly(mutate, message):
    raw = raw_config()
    mutate(raw)
    with pytest.raises(RuleConfigError, match=message):
        parse_config(raw, ALL_RULES)


def test_config_severity_override_reaches_flags():
    raw = raw_config()
    raw["rules"]["R-AREA"]["severity"] = "critical"
    engine = RuleEngine(breach_site((at(8, 30), at(8, 40))).data(), parse_config(raw, ALL_RULES),
                        rules=[RULES_BY_ID["R-AREA"]], start=at(7, 50), end=at(12))
    assert [f.severity.value for f in engine.run()] == ["critical"]


# --- Geometry -------------------------------------------------------------------

SQUARE = [[0, 0], [10, 0], [10, 10], [0, 10]]


def test_contains_and_distance_outside():
    assert geo.contains(SQUARE, 5, 5) and geo.contains(SQUARE, 10, 5)
    assert not geo.contains(SQUARE, 10.1, 5)
    assert geo.distance_outside(SQUARE, 5, 5) == 0
    assert geo.distance_outside(SQUARE, 13, 14) == pytest.approx(5.0)


@pytest.mark.parametrize("other, expected", [
    ([[5, 5], [15, 5], [15, 15], [5, 15]], 25.0),  # corner overlap
    ([[2, 2], [4, 2], [4, 4], [2, 4]], 4.0),  # inside
    ([[10, 0], [20, 0], [20, 10], [10, 10]], 0.0),  # sharing an edge
    ([[30, 30], [40, 30], [40, 40], [30, 40]], 0.0),  # apart
    # 98 m2 diamond whose four tips (4 m2 each) stick out; both vertex orders.
    ([[5, -2], [12, 5], [5, 12], [-2, 5]], 98 - 4 * 4),
    ([[-2, 5], [5, 12], [12, 5], [5, -2]], 98 - 4 * 4),
])
def test_overlap_area(other, expected):
    assert geo.overlap_area(SQUARE, other) == pytest.approx(expected)
    assert geo.overlap_area(other, SQUARE) == pytest.approx(expected)


# --- Replay ---------------------------------------------------------------------


def replay_for(site, speed=60.0):
    waits: list[float] = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    engine = RuleEngine(site.data(), config(), rules=[RULES_BY_ID["R-AREA"]], start=at(8), end=at(9))
    return Replay(engine, speed=speed, sleep=fake_sleep), waits


def test_replay_waits_in_simulated_time_and_delivers_flags():
    replay, waits = replay_for(breach_site((at(8, 30), at(8, 40))))
    batches = []
    asyncio.run(replay.run(batches.append))
    assert replay.finished and replay.now == at(9)
    assert sum(waits) == pytest.approx(3600 / 60)  # one simulated hour at 60x is one real minute
    assert [[f.id for f in b] for b in batches] == [["F-0001"]]


def test_replay_pause_resume_and_reset():
    replay, _ = replay_for(breach_site((at(8, 30), at(8, 40))))

    def pause_on_flag(_flags):
        replay.pause()

    asyncio.run(replay.run(pause_on_flag))
    paused_at = replay.now
    assert not replay.finished and paused_at == at(8, 31)
    asyncio.run(replay.run())
    assert replay.finished and len(replay.engine.flags) == 1
    replay.reset()
    assert replay.now == at(8) and replay.engine.flags == []
    assert [f.id for f in replay.step_to(at(8, 35))] == ["F-0001"]


def test_replay_rejects_non_positive_speed():
    with pytest.raises(ValueError):
        replay_for(Site(), speed=0)


def test_tick_controls_how_soon_time_based_conditions_are_seen():
    s = Site()
    s.hot_work()
    s.gas("HW-1", at(8, 5))
    s.event("W-1", at(10, 4), A.welding)
    s.event("W-1", at(10, 8), A.welding)
    engine = RuleEngine(s.data(), with_config(config(), tick_s=300), rules=[RULES_BY_ID["R-GAS-AGE"]],
                        start=at(8), end=at(11))
    # Overdue from 10:06; no detection or 5-minute tick lands until the 10:08 reading.
    assert [f.created_at for f in engine.run()] == [at(10, 8)]
