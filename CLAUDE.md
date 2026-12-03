# Working notes for Claude

## What this project is

A context-adaptive student digital twin. The Gate 1 research architecture is the
source of truth; `docs/assumptions.md` is normative for anything the code does.

## Non-negotiables

1. **Never fabricate a result.** If OULAD is absent, the adapter raises. It must
   never fall back to synthetic data silently. Any number from the synthetic
   fixture describes the estimator, never students.
2. **Never claim causal intervention effects.** `C` is assumed, not fitted
   (A-08). Scenario language is "under the model's assumed transition
   dynamics, ...".
3. **Never call the replay real-time.** It is retrospective (A-12).
4. **Never call digital traces physiological or multimodal sensing.** Physiological
   sensing is permanently out of scope.
5. **Never claim the latent state is the student's real knowledge or motivation.**
   T4 has not run (A-06).
6. **Expose failures.** A failing capability test is a result. Do not tune a
   threshold to make it pass.
7. **Be exact about what feeds the model.** The OULAD research pipeline uses no
   daily records. The *live twin* (`moodle/twin.py`) does use one: weekly study
   minutes from check-ins, as a count channel with an ASSUMED loading (copied
   from `content_view`), flagged `assumed_loading` and explained in the UI.
   Focus, stress, notes and ticks feed nothing. `model_input: false` on daily
   payloads refers to the research pipeline.
8. **Never show a value a student did not enter.** A metric with no row is
   absent, not zero. A sum over activities that lack durations travels with
   `activities_without_duration` so it cannot read as a total.

## Constraints that are enforced in code, not just documented

- Latent state is 2 dims by default, 3 maximum — `StateConfig` raises otherwise.
- Every canonical type must be declared available or unavailable by every adapter
  — `CoverageManifest` raises otherwise.
- `EventTable` rejects extra columns, so dataset-specific fields cannot leak
  through the schema.
- There is no tier-3 feature builder. The absence is the enforcement.
- `state/`, `models/`, `simulation/`, `evaluation/` must not import an adapter.
- `moodle/` may import `state/` and `simulation/` (the live twin runs the
  filter); nothing in `state/`, `models/`, `simulation/`, `evaluation/` may
  import `moodle/`.
- `daily/` must not import an adapter, the store, or anything under `state/`,
  `models/`, `simulation/`, `evaluation/`. It is the raw-input layer and the seam
  a future adapter would attach to; a dependency in either direction collapses it.
- No `day_*` table carries `run_id`, and none has a foreign key to a model table
  — `test_daily_records_do_not_hang_off_a_model_run` asserts it.
- Week numbering exists once, in `daily/calendar.py`. `week_index` is a cached
  derivation of `date` and is re-derived whenever the anchor moves.
- `planner/` has the same boundary as `daily/` (may import `daily`, nothing else
  in the package) — `test_the_planner_package_does_not_import_the_model_or_the_store`.
- A task's `done_on` is stamped by the server when it is ticked, never accepted
  from a client: the on-time rate is the signal the planner exists to collect.

## The live twin (Moodle) - the real-world side

The project changed owner on 2026-12-03 and was pivoted from a research
prototype to something students use. The new owner relaxed the scope rules
(not the integrity ones: rules 1, 2, 5 and 6 still stand).

- Migration `005`, `src/student_twin/moodle/` (client, fetch, ics, sample, twin),
  `api/routes_moodle.py`, `web/moodle.js`. Tests: `tests/test_moodle.py`.
- A student connects Moodle (password -> mobile-service token, pasted token,
  calendar .ics link, or labelled sample data). Fetch is per-step tolerant;
  what failed goes in `notes` and the matching channel is declared unavailable.
- `run_live_twin` runs the stored OULAD run's alpha/Q/loadings on the student's
  own complete weeks, with every intercept RE-ANCHORED to the student's own
  average (platform scales differ). This is an assumption, listed in the
  payload's `assumptions`. The current, incomplete week is never modelled.
- Moodle deadlines are imported into the planner once (`moodle_goal_links`);
  deleted goals stay deleted; submitted ones are closed.
- Mentor view (`#/mentor`, `GET /api/mentor/overview`) lists only profiles
  with `share_with_mentor = 1`; an access code gates it (default
  `mentor1234`, override with `STUDYTWIN_MENTOR_CODE`).
- Tokens are stored in plain text in SQLite. Fine locally; encrypt before any
  public deployment.

## Conventions

- Use the project venv: `.venv/Scripts/python.exe` (Python 3.11, has every
  dependency). `py -3.13` is not installed on this machine.
- Config is TOML through stdlib `tomllib`. No PyYAML.
- Source files are ASCII. A cleanup pass replaced em dashes because the Windows
  console renders them as mojibake in script output.
- Library functions must not be named `test_*` — pytest collects them. The Gate 1
  capability checks are `check_T1_sufficiency` etc. for this reason.
- Seeds derive from one master seed via `rng_for(config, purpose)`.

## Before adding a dependency

Check `docs/architecture.md` — several obvious ones were considered and rejected
with reasons (pydantic, PyYAML, lightgbm, Airflow, FastAPI). Adding pymc/numpyro
is expected when the MCMC reference track is built, and not before.

## Current state

Prototype 1 plus the live twin. **258 tests pass.** Runs end to end on full OULAD (run
`f48bd969`, the app's latest run): twin AUC 0.736 vs best baseline 0.676, T1 and
T2 pass. On the synthetic fixture T1 passes and **T2 fails** (2.29): `alpha` is
still biased high by the proxy panel (A-19). T3/T4 not implemented. The twin is
level-driven rather than trajectory-driven on both — Gate 1 weakness 1, and it
is the most important open question for Phase 1. Results: report §7.5.

A failed T2 does not withdraw the scenario screens (project decision,
2026-10-27); they show the stored T2 result beside every forecast instead. The
threshold itself is unchanged and must stay that way.

The daily-record layer (migration `003`, `src/student_twin/daily/`,
`api/routes_daily.py`, `web/journal.js`) is the second thing in the database
after model output, and the first a person can write to. It is raw input,
aggregated on read, and consumed by no model. `docs/DAILY_RECORDS.md` is the
reference; read §5 of it before saying anything about what the model uses.

The planner (migration `004`, `src/student_twin/planner/`, `api/routes_goals.py`,
`web/planner.js`) is the personal side's main screen: goals with rule-based
suggested plans, tasks ticked on a Today screen, and an optional check-in that
writes focus, stress, study minutes and a note into the day's daily record. The
journal page is off the menu (still at `#/twin/journal`). Ticks and check-ins
are stored identically for every student because they are the channels a pilot
cohort refit would use (A-07); like daily records, they are **not model input**
and rule 7 applies to them unchanged.
