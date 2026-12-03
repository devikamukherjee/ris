"""Deterministic rule engine: one module per rule, thresholds in ``config/rules.yaml``.

Nothing in this package reads ground truth or calls the LLM.
"""

from app.rules import activity_mismatch, area, cs_attendant, cs_count, expired, fire_watch, gas_age, simops
from app.rules.base import Finding, Rule, RuleSettings

ALL_RULES: tuple[Rule, ...] = (
    area.RULE,
    gas_age.RULE,
    fire_watch.RULE,
    expired.RULE,
    simops.RULE,
    cs_count.RULE,
    cs_attendant.RULE,
    activity_mismatch.RULE,
)
RULES_BY_ID = {r.rule_id: r for r in ALL_RULES}

__all__ = ["ALL_RULES", "RULES_BY_ID", "Finding", "Rule", "RuleSettings"]
