# Assumptions

Every assumption behind the twin, and especially behind simulation and
intervention. This file is normative: if the code and this document disagree, one
of them is a bug.

Each entry states what we assume, why, what breaks if it is wrong, and how we
would find out.

---

## A-01 — A week is the right time unit

**Assume.** Student state evolves slowly enough that weekly aggregation loses
nothing decision-relevant.

**Why.** OULAD's clickstream is daily-aggregated per activity type. Sub-daily
behaviour is not recoverable, and daily modelling would give a very sparse,
zero-inflated series for most students.

**If wrong.** Fast disengagement (a student who stops mid-week) is detected up to
a week late, which matters for an early-warning system.

**How we would find out.** Refit at a daily resolution on a subsample and compare
detection lead times.

---

## A-02 — Non-submission is an observation, not missing data

**Assume.** A student not submitting in an assessment week is informative
evidence about their state, not a gap to be imputed.

**Why.** It is the single strongest early signal of disengagement. Imputing it
away destroys exactly what the system exists to detect.

**Implementation.** `submission` is its own Bernoulli channel (`emissions.bernoulli`);
`score` is conditioned on it and is skipped when absent rather than zero-filled.
Enforced by `test_missing_score_is_not_treated_as_zero`.

**If wrong.** If non-submission were genuinely at random (an administrative
glitch, say), we would be reading noise as signal.

---

## A-03 — Two-stage parameter estimation is adequate for a prototype

**PROTOTYPE SIMPLIFICATION.** Gate 1 specifies joint estimation of states and
parameters. `state/fit.py` instead fits emissions against observable *proxies*,
then runs the filter.

**Consequence, specifically.** Emission loadings are regressed on a noisy proxy
rather than the posterior state, so they are attenuated toward zero (classical
errors-in-variables). The twin is therefore **conservative**: real loadings are
probably larger than the fitted ones.

**Fix.** EM: iterate fit → filter → refit to convergence. The interface already
accepts `fit_twin(..., n_em_iters=k)` and raises `NotImplementedError` for
non-zero `k` rather than silently ignoring it.

---

## A-04 — Score is modelled Gaussian on the logit scale, not Beta

**PROTOTYPE SIMPLIFICATION.** Gate 1 equation 3 specifies a Beta likelihood.
`emissions.gaussian_logit` uses a Gaussian on `logit(score)`.

**Consequence.** Constant rather than mean-dependent variance, so scores
concentrated near 0 or 1 are modelled with too much confidence.

**Fix.** Replace one function. No other module changes.

---

## A-05 — Only two of four uncertainty sources are estimated

| Source | Status |
|---|---|
| Filtering / state | **Estimated** — posterior covariance from the Laplace update |
| Observation / model | **Estimated** — dispersion and noise parameters per channel |
| Parameter | **Hook only** — point estimates are treated as known |
| Transfer | **Hook only** — requires the cross-context experiments |

**Consequence, now measured.** Nominal 95% state intervals cover only **~82%** of
true latent states on the synthetic fixture
(`tests/test_recovery.py::test_state_intervals_are_overconfident`). The twin is
over-confident about where a student is. Reported uncertainty is an under-estimate
exactly as predicted — and the size of the gap is now a pinned number rather than
a caveat. Closing it requires the parameter-uncertainty track.

---

## A-06 — The latent dimensions are labels of convenience

**Assume nothing.** We call them `engagement` and `capability` because behaviour
loads on the first and score on the second *by construction*, not because we have
shown they measure those constructs.

**Status.** Gate 1 test T4 (identifiability across refits) is **not implemented**.
Until it runs and passes, the report must not claim the dimensions measure
engagement or knowledge. `check_T4_identifiability` raises `NotImplementedError`
rather than returning a pass.

---

## A-07 — Lifestyle and self-report channels do not exist in any current dataset

The capstone proposal requires lifestyle data (sleep, exercise, hobbies) and
self-reported cognitive/affective state (stress, motivation, perceived load).
**OULAD contains neither.**

**What we did.** `Channel.LIFESTYLE` and `Channel.SELF_REPORT`, with
`ACTIVITY_LOG` and `PERCEIVED_LOAD` types, exist in the canonical schema. Every
adapter must declare them explicitly unavailable — enforced by
`CoverageManifest.__post_init__`, which rejects a manifest that fails to account
for any canonical type.

**Consequence.** Adding a survey instrument later is a new adapter, not a schema
migration. Until then, the report must not describe the system as modelling
cognitive load, stress, or lifestyle.

**Note.** This is *self-report*, which is feasible. It is not physiological
sensing, which is out of scope permanently (Gate 1 §04).

---

## A-08 — Intervention effects are ASSUMED, never estimated

**This is the most important entry in this file.**

**Assume.** The matrix `C` maps intervention intensity to a shift in state.
Default values are in `simulation/intervention.py::DEFAULT_SENSITIVITY`.

**These numbers are declared, not fitted.** OULAD records no interventions. There
is nothing in the data from which `C` could be estimated, and no amount of
modelling changes that.

**What a scenario output means.**

> Under the model's assumed transition dynamics, if engagement were shifted by
> +1 state unit from week *t*, the simulated trajectory would be as shown.

**What it does NOT mean.**

> Providing engagement support will reduce this student's risk from 34% to 10%.

The first is a conditional statement about a model. The second is a causal claim
about a person, and nothing in this project supports it.

**Enforcement.** Interventions enter only through `d_t`, a channel no observation
can write to. `SimulationResult.provenance()` returns a string that must be shown
alongside any scenario output; the dashboard renders it beside the chart.

**How we would find out.** We would not, from OULAD. Validating `C` needs a
randomised trial or a credible natural experiment. Gate 1 E6 checks only that the
*machinery* recovers known effects on synthetic data where ground truth exists —
which tests our estimator, not the world.

---

## A-09 — Interventions are additive, immediate, and constant

Beyond A-08: the functional form assumes an intervention shifts the state by a
fixed amount per week while active, with no onset delay, no decay, no saturation,
and no interaction between simultaneous interventions.

All four are near-certainly wrong about real support programmes. They are the
simplest defensible starting point, and each is a one-line change to the
transition once there is data to justify something better.

---

## A-10 — Context covariates condition; they never identify

Tier-2 covariates enter the transition and the readout. `context_id` itself is
never a model input, and tier-3 institution-specific fields (`imd_band`,
`region`, `code_module`, raw `id_site`) are excluded from the twin entirely.

**Why.** Hypothesis H3: institution-specific features improve in-domain fit and
hurt transfer. Keeping them out by construction means the transfer result is not
contaminated by them; `OULADAdapter.tier3_frame()` retains them separately so
their cost can be *measured* later.

**Enforced by.** `test_no_institution_specific_features_exist` — the tier-3
feature builder does not exist, and the absence is the enforcement.

---

## A-11 — The synthetic fixture is not evidence

Data from `SyntheticAdapter` is generated from a known process. It exists for
pipeline tests and for ground-truth recovery checks (E6).

**No number derived from it is a finding about students.** `TwinParameters.synthetic`
propagates to `SimulationResult.synthetic_source` and into every provenance
string; the pipeline banner and the dashboard both refuse to hide it.

---

## A-12 — Historical replay is not real-time

The system processes weeks in order from a fixed historical dataset. Nothing is
live. Describing this as "real-time monitoring" would be false, and the proposal's
use of that phrase needs correcting before submission.

---

## A-13 — Observation rows stop at withdrawal

**Assume.** A student's weekly grid runs from week 0 to the week they withdrew, or
to course end if they did not.

**Why this is an entry rather than an obvious detail.** Prototype 1 extended the
dense grid to the full horizon for everyone. Because withdrawal is common, **30.5%
of all observation rows were fabricated post-withdrawal weeks**, every one exactly
zero — against exactly **one** genuine zero-activity week among at-risk rows.

The estimator was therefore learning "zero activity means very low state" from
students who had already left, not from students disengaging. Measured effects of
the bug:

| Symptom | With bug | Fixed |
|---|---|---|
| Emission loading inflation vs truth | 2.16–2.41x | 1.03–1.13x |
| T2 dispersion ratio (acceptable 0.5–2.0) | 3.90 **FAIL** | 1.62 **PASS** |

**Implementation.** `features/tier1.py::student_horizons` derives the boundary from
the WITHDRAW canonical event, so the feature layer needs no outcome data.
Guarded by `test_grid_stops_at_withdrawal` and
`test_no_all_zero_weeks_after_withdrawal`.

**If wrong.** If a dataset records withdrawal late or not at all, the boundary is
too generous and the artifact partially returns. Any new adapter must emit WITHDRAW
events at the right week.

---

## A-14 — EM is implemented but OFF by default

`fit_twin(..., n_em_iters=k)` now runs real EM: RTS smoothing over the filter's
Gaussian approximations, then refitting emissions, set points, `alpha` and `Q`
against smoothed states, with negative-binomial dispersion by maximum likelihood.

**It is not enabled**, because on the synthetic fixture it does not earn its place:

| | two-stage | EM x3 |
|---|---|---|
| `alpha` ratio vs truth | 2.21, 1.55 | 1.88, **0.57** |
| `diag(Q)` ratio vs truth | 1.64, 1.52 | 0.79, **0.25** |
| twin AUC | 0.705 | 0.709 |
| **T2** | **PASS** (cov 0.909) | **FAIL** (cov 0.813) |

EM improves the engagement dimension and **collapses the capability dimension** —
`Q` falls to a quarter of truth and `phi` pins to its ceiling. The mechanism is
sparse observation: scores arrive every 3–4 weeks, so the smoother has little
information on capability, shrinks it, and the M-step then attributes even less
variance to process noise, which shrinks it further.

**Consequence.** The transition parameters remain biased under the default fit
(`alpha` ~1.5–2.2x, `Q` ~1.5x). That is a documented deficiency, not a solved
problem. Fixing it needs a constrained or partially-pooled M-step that cannot drive
a dimension's variance to zero.

---

## A-15 — The readout sees deviation from a student's own running baseline

The hazard readout consumes `z` **and** `dev = z - expanding_mean(z_{<=t})`.

**Why.** The readout is linear in its inputs. With `z` alone it cannot represent a
hazard that depends on departure from a personal norm — which is the case early
warning usually cares about. Measured on a fixture where risk depends on deviation,
the full model scored **below** a deviation-only model (0.520 vs 0.564): the
information was present but inexpressible.

**The baseline is an expanding mean, not the fitted set point.** The set point is
estimated from a student's entire history and would leak the future into a
forward-chained split.

**Honest outcome.** This helped the level-dominant regime slightly (0.697 -> 0.705)
and **did not rescue** the trajectory-dominant regime (0.520 -> 0.515). It is kept
because it is structurally correct, not because it delivered.

---

## A-16 — The personal set point uses an ESTIMATED shrinkage, not a constant

**Assume.** `theta_i = (n*ybar_i + k*mu_c)/(n + k)` with `k = sigma_within^2 /
tau_between^2` estimated per dimension from a one-way random-effects
decomposition of the proxy.

**Why this replaced a constant.** With `k` fixed at 4.0 the estimator could not
distinguish a cohort whose students genuinely differ from one whose students are
alike. On a fixture with true set-point SD 0.242 it produced estimates with SD
0.543 — over twice the real between-student variation, almost all noise. The
filter then reverted `z` toward a noisy target and state recovery fell from
r = 0.927 to 0.800; anything subtracting the set point subtracted that noise.

**Measured effect of estimating it:**

| | level-dominant | trajectory-dominant |
|---|---|---|
| estimated `k` (was 4.0) | **0.46** | **2.83** |
| twin AUC | 0.705 -> **0.726** | 0.480 |
| twin ECE | 0.0185 -> **0.0036** | 0.0109 |

Students who genuinely differ are shrunk less; students who do not are shrunk
more. The calibration gain in the level regime is a 5x improvement.

**Limit.** It did not rescue the trajectory-dominant regime — see A-17.

---

## A-17 — The latent state cannot track fast within-student change

**The limitation, stated plainly.** When risk depends on rapid deviation from a
student's own baseline, the 2-D twin **loses to plain tier-1 features**:
AUC 0.480 against 0.593 for `rolling_features` and 0.596 for prior-assessment.

**Root cause — an information limit, not a readout flaw.** Week-to-week
trajectory recovery is r ~ **0.57 in both regimes**, while level recovery is
0.93 (level-dominant) and 0.80 (trajectory-dominant). One week of counts, with
negative-binomial dispersion around 2–4 on 20–40 clicks, simply does not identify
a half-SD change in latent state. A 2-D representation fitted to reconstruct
observations cannot retain fluctuation the observations do not pin down. Eight
windowed statistics over raw counts retain more of it than two latent dimensions.

**Four candidate fixes were implemented and measured. Three were rejected:**

| Candidate | level-dominant | trajectory-dominant | Verdict |
|---|---|---|---|
| Deviation from expanding mean | 0.704 -> 0.728 | 0.503 -> 0.482 | Kept (helps level; see below) |
| Filter innovation (`posterior - prior`) | 0.704 -> 0.718 | 0.501 -> 0.483 | **Rejected** — no gain either regime |
| Causal EB set-point deviation | 0.728 | 0.484 | **Rejected** — identical to the simple form, complexity for nothing |
| Estimated shrinkage (A-16) | **0.726** | 0.480 | **Kept** — large gain where the twin works |

The deviation feature is kept because it adds +0.024 AUC in the level regime and
improves calibration; it costs ~0.02 in the trajectory regime, where the twin is
near chance regardless. That trade is recorded rather than hidden.

**What was NOT done, deliberately.** Feeding tier-1 features into the readout
would raise trajectory-regime AUC immediately, and would destroy the property
that prediction is a readout from the twin state. Adding latent dimensions was
also rejected: the constraint is observation noise, not representational capacity,
so a third dimension would add unidentifiability without adding information.

**Consequence for the project's claims.** The twin's case rests on calibration,
personalisation, generative simulation and explanation — not on discrimination.
In environments where risk is driven by fast within-student change, a simple
feature-based model is the better predictor and the report must say so.

Pinned by `tests/test_readout_regimes.py::test_known_limitation_twin_underperforms
_features_when_trajectory_dominates`, which fails if the limitation is ever
genuinely fixed, forcing the documentation to be updated rather than drift.

---

## A-18 — An OULAD trajectory is an enrolment, and pre-start withdrawals are not at risk

**Assume.** The canonical `student_id` for OULAD is `<id_student>_<context_id>`:
one person enrolled in two presentations is two trajectories. Enrolments with a
negative `date_unregistration` (withdrew before the module started), a `Withdrawn`
result with no unregistration date, or a dated unregistration on a result that
is not `Withdrawn`, or a withdrawal dated after the module ended, are excluded
from the cohort. On the real CSVs that is 2,678, 93, 7 and 1 enrolments.

**Why.** 3,538 people appear in more than one presentation. The fit, the
negative controls and the store all key a trajectory on `student_id` alone, so a
person-level id would have merged two courses' clickstreams into one series and
let one enrolment's set point overwrite the other's. A pre-start withdrawal has
a negative event week: the student was never on the weekly grid, so there is no
week at which the twin could have seen them at risk. A withdrawal with no date
cannot be placed at all, and imputing a week would be fabrication. The third
case was found only by inspecting the real files: nine `Fail` enrolments carry
an unregistration date, mostly day 0 (two are also pre-start). Kept, they would
emit a WITHDRAW event that ends the weekly grid (A-13) while the outcome table
calls them censored. Which half of the record is right cannot be known. The
fourth is one withdrawal on day 444 of a 268-day module: kept, it would extend
the grid 24 weeks past course end, which is the fabricated-zeros failure A-13
exists to prevent.

**Implementation.** `adapters/oulad.py::_with_ids` and
`_drop_unplaceable_withdrawals`. The counts are on `OULADAdapter.exclusions` and
are added to the run's warnings. `tier3_frame()` keeps `id_student`, so the
person link survives for analysis. Pinned by
`test_oulad_repeat_enrolments_are_separate_trajectories` and
`test_oulad_pre_start_withdrawal_is_excluded_and_counted`.

**If wrong.** A repeat enrolment is not independent of the first: the same
person in a training and a test presentation is a mild leak in any
cross-presentation evaluation. Excluding pre-start withdrawals lowers the
observed withdrawal rate below OULAD's published 31.2%, so the measured base
rate must be reported, never the published one.

**How we would find out.** Re-run evaluation with repeat enrolments dropped
entirely and compare. Any material change means the leak matters.

---

## A-19 — Transition and dispersion estimators correct for the proxy, partially

**Assume.** `alpha` and `Q` come from noisy-AR(1) moments of the engagement and
capability proxies, after removing each context-week's cohort mean. Count
dispersion `phi` uses the correct negative-binomial moment, measured against a
leave-one-out proxy for any channel that is more than half of total activity.

**Why.** T2 failed on OULAD with simulated futures 5.5x too wide. Removing each
noise source in turn on a 3,000-student sample showed both `Q` and `phi` were
inflated, and both traced to the two-stage proxy fit (A-03):

| Source | Defect | Fix |
|---|---|---|
| `Q`, `alpha` | regressing the proxy's change on its gap counts proxy measurement noise twice in `Q` and on both sides of `alpha` | lag-0/1/2 autocovariances separate the two |
| `Q` | cohort-wide week effects (assessment weeks) counted as individual noise | context-week mean removed first |
| `phi` | moment estimator used `mean(mu)^2`, not `sum(mu^2)` | corrected |
| `phi` | content views are 54% of OULAD activity and the proxy is log total activity, so the channel is regressed on itself | leave-one-out proxy for a channel above half the total |

Result on OULAD (full cohort: see report §7.5): T2 passes with the threshold
unchanged.

**What is still wrong, measured on synthetic data where the truth is known.**

- `alpha` is still biased high: 0.77 against a true 0.35. Even the TRUE
  synthetic states give autocorrelation 0.34 by this moment method, against
  0.65 implied: deviations from a short series' own mean bias it down (the
  Nickell bias). A bias-corrected panel estimator is the fix and is not done.
- `phi` for the dominant channel is biased low (1.8 against 4); the others are
  close (3.5-4.2). Low is the conservative side: the filter under-trusts counts.
- **Synthetic T2 now FAILS** (dispersion 2.29, coverage 96%). It passed before
  only because two errors offset: an over-trusted content_view (phi 22) made
  observation noise too small. That failure is reported, not tuned away.

**How we would find out.** Fit `phi` and `Q` against smoothed states rather than
proxies (the EM route, A-14) and compare on synthetic truth.

---

## Claims this project must not make

Reproduced from the Gate 1 specification, kept here because this file lives with
the code:

1. No causal claims about interventions (see A-08).
2. Not "generalises to universities" — at most to tested contexts.
3. Not "students" unqualified — adult, part-time, open-entry, UK distance
   learners, 2013–2014.
4. We do not measure motivation, engagement, or self-regulation (A-06).
5. Not "prevents dropout" — we predict; we do not prevent.
6. Not "real-time" (A-12).
7. Not multi-modal in the sensing sense — heterogeneous digital traces (A-07).
8. No novelty claim until the literature sweep completes.
9. Not "fair" or "equitable" — we measure disparities on recorded attributes.
10. Not "the student's actual knowledge state" (A-06).
