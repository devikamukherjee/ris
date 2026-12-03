"""Load and validate ``config/rules.yaml``.

The file must give every rule exactly the thresholds that rule declares, so a typo or a
missing value fails at startup instead of silently changing what gets flagged.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

import yaml

from app.config import REPO_ROOT
from app.models import Severity
from app.rules.base import Rule, RuleSettings

CONFIG_PATH = REPO_ROOT / "config" / "rules.yaml"
ENGINE_KEYS = {"tick_s", "max_gap_s", "rearm_s"}


class RuleConfigError(ValueError):
    pass


@dataclass(frozen=True)
class EngineConfig:
    """tick_s: evaluate at least this often (s), as well as at every detection.
    max_gap_s: a detection older than this no longer describes "now" (s).
    rearm_s: a condition must stay clear this long before the same episode can flag again (s).
    """

    tick_s: int
    max_gap_s: int
    rearm_s: int
    rules: dict[str, RuleSettings]


def parse_config(raw: dict[str, Any], rules: Iterable[Rule]) -> EngineConfig:
    rules = list(rules)
    engine = raw.get("engine") or {}
    if set(engine) != ENGINE_KEYS:
        raise RuleConfigError(f"engine needs exactly {sorted(ENGINE_KEYS)}, got {sorted(engine)}")
    for key in ENGINE_KEYS:
        if not isinstance(engine[key], int) or engine[key] < 1:
            raise RuleConfigError(f"engine.{key} must be a positive whole number of seconds")

    section = raw.get("rules") or {}
    unknown = set(section) - {r.rule_id for r in rules}
    if unknown:
        raise RuleConfigError(f"unknown rules in config: {sorted(unknown)}")
    settings = {}
    for rule in rules:
        values = dict(section.get(rule.rule_id) or {})
        severity = values.pop("severity", rule.default_severity.value)
        try:
            severity = Severity(severity)
        except ValueError:
            raise RuleConfigError(f"{rule.rule_id}: unknown severity {severity!r}") from None
        if set(values) != set(rule.params):
            missing, extra = set(rule.params) - set(values), set(values) - set(rule.params)
            raise RuleConfigError(f"{rule.rule_id}: missing {sorted(missing)}, unknown {sorted(extra)}")
        settings[rule.rule_id] = RuleSettings(severity=severity, params=values)
    return EngineConfig(tick_s=engine["tick_s"], max_gap_s=engine["max_gap_s"], rearm_s=engine["rearm_s"],
                        rules=settings)


def load_config(path: Path = CONFIG_PATH, rules: Iterable[Rule] | None = None) -> EngineConfig:
    from app.rules import ALL_RULES

    return parse_config(yaml.safe_load(path.read_text()) or {}, ALL_RULES if rules is None else rules)
