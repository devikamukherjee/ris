"""Score rule-engine flags against the seeded ground truth.

Evaluation only. Nothing in ``app.rules`` imports this module or reads ground truth.

    python -m app.sim.scoring        # replay the committed fixtures and print the report

A flag matches a scenario when it comes from the scenario's expected rule, names one of
its permits, and was raised between ``BEFORE`` before the scenario started and ``AFTER``
after it ended. Per rule:

- TP: true-violation scenarios with at least one flag
- FN: true-violation scenarios with none
- FP: decoy scenarios with a flag, plus flags that match no scenario at all
- TN: decoy scenarios with no flag
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from datetime import timedelta

from app.models import Flag, GroundTruthLabel, GroundTruthLabelValue

BEFORE = timedelta(minutes=1)
AFTER = timedelta(minutes=10)


@dataclass
class RuleScore:
    rule_id: str
    tp: int = 0
    fn: int = 0
    fp: int = 0
    tn: int = 0
    unmatched_flags: list[str] = field(default_factory=list)
    duplicate_flags: list[str] = field(default_factory=list)  # second and later flags for one scenario
    tripped_decoys: list[str] = field(default_factory=list)
    missed: list[str] = field(default_factory=list)

    @property
    def precision(self) -> float | None:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else None

    @property
    def recall(self) -> float | None:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else None


def matches(flag: Flag, label: GroundTruthLabel) -> bool:
    return (flag.rule_id == label.expected_rule_id
            and bool(set(flag.permit_ids) & set(label.permit_ids))
            and label.start - BEFORE <= flag.created_at <= label.end + AFTER)


def match_flags(flags: list[Flag], labels: list[GroundTruthLabel]) -> dict[str, str | None]:
    """Flag ID -> the scenario it matches (the earliest-starting candidate), or None."""
    out = {}
    for f in flags:
        candidates = sorted((lb for lb in labels if matches(f, lb)), key=lambda lb: (lb.start, lb.scenario_id))
        out[f.id] = candidates[0].scenario_id if candidates else None
    return out


def score(flags: list[Flag], labels: list[GroundTruthLabel]) -> dict[str, RuleScore]:
    rule_ids = sorted({lb.expected_rule_id for lb in labels} | {f.rule_id for f in flags})
    scores = {r: RuleScore(r) for r in rule_ids}
    matched = match_flags(flags, labels)
    flags_for: dict[str, list[str]] = {}
    for f in flags:
        sid = matched[f.id]
        if sid is None:
            scores[f.rule_id].unmatched_flags.append(f.id)
            scores[f.rule_id].fp += 1
        else:
            flags_for.setdefault(sid, []).append(f.id)
    for lb in labels:
        s = scores[lb.expected_rule_id]
        hit = flags_for.get(lb.scenario_id, [])
        s.duplicate_flags += hit[1:]
        if lb.label == GroundTruthLabelValue.true_violation:
            if hit:
                s.tp += 1
            else:
                s.fn += 1
                s.missed.append(lb.scenario_id)
        elif hit:
            s.fp += 1
            s.tripped_decoys.append(lb.scenario_id)
        else:
            s.tn += 1
    return scores


def _fmt(x: float | None) -> str:
    return "  n/a" if x is None else f"{x:5.2f}"


def format_report(scores: dict[str, RuleScore]) -> str:
    lines = ["Rule engine vs ground truth (one flag per scenario counts; duplicates listed)", ""]
    for s in scores.values():
        lines += [
            f"{s.rule_id}   precision {_fmt(s.precision)}   recall {_fmt(s.recall)}",
            "                     flagged   not flagged",
            f"  true violation   {s.tp:7d}   {s.fn:11d}",
            f"  decoy            {s.fp - len(s.unmatched_flags):7d}   {s.tn:11d}",
            f"  flags matching no scenario: {len(s.unmatched_flags)}",
        ]
        if s.tripped_decoys:
            lines.append(f"  decoys flagged: {', '.join(s.tripped_decoys)}")
        if s.missed:
            lines.append(f"  missed: {', '.join(s.missed)}")
        if s.duplicate_flags:
            lines.append(f"  duplicate flags: {', '.join(s.duplicate_flags)}")
        lines.append("")
    tp, fp, fn, tn = (sum(getattr(s, k) for s in scores.values()) for k in ("tp", "fp", "fn", "tn"))
    total = RuleScore("all", tp, fn, fp, tn)
    lines.append(f"ALL RULES   TP {tp}  FN {fn}  FP {fp}  TN {tn}   "
                 f"precision {_fmt(total.precision)}   recall {_fmt(total.recall)}")
    return "\n".join(lines)


def main() -> int:
    from app.fixtures import load_ground_truth, load_site
    from app.rules.engine import RuleEngine

    flags = RuleEngine(load_site()).run()
    print(format_report(score(flags, load_ground_truth())))
    print(f"\n{len(flags)} flags raised")
    return 0


if __name__ == "__main__":
    sys.exit(main())
