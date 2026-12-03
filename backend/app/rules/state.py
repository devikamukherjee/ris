"""The site as the rules see it at one instant.

``SiteState`` indexes ``SiteData`` once. ``SiteState.at(t)`` returns a ``SiteView`` that
only exposes what the system could know at ``t``: detections up to ``t`` and gas tests
whose record had arrived by ``t``. Rules read the site only through a view, so they
can't look ahead, and they can't see ground truth because ``SiteData`` doesn't hold it.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from functools import cached_property
from datetime import datetime, timedelta
from typing import Callable

from app.fixtures import SiteData
from app.models import Activity, GasTest, LiftPlan, Permit, PermitStatus, PermitType, Role
from app.rules.base import Detection
from app.rules.geometry import distance_outside

# An entry or exit counts for a confined-space permit if it is this close to the work area.
MANWAY_TOLERANCE_M = 1.0


class SiteState:
    def __init__(self, site: SiteData):
        self.site = site
        self.permits = sorted(site.permits, key=lambda p: p.id)
        # Plain tuples: reading attributes off ORM objects is slow in the evaluation loop.
        self._windows = [(p.valid_from, p.valid_to, p.status, p.type, p) for p in self.permits]
        self.roles: dict[str, Role] = {w.id: w.role for w in site.workers}
        self._permits_of: dict[str, list[Permit]] = defaultdict(list)
        for p in self.permits:
            for w in p.crew:
                self._permits_of[w].append(p)

        events = sorted((Detection.of(e) for e in site.events), key=lambda e: (e.time, e.id))
        by_subject: dict[str, list[Detection]] = defaultdict(list)
        for e in events:
            by_subject[e.worker_id or e.vehicle_id or ""].append(e)
        self._events = dict(by_subject)
        self._event_times = {s: [e.time for e in evs] for s, evs in self._events.items()}

        gas: dict[str, list[GasTest]] = defaultdict(list)
        for g in sorted(site.gas_tests, key=lambda g: (g.recorded_at, g.id)):
            gas[g.permit_id].append(g)
        self._gas = dict(gas)
        self._gas_times = {pid: [g.recorded_at for g in tests] for pid, tests in self._gas.items()}

        self.lift_plans = sorted(site.lift_plans, key=lambda lp: lp.id)

        # Entries and exits at each confined space, from manway detections.
        self._manway: dict[str, list[Detection]] = {}
        for p in self.permits:
            if p.type == PermitType.confined_space:
                self._manway[p.id] = [
                    e for e in events
                    if e.activity in (Activity.entering_cs, Activity.exiting_cs)
                    and p.valid_from <= e.time <= p.valid_to
                    and distance_outside(p.work_polygon, e.x, e.y) <= MANWAY_TOLERANCE_M
                ]
                self._manway[p.id].sort(key=lambda e: (e.time, e.id))
        self._manway_times = {pid: [e.time for e in evs] for pid, evs in self._manway.items()}

    def at(self, t: datetime, max_gap: timedelta = timedelta(minutes=3)) -> "SiteView":
        return SiteView(self, t, max_gap)


@dataclass(frozen=True)
class SiteView:
    """Read-only view of the site at time ``t``.

    ``max_gap``: an observation older than this no longer says what a subject is doing
    now, and a gap this long between two observations breaks a streak.
    """

    state: SiteState
    t: datetime
    max_gap: timedelta

    # -- permits and people --
    @cached_property
    def _active(self) -> list[tuple[PermitType, Permit]]:
        return [(ptype, p) for start, end, status, ptype, p in self.state._windows
                if status == PermitStatus.active and start <= self.t <= end]

    def active_permits(self, *types: PermitType) -> list[Permit]:
        return [p for ptype, p in self._active if not types or ptype in types]

    def expired_permits(self, within: timedelta) -> list[Permit]:
        """Permits whose ``valid_to`` passed less than ``within`` ago."""
        return [p for p in self.state.permits if p.valid_to < self.t <= p.valid_to + within]

    def permit_of(self, worker_id: str) -> Permit | None:
        """The active permit this worker is on now, if any."""
        for p in self.state._permits_of.get(worker_id, []):
            if p.status == PermitStatus.active and p.valid_from <= self.t <= p.valid_to:
                return p
        return None

    def crew_with_role(self, permit: Permit, role: Role) -> list[str]:
        return [w for w in permit.crew if self.state.roles.get(w) == role]

    # -- detections --
    def events(self, subject: str, since: datetime | None = None) -> list[Detection]:
        """``subject``'s detections in ``[since, t]``, oldest first."""
        times = self.state._event_times.get(subject)
        if not times:
            return []
        hi = bisect_right(times, self.t)
        lo = 0 if since is None else bisect_left(times, since)
        return self.state._events[subject][lo:hi]

    def streak(self, subject: str, pred: Callable[[Detection], bool],
               since: datetime | None = None) -> list[Detection]:
        """The run of most recent detections of ``subject`` that all satisfy ``pred``,
        oldest first. Empty if the latest detection fails ``pred`` or is older than
        ``max_gap``. A gap longer than ``max_gap`` between detections ends the run."""
        evs = self.events(subject, since)
        if not evs or self.t - evs[-1].time > self.max_gap:
            return []
        run: list[Detection] = []
        for e in reversed(evs):
            if not pred(e) or (run and run[-1].time - e.time > self.max_gap):
                break
            run.append(e)
        run.reverse()
        return run

    def last_matching(self, subject: str, pred: Callable[[Detection], bool],
                      since: datetime | None = None) -> Detection | None:
        for e in reversed(self.events(subject, since)):
            if pred(e):
                return e
        return None

    # -- gas tests --
    def gas_tests(self, permit_id: str) -> list[GasTest]:
        """Tests for this permit whose record had arrived by ``t``, by time taken."""
        times = self.state._gas_times.get(permit_id, [])
        visible = self.state._gas.get(permit_id, [])[: bisect_right(times, self.t)]
        return sorted(visible, key=lambda g: (g.time, g.id))

    # -- lifts --
    def lifts_in_window(self) -> list[LiftPlan]:
        """Lift plans whose planned window includes ``t``."""
        return [lp for lp in self.state.lift_plans if lp.start <= self.t <= lp.end]

    # -- confined spaces --
    def occupants(self, permit_id: str) -> dict[str, Detection]:
        """Who is inside this permit's confined space now, with their entry detection,
        from entries and exits logged at the manway."""
        times = self.state._manway_times.get(permit_id, [])
        inside: dict[str, Detection] = {}
        for e in self.state._manway.get(permit_id, [])[: bisect_right(times, self.t)]:
            if e.activity == Activity.entering_cs:
                inside[e.worker_id or ""] = e
            else:
                inside.pop(e.worker_id or "", None)
        return inside
