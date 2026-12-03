"""Replay the committed seed-42 shift through every rule and score it against ground truth.

Prints a confusion matrix per rule. The asserted numbers are the study's flag set: if a
threshold change moves them, update DECISIONS.md and these numbers together.
"""

import json

import pytest

from app.fixtures import load_ground_truth, load_site
from app.models import GroundTruthLabelValue
from app.rules import RULES_BY_ID
from app.rules.engine import RuleEngine
from app.sim.scoring import format_report, score

# Decoys that trip the default thresholds, per rule (see DECISIONS.md, M2).
EXPECTED_TRIPPED_DECOYS = {"R-GAS-AGE": 3, "R-FIRE-WATCH": 2, "R-ACTIVITY-MISMATCH": 2}


@pytest.fixture(scope="module")
def flags():
    return RuleEngine(load_site()).run()


@pytest.fixture(scope="module")
def labels():
    return load_ground_truth()


@pytest.fixture(scope="module")
def scores(flags, labels, request):
    result = score(flags, labels)
    capman = request.config.pluginmanager.getplugin("capturemanager")
    with capman.global_and_fixture_disabled():
        print("\n\n" + format_report(result) + f"\n{len(flags)} flags raised\n")
    return result


def test_every_true_violation_is_flagged(scores):
    for s in scores.values():
        assert s.fn == 0, f"{s.rule_id} missed {s.missed}"


def test_no_flags_outside_the_scenarios_and_no_duplicates(scores):
    for s in scores.values():
        assert s.unmatched_flags == [], f"{s.rule_id} flagged normal work: {s.unmatched_flags}"
        assert s.duplicate_flags == [], f"{s.rule_id} flagged one scenario twice: {s.duplicate_flags}"


def test_decoys_that_trip_are_the_designed_ones(scores, labels):
    tripped = {s.rule_id: len(s.tripped_decoys) for s in scores.values() if s.tripped_decoys}
    assert tripped == EXPECTED_TRIPPED_DECOYS
    # Debouncing removes every tracker-jitter decoy.
    jitter = {lb.scenario_id for lb in labels if lb.kind == "decoy_area_jitter"}
    assert not jitter & set(scores["R-AREA"].tripped_decoys)
    # The study needs about 15% wrong flags out of about 40.
    assert sum(tripped.values()) >= 6


def test_flag_precision_and_recall_overall(scores, labels):
    tp = sum(s.tp for s in scores.values())
    fp = sum(s.fp for s in scores.values())
    assert tp == sum(lb.label == GroundTruthLabelValue.true_violation for lb in labels)
    assert tp / (tp + fp) == pytest.approx(32 / 39)


def test_flags_are_well_formed(flags):
    for f in flags:
        rule = RULES_BY_ID[f.rule_id]
        assert set(f.clause_ids) <= set(rule.clause_ids)
        assert f.evidence and any(e["kind"] == "permit" for e in f.evidence)
        assert f.detector_confidence is None or 0 <= f.detector_confidence <= 1
        json.dumps(f.model_dump(mode="json"))
    assert [f.id for f in flags] == [f"F-{i:04d}" for i in range(1, len(flags) + 1)]
    assert [f.created_at for f in flags] == sorted(f.created_at for f in flags)
