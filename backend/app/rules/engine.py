"""Runs every rule over simulated time and turns findings into flags.

At each evaluation time the engine builds the site view for that instant, runs each
rule, and raises a flag for each finding whose episode isn't already flagged. An episode
(rule + key) stays flagged while its condition keeps holding, and for ``rearm_s`` after
it clears, so a flickering condition gives one flag rather than many.

Evaluation times are every detection time, every gas-test arrival and a regular tick, so
rules see each new piece of evidence as it arrives and time-based conditions (a gas test
going out of date) are noticed within ``tick_s``.
"""

from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, timedelta
from typing import Iterable

from app.fixtures import SiteData
from app.models import Flag
from app.rules import ALL_RULES
from app.rules.base import Rule
from app.rules.config import EngineConfig, load_config
from app.rules.state import SiteState


def evaluation_times(site: SiteData, start: datetime, end: datetime, tick: timedelta) -> list[datetime]:
    times = {e.time for e in site.events} | {g.recorded_at for g in site.gas_tests}
    t = start
    while t <= end:
        times.add(t)
        t += tick
    return sorted(x for x in times if start <= x <= end)


class RuleEngine:
    def __init__(self, site: SiteData, config: EngineConfig | None = None, rules: Iterable[Rule] = ALL_RULES,
                 start: datetime | None = None, end: datetime | None = None):
        self.config = config or load_config()
        self.rules = tuple(rules)
        self.state = SiteState(site)
        times = [e.time for e in site.events] + [p.valid_from for p in site.permits]
        self.start = start or min(times)
        self.end = end or max([*times, *(p.valid_to for p in site.permits)]) + timedelta(hours=1)
        self.times = evaluation_times(site, self.start, self.end, timedelta(seconds=self.config.tick_s))
        self.reset()

    def reset(self) -> None:
        """Forget all flags and episodes and go back to the start of the shift."""
        self.flags: list[Flag] = []
        self._open: dict[tuple, datetime] = {}
        self._cursor = 0
        self.now = self.start

    def next_time(self) -> datetime | None:
        return self.times[self._cursor] if self._cursor < len(self.times) else None

    def evaluate(self, t: datetime) -> list[Flag]:
        """Run every rule at ``t`` and return the flags newly raised. ``t`` must not go back."""
        if t < self.now:
            raise ValueError(f"cannot evaluate {t} after {self.now}; call reset() first")
        self.now = t
        view = self.state.at(t, timedelta(seconds=self.config.max_gap_s))
        new: list[Flag] = []
        held = set()
        for rule in self.rules:
            for finding in rule.check(view, self.config.rules[rule.rule_id]):
                episode = (finding.rule_id, finding.key)
                held.add(episode)
                if episode not in self._open:
                    new.append(finding.to_flag(f"F-{len(self.flags) + len(new) + 1:04d}", t))
                self._open[episode] = t
        rearm = timedelta(seconds=self.config.rearm_s)
        for episode, last in list(self._open.items()):
            if episode not in held and t - last >= rearm:
                del self._open[episode]
        self.flags.extend(new)
        return new

    def advance_to(self, t: datetime) -> list[Flag]:
        """Evaluate every scheduled time up to and including ``t``."""
        stop = bisect_right(self.times, t)
        new: list[Flag] = []
        while self._cursor < stop:
            new += self.evaluate(self.times[self._cursor])
            self._cursor += 1
        return new

    def run(self) -> list[Flag]:
        """Replay the whole shift at full speed and return every flag raised."""
        self.advance_to(self.end)
        return self.flags
