# Decisions

Choices the spec leaves open, with the reason for each. Newest at the bottom.

## M0 — Scaffold

**Repo location.** `~/Downloads/CHI_2027__LIFT/Graveyard/permit-guardian`, next to
`vaa-audit`. Because it is under `~/Downloads`, Claude Code also loads the VAA project's
`~/Downloads/CLAUDE.md`. A local `CLAUDE.md` says that file doesn't apply here.

**Python environment: pip + venv, uv if present.** uv isn't installed on the dev
machine. `make setup` uses uv when it finds it and falls back to `python -m venv` + pip.
The system `python3` is 3.10, so the Makefile picks `python3.12` (then 3.13, 3.11)
first. Override with `make setup PYTHON=...`.

**Dependencies use lower bounds, not a lockfile.** This is enough for a portfolio
project. If exact reproducibility matters later (for example, freezing the
environment before the study runs), add a `pip freeze` constraints file.

**Default model: `qwen2.5:7b-instruct`.** A 7B instruct model with reliable JSON-schema
structured output in Ollama. Change it with `OLLAMA_MODEL`. `make doctor` lists the
installed models and gives the `ollama pull` command if this one is missing.

**`make doctor` uses only the standard library.** It has to work before `make setup`,
so it queries Ollama's `/api/tags` (the endpoint behind `ollama list`) with `urllib`,
not the `ollama` package. When the app starts in M4, it does the same check with the
`ollama` package. Configuration (`app/config.py`) is a plain dataclass, not
pydantic-settings, for the same reason.

**A non-loopback `OLLAMA_HOST` is a warning, not an error.** A real deployment might
point at an on-prem GPU server inside the site boundary. The doctor warns, and the
network-guard test in M7 enforces whatever host is configured.

**FastAPI's `/docs` and `/redoc` are disabled.** Swagger UI and ReDoc load JS and CSS
from a CDN, which breaks the no-external-requests rule. `/openapi.json` still works.

**The API binds to 127.0.0.1, not 0.0.0.0.** This keeps the dev server off the LAN.

**Frontend scaffold deferred to M5.** Node isn't installed on the dev machine, so a
hand-written Vite/React scaffold couldn't be installed or built to check it. `make setup`
and `make dev` already handle `frontend/` once it exists.

**Unimplemented make targets fail loudly.** `seed`, `verify-audit`, `precompute` and
`study-export` exit 1 with the milestone that delivers them. They don't print a
success message for work that didn't happen.

**The spec is saved in `docs/spec.md`.** It is the reference for later milestones and
later sessions.

## M1 — Data

**Simulated time has no timezone.** All times are naive datetimes on the site clock
(shift 2026-03-10, 06:00 to 18:00). SQLModel now rejects naive datetimes by default,
so the fields are annotated `NaiveDatetime`.

**28 workers and 28 permits** (the spec says "about 25" and "about 30"). Fewer workers
couldn't staff 8 hot-work permits and 4 confined-space crews without someone being in
two places at once. The permits are 8 hot work, 7 cold work, 4 confined space, 4 line
break and 5 lifting (3 of them SIMOPS). Each worker's permits run back to back, the
way day-shift permits cluster around the start and end of the shift.

**Extra fields beyond the spec:**
- `GasTest.recorded_at`: when the test record reached the permit system. The
  late-record decoy needs this, and the rule engine may only see a test from this time.
- `Permit.description`: a one-line job description for the UI and the LLM.
- `Area.camera_ids`.
- `LiftPlan.kind` (`lift` or `vehicle_move`): one table covers both. The generator
  only produces lifts.

**How detections work.**
- Each worker on a job gets a detection event every 60 s. Scenario bursts are denser:
  1 s for position jitter and 10 s for occlusion.
- The `absent` activity means the detector couldn't see an assigned worker (a fire
  watch or attendant) at their post. Its confidence is how sure the detector is that
  they're gone.
- Inside a confined space there are no events. Occupancy comes from `entering_cs` and
  `exiting_cs` events at the manway.
- Worker IDs on detections stand for a pseudonymous badge-tag association (PTW-9.2).
  No biometric fields exist anywhere.

**Every confined-space crew has a standby fitter** working at the surface. The
over-count scenario is that person climbing in.

**Scenario counts: 32 true violations, 13 decoys** (`app/sim/scenarios.py`). That is
45 labelled scenarios, enough for 40 study trials plus 3 practice flags. The generator
doesn't decide which decoys trip a rule; the M2 rule thresholds do. The decoys are
built so that thresholds can catch some of them:
- occlusion confidence 0.35 to 0.6
- misread grinding confidence 0.4 to 0.58
- late gas record visible as stale for 1 to 3 min
- position jitter 0.5 m outside for 2 s

**Ground truth is stored separately.** It has its own table (`ground_truth`) and its
own fixture file (`ground_truth.json`) with its own loader. `SiteData`, which the rule
engine reads, doesn't contain it, and a test checks that no site fixture mentions the
labels.

**Fixtures are committed (about 1.9 MB).** A test fails if `data/fixtures` stops
matching `generate(42)`, so they can't go stale silently.

**Reseeding refuses to wipe a used database.** `make seed` stops if the database holds
flags, decisions or audit records. `make seed FORCE=1` overrides this.

**Procedure limits are invented for the fictional site:** LEL ≤ 1 %, O2 19.5 to
23.5 %, H2S < 5 ppm, gas tests valid 120 min for hot work and 60 min for confined
spaces, and a 60 min fire watch after hot work. A test checks that the generator's
constants match the clause text.

**`httpx` is kept for now.** Starlette's test client warns that `httpx` is deprecated
in favour of `httpx2`. Switching means installing a new package; that is left for a
later change.

## M2 — Rules

**Rules return findings, not flags.** Each rule is a pure function
`(SiteView at time t, settings) -> list[Finding]`. A `Finding` is a flag without an ID or
status. The engine assigns IDs and folds repeats of an episode into the flag already
raised. Rules can't set or change a status at all, so nothing in `app/rules/` can resolve
a flag; that takes a human decision (M3).

**Rules see only what the system could know at `t`.** `SiteState.at(t)` returns a view
with detections up to `t` and gas tests whose record had arrived by `t`. Rules read the
site only through it, so they can't look ahead. Ground truth isn't in `SiteData`, and a
test fails if any file in `app/rules/` mentions ground truth, the scenarios, the scorer
or the LLM. Scoring lives in `app/sim/scoring.py`.

**Persistence is measured between readings, not against the clock.** "Outside for 60 s"
means the first and last of an unbroken run of matching detections are at least 60 s
apart. This makes results independent of how often the engine evaluates. A gap longer
than `max_gap_s` (180 s) breaks a run, and a reading older than that no longer counts as
"now".

**Evaluation times** are every detection, every gas-record arrival and a 15 s tick.
Conditions that depend only on time passing, such as a gas test going out of date, are
seen within 15 s.

**Episodes.** An episode is a rule plus a key, for example (permit, worker). It raises
one flag. A new flag needs the condition to stay clear for `rearm_s` (600 s) first, so
a flickering condition doesn't produce a stream of flags.

**Choices per rule.**
- **R-GAS-AGE** also covers confined spaces (PTW-4.3, 60 min) while anyone is inside.
  There is no confined-space gas scenario, so the generated shift only exercises this in
  unit tests.
- **R-GAS-AGE** age counts from when the test was taken. The test only becomes visible
  when its record arrives, and that is what lets the late-record decoy trip. With no
  test on record, work is overdue from the permit's start.
- **R-FIRE-WATCH** needs the fire watch from the first hot work seen until 60 min after
  the last. Severity is critical during hot work and `post_work_severity` (warning)
  during the post-work watch. Each phase cites its own clause: PTW-5.2 during, PTW-5.3
  after. The rule only acts on a positive `absent` reading. A watch with no recent
  detection is treated as unknown, not absent.
- **R-EXPIRED** ignores crew who are now on another active permit, for example a
  follow-on permit for the same job.
- **R-CS-COUNT** counts entries and exits at the manway (within 1 m of the work area,
  inside the permit's validity window). Its persistence is 0 because PTW-6.1 allows no
  excess at all.
- **R-ACTIVITY-MISMATCH** applies to every permit type except hot work.

**Polygon geometry.** Point-in-polygon and distance work for any simple polygon.
Overlap area needs convex polygons (Sutherland-Hodgman clipping). Every polygon on this
site is a rectangle, so that is enough without adding shapely.

**Which decoys trip at the default thresholds (seed 42).** The thresholds were chosen
after measuring the decoys. The aim was an engine that is right about real violations
and wrong about some decoys, because the study needs some wrong flags.

| Decoy | Measured | Threshold | Trips |
|---|---|---|---|
| Tracker jitter | 0.5 m outside for 2 s | outside ≥ 60 s | 0 of 4 |
| Fire watch occluded | absent 47, 78 and 83 s, confidence 0.36–0.59 | absent ≥ 60 s, confidence ≥ 0.3 | 2 of 3 |
| Wire brush read as grinding | 2.3, 3.4 and 4.9 min of grinding readings, confidence 0.44–0.57 | ≥ 180 s, confidence ≥ 0.3 | 2 of 3 |
| Gas re-test recorded late | out of date on record for 101–106 s | overdue ≥ 60 s | 3 of 3 |

Result on seed 42: 39 flags. All 32 true violations are flagged, 7 decoys are flagged,
and no flag fires on normal work (precision 0.82, recall 1.00). Seeds 1, 7, 13, 99 and
2024 give the same recall and no false alarms on normal work, with 4 to 8 decoys
flagged, so the thresholds aren't fitted to one seed. `make evaluate` prints the
per-rule confusion matrices. The integration test fixes the per-rule decoy counts, so a
threshold change that alters the study's flag set fails the test until this table is
updated too.

**Raising `min_confidence` is the obvious fix, and it is deliberately not the default.**
At 0.6, no occlusion or misread decoy would trip. A real detector's confidence isn't
that well calibrated. The study exists to test whether people use confidence and
evidence to catch these cases themselves.

**Matching flags to scenarios** (`app/sim/scoring.py`) requires the same rule, a shared
permit, and a flag raised between 1 min before the scenario starts and 10 min after it
ends.

**Replay speed** is `PG_SIM_SPEED` (simulated seconds per real second, default 60). At
60× the 12-hour shift plays in about 12 minutes. `Replay.run` waits in simulated time
and can be paused, resumed and reset. M3 wires it to `/sim/*`.
