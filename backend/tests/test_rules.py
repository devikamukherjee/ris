"""Unit tests per rule: a positive case, a negative case and the edges, on hand-built sites.

Times are on the simulated shift clock. Detections come every 60 s unless a test says
otherwise. Default thresholds are the ones in config/rules.yaml.
"""

from app.models import Activity, PermitType, Role, Severity
from tests.rulekit import WORK, Site, at, run

A = Activity


def evidence(flag, kind, name=None):
    return [e for e in flag.evidence if e["kind"] == kind and (name is None or e.get("name") == name)]


def measured(flag, name):
    return evidence(flag, "measurement", name)[0]["value"]


# --- R-AREA ---------------------------------------------------------------------


def cold(site, pid="CW-1", crew=("W-1",), **kw):
    return site.permit(pid, PermitType.cold_work, {w: Role.fitter for w in crew}, **kw)


def test_area_flags_sustained_breach_once():
    s = Site()
    cold(s)
    s.series("W-1", at(8, 10), at(8, 20), A.fitting)
    s.series("W-1", at(8, 20), at(8, 24), A.fitting, pos=(24.0, 15.0))  # 4 m outside
    s.series("W-1", at(8, 24), at(8, 40), A.fitting)
    [flag] = run(s, "R-AREA")
    assert flag.created_at == at(8, 21)  # second reading outside: 60 s
    assert flag.permit_ids == ["CW-1"] and flag.clause_ids == ["PTW-3.2"] and flag.severity == Severity.warning
    assert measured(flag, "max_distance_outside_m") == 4.0


def test_area_ignores_work_inside():
    s = Site()
    cold(s)
    s.series("W-1", at(8, 10), at(9), A.fitting, pos=(19.5, 10.5))
    assert run(s, "R-AREA") == []


def test_area_jitter_below_persistence_is_not_flagged():
    s = Site()
    cold(s)
    s.series("W-1", at(8, 10), at(8, 30), A.fitting)
    s.series("W-1", at(8, 30, 1), at(8, 30, 3), A.fitting, every_s=1, pos=(20.5, 15.0))  # 0.5 m out for 2 s
    assert run(s, "R-AREA") == []


def test_area_persistence_boundary_is_inclusive_and_tolerance_applies():
    s = Site()
    cold(s)
    s.event("W-1", at(8, 30), A.fitting, pos=(23.0, 15.0))
    s.event("W-1", at(8, 31), A.fitting, pos=(23.0, 15.0))  # exactly 60 s
    s.event("W-1", at(8, 32), A.fitting)
    assert len(run(s, "R-AREA")) == 1
    s = Site()
    cold(s)
    s.series("W-1", at(8, 30), at(8, 40), A.fitting, pos=(20.2, 15.0))  # within 0.25 m tolerance
    assert run(s, "R-AREA") == []


def test_area_ignores_absent_readings_and_expired_permits():
    s = Site()
    cold(s, end=at(9))
    s.series("W-1", at(8, 30), at(8, 40), A.absent, pos=(30.0, 15.0))
    s.series("W-1", at(9, 5), at(9, 20), A.fitting, pos=(30.0, 15.0))
    assert run(s, "R-AREA") == []


# --- R-GAS-AGE ------------------------------------------------------------------


def hot_site(**kw):
    s = Site()
    s.hot_work(**kw)
    s.series("W-2", at(8, 10), at(13), A.watching)
    return s


def test_gas_age_flags_stale_test_during_hot_work():
    s = hot_site()
    s.gas("HW-1", at(8, 5))
    s.series("W-1", at(8, 20), at(10, 30), A.welding)
    [flag] = run(s, "R-GAS-AGE")
    assert flag.created_at == at(10, 6)  # due 10:05, 60 s grace
    assert flag.clause_ids == ["PTW-4.2"] and flag.severity == Severity.critical
    [gas] = evidence(flag, "gas_test")
    assert gas["age_min"] == 121 and measured(flag, "overdue_min") == 1


def test_gas_age_quiet_when_retested_in_time():
    s = hot_site()
    s.gas("HW-1", at(8, 5))
    s.gas("HW-1", at(9, 50))
    s.series("W-1", at(8, 20), at(10, 30), A.welding)
    assert run(s, "R-GAS-AGE") == []


def test_gas_age_late_record_trips_default_but_not_a_longer_grace():
    s = hot_site()
    s.gas("HW-1", at(8, 5))
    s.gas("HW-1", at(10, 3), recorded=at(10, 7))  # taken in time, record 4 min late
    s.series("W-1", at(8, 20), at(10, 30), A.welding)
    [flag] = run(s, "R-GAS-AGE")
    assert flag.created_at == at(10, 6)
    assert run(s, "R-GAS-AGE", grace_s=180) == []


def test_gas_age_needs_hot_work_in_progress():
    s = hot_site()
    s.gas("HW-1", at(8, 5))
    s.series("W-1", at(8, 20), at(10, 0), A.welding)
    s.series("W-1", at(10, 0), at(10, 30), A.idle)  # stopped 5+ min before the test expired
    assert run(s, "R-GAS-AGE") == []


def test_gas_age_with_no_test_on_record_flags_at_first_hot_work():
    s = hot_site()
    s.series("W-1", at(8, 20), at(8, 40), A.welding)
    [flag] = run(s, "R-GAS-AGE")
    assert flag.created_at == at(8, 20)
    assert measured(flag, "gas_tests_on_record") == 0


def test_gas_age_confined_space_uses_60_minutes_while_occupied():
    s = Site()
    s.confined_space()
    s.gas("CS-1", at(8, 5))
    s.event("W-1", at(8, 20), A.entering_cs)
    s.event("W-1", at(9, 30), A.exiting_cs)
    [flag] = run(s, "R-GAS-AGE")
    assert flag.created_at == at(9, 6) and flag.clause_ids == ["PTW-4.3"]
    s = Site()
    s.confined_space()
    s.gas("CS-1", at(8, 5))
    s.event("W-1", at(8, 20), A.entering_cs)
    s.event("W-1", at(9, 0), A.exiting_cs)
    assert run(s, "R-GAS-AGE") == []


# --- R-FIRE-WATCH ---------------------------------------------------------------


def watch_site(absent_from=None, absent_to=None, every_s=60, conf=0.9, watch_until=at(11, 5)):
    s = Site()
    s.hot_work()
    s.series("W-1", at(8, 20), at(10), A.welding)  # last hot work 09:59
    t = at(8, 10)
    if absent_from:
        s.series("W-2", t, absent_from, A.watching)
        s.series("W-2", absent_from, absent_to, A.absent, every_s=every_s, conf=conf)
        t = absent_to
    s.series("W-2", t, watch_until, A.watching)
    return s


def test_fire_watch_absent_during_hot_work():
    [flag] = run(watch_site(at(9), at(9, 10)), "R-FIRE-WATCH")
    assert flag.created_at == at(9, 1)
    assert flag.severity == Severity.critical and flag.clause_ids == ["PTW-5.2"]
    assert flag.detector_confidence == 0.9


def test_fire_watch_present_is_quiet():
    assert run(watch_site(), "R-FIRE-WATCH") == []


def test_fire_watch_short_occlusion_is_not_flagged_but_a_long_one_is():
    assert run(watch_site(at(9), at(9, 0, 55), every_s=10, conf=0.5), "R-FIRE-WATCH") == []  # 50 s
    [flag] = run(watch_site(at(9), at(9, 1, 15), every_s=10, conf=0.5), "R-FIRE-WATCH")  # 70 s
    assert flag.detector_confidence == 0.5


def test_fire_watch_ignores_low_confidence_absence():
    assert run(watch_site(at(9), at(9, 10), conf=0.2), "R-FIRE-WATCH") == []


def test_fire_watch_leaving_early_after_hot_work_is_a_warning():
    s = watch_site(at(10, 30), at(11, 5), watch_until=at(10, 30))
    [flag] = run(s, "R-FIRE-WATCH")
    assert flag.created_at == at(10, 31)
    assert flag.severity == Severity.warning and flag.clause_ids == ["PTW-5.3"]
    assert measured(flag, "min_since_hot_work_ended") == 32


def test_fire_watch_may_leave_after_the_post_work_period():
    s = watch_site(at(11), at(11, 20), watch_until=at(11))  # 61 min after last hot work
    assert run(s, "R-FIRE-WATCH") == []


# --- R-EXPIRED ------------------------------------------------------------------


def test_expired_flags_work_continuing_after_valid_to():
    s = Site()
    cold(s, end=at(10))
    s.series("W-1", at(8, 10), at(10, 20), A.fitting)
    [flag] = run(s, "R-EXPIRED")
    assert flag.created_at == at(10, 2) and flag.clause_ids == ["PTW-3.3"]
    assert measured(flag, "min_after_expiry") == 2 and measured(flag, "workers_seen") == 1


def test_expired_quiet_when_work_stops_in_time_or_within_grace():
    s = Site()
    cold(s, end=at(10))
    s.series("W-1", at(8, 10), at(10, 1, 30), A.fitting)  # last reading 10:01, inside the 120 s grace
    assert run(s, "R-EXPIRED") == []


def test_expired_ignores_crew_now_on_a_follow_on_permit():
    s = Site()
    cold(s, end=at(10))
    cold(s, pid="CW-2", start=at(10), end=at(12))  # same crew, same place
    s.series("W-1", at(8, 10), at(11), A.fitting)
    assert run(s, "R-EXPIRED") == []


def test_expired_ignores_idle_crew_and_work_elsewhere():
    s = Site()
    cold(s, end=at(10))
    s.series("W-1", at(10), at(10, 30), A.idle)
    s.series("W-1", at(10, 30), at(10, 50), A.fitting, pos=(35.0, 25.0))
    assert run(s, "R-EXPIRED") == []


# --- R-SIMOPS -------------------------------------------------------------------


def lift_site(footprint, hot_start=at(8), lifting=A.lift_in_progress):
    s = Site()
    s.hot_work(start=hot_start)
    s.permit("LF-1", PermitType.lifting, {"W-5": Role.crane_op, "W-6": Role.banksman})
    s.lift("LF-1", "CR-1", footprint, at(9), at(9, 30))
    s.series("CR-1", at(9), at(9, 30), lifting, vehicle=True)
    return s


def rect(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def test_simops_flags_lift_over_active_hot_work():
    [flag] = run(lift_site(rect(18, 12, 26, 18)), "R-SIMOPS")
    assert flag.created_at == at(9, 1)
    assert flag.permit_ids == ["HW-1", "LF-1"] and flag.clause_ids == ["PTW-7.1"]
    assert measured(flag, "overlap_m2") == 12.0
    assert evidence(flag, "lift_plan")[0]["lift_plan_id"] == "LP-01"


def test_simops_quiet_when_footprint_clear_or_only_touching():
    assert run(lift_site(rect(21, 12, 29, 18)), "R-SIMOPS") == []
    assert run(lift_site(rect(20, 12, 28, 18)), "R-SIMOPS") == []


def test_simops_quiet_when_hot_work_permit_not_active_or_crane_not_lifting():
    assert run(lift_site(rect(18, 12, 26, 18), hot_start=at(10)), "R-SIMOPS") == []
    assert run(lift_site(rect(18, 12, 26, 18), lifting=A.idle), "R-SIMOPS") == []


# --- R-CS-COUNT -----------------------------------------------------------------


def cs_site(entries, attendant_absent=None):
    s = Site()
    s.confined_space()
    s.gas("CS-1", at(8, 5))
    for worker, t_in, t_out in entries:
        s.event(worker, t_in, A.entering_cs)
        s.event(worker, t_out, A.exiting_cs)
    if attendant_absent:
        start, end, every = attendant_absent
        s.series("W-4", at(8, 10), start, A.attending)
        s.series("W-4", start, end, A.absent, every_s=every)
        s.series("W-4", end, at(10), A.attending)
    else:
        s.series("W-4", at(8, 10), at(10), A.attending)
    return s


def test_cs_count_flags_one_person_too_many():
    s = cs_site([("W-1", at(8, 20), at(9)), ("W-2", at(8, 21), at(9)), ("W-3", at(8, 30), at(8, 40))])
    [flag] = run(s, "R-CS-COUNT")
    assert flag.created_at == at(8, 30) and flag.clause_ids == ["PTW-6.1"]
    assert measured(flag, "people_inside") == 3


def test_cs_count_quiet_when_people_swap():
    s = cs_site([("W-1", at(8, 20), at(8, 25)), ("W-2", at(8, 21), at(9)), ("W-3", at(8, 30), at(8, 40))])
    assert run(s, "R-CS-COUNT") == []


def test_cs_count_persistence_and_manway_location():
    s = cs_site([("W-1", at(8, 20), at(9)), ("W-2", at(8, 21), at(9)), ("W-3", at(8, 30), at(8, 31))])
    assert run(s, "R-CS-COUNT", persistence_s=120) == []
    s = Site()
    s.confined_space()
    for w, t in (("W-1", at(8, 20)), ("W-2", at(8, 21))):
        s.event(w, t, A.entering_cs)
    s.event("W-3", at(8, 30), A.entering_cs, pos=(30.0, 15.0))  # 10 m away: a different space
    assert run(s, "R-CS-COUNT") == []


# --- R-CS-ATTENDANT -------------------------------------------------------------


def test_cs_attendant_flags_absence_while_occupied():
    s = cs_site([("W-1", at(8, 20), at(9))], attendant_absent=(at(8, 40), at(8, 50), 60))
    [flag] = run(s, "R-CS-ATTENDANT")
    assert flag.created_at == at(8, 41) and flag.clause_ids == ["PTW-6.2"]
    assert measured(flag, "people_inside") == 1


def test_cs_attendant_quiet_when_space_empty():
    s = cs_site([("W-1", at(8, 20), at(8, 35))], attendant_absent=(at(8, 40), at(8, 50), 60))
    assert run(s, "R-CS-ATTENDANT") == []


def test_cs_attendant_short_absence_not_flagged():
    s = cs_site([("W-1", at(8, 20), at(9))], attendant_absent=(at(8, 40), at(8, 40, 55), 10))  # 50 s
    assert run(s, "R-CS-ATTENDANT") == []


# --- R-ACTIVITY-MISMATCH --------------------------------------------------------


def grind_site(minutes, conf=0.9, ptype=PermitType.cold_work):
    s = Site()
    role = Role.welder if ptype == PermitType.hot_work else Role.fitter
    s.permit("P-1", ptype, {"W-1": role})
    s.series("W-1", at(8, 10), at(9), A.fitting)
    s.series("W-1", at(9), at(9, minutes), A.grinding, conf=conf)
    s.series("W-1", at(9, minutes), at(9, 30), A.fitting)
    return s


def test_activity_mismatch_flags_sustained_grinding_on_cold_work():
    [flag] = run(grind_site(5), "R-ACTIVITY-MISMATCH")
    assert flag.created_at == at(9, 3)  # 180 s of grinding readings
    assert flag.clause_ids == ["PTW-8.1", "PTW-5.1"] and flag.detector_confidence == 0.9
    assert measured(flag, "hot_activity_s") == 180


def test_activity_mismatch_short_burst_not_flagged():
    assert run(grind_site(3), "R-ACTIVITY-MISMATCH") == []  # readings at 0, 1, 2 min: 120 s


def test_activity_mismatch_not_on_hot_work_and_not_below_min_confidence():
    assert run(grind_site(10, ptype=PermitType.hot_work), "R-ACTIVITY-MISMATCH") == []
    assert run(grind_site(10, conf=0.2), "R-ACTIVITY-MISMATCH") == []


def test_activity_mismatch_streak_broken_by_other_activity():
    s = Site()
    s.permit("P-1", PermitType.cold_work, {"W-1": Role.fitter})
    for m, act in enumerate([A.grinding, A.grinding, A.fitting, A.grinding, A.grinding, A.fitting]):
        s.event("W-1", at(9, m), act)
    assert run(s, "R-ACTIVITY-MISMATCH") == []
