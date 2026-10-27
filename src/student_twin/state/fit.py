"""Parameter estimation.

PROTOTYPE SIMPLIFICATION (docs/assumptions.md A-03). Gate 1 specifies joint
estimation of states and parameters. This module fits them in two stages instead:

  Stage 1  build observable proxies for each latent dimension
  Stage 2  fit emission parameters by GLM against those proxies
  Stage 3  fit transition parameters (alpha, Q, B) and per-student set points
  Stage 4  hand off to the filter, which re-estimates the states properly

The consequence is honest and specific: emission loadings are conditioned on a
noisy proxy rather than on the posterior state, so they are attenuated toward
zero (classical errors-in-variables). Full EM  -  iterate stages 2-4 to convergence
 -  is Phase 1 work and needs no interface change; `fit_twin(n_em_iters=...)`
already threads it, with 0 meaning two-stage only.

Identifiability is imposed by structure, not by regularisation:
    behaviour counts load on engagement only
    score loads on capability only
    submission loads on both
Without that, the two dimensions are exchangeable and test T4 cannot pass.
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression, LogisticRegression, PoissonRegressor

from ..config import Config, StateConfig
from ..schema import BEHAVIOR_TYPES, AdapterOutput, CanonicalType
from ..features.context import TRANSITION_COVARIATES
from .model import TwinParameters

BEHAVIOR_COLS = [t.value for t in BEHAVIOR_TYPES]
_EPS = 1e-9


def _zscore_within(df: pd.DataFrame, col: str, by: str) -> pd.Series:
    g = df.groupby(by, observed=True)[col]
    mu, sd = g.transform("mean"), g.transform("std")
    return (df[col] - mu) / sd.replace(0.0, np.nan).fillna(1.0)


def build_proxies(obs: pd.DataFrame) -> pd.DataFrame:
    """Stage 1  -  observable stand-ins for the latent dimensions.

    These are NOT the latent state. They initialise the fit and are discarded
    afterwards; the filter produces the actual state estimates.
    """
    df = obs.copy()
    present = [c for c in BEHAVIOR_COLS if c in df.columns]
    df["_activity"] = df[present].sum(axis=1) if present else 0.0
    df["_log_activity"] = np.log1p(df["_activity"])
    df["proxy_engagement"] = _zscore_within(df, "_log_activity", "context_id").fillna(0.0)

    if CanonicalType.SCORE.value in df.columns:
        s = df[CanonicalType.SCORE.value].clip(1e-4, 1 - 1e-4)
        df["_logit_score"] = np.log(s / (1 - s))
        df["_logit_score"] = (
            df.sort_values(["student_id", "t"])
            .groupby(["student_id", "context_id"], observed=True)["_logit_score"]
            .ffill()
            .reindex(df.index)
        )
        df["proxy_capability"] = _zscore_within(df, "_logit_score", "context_id").fillna(0.0)
    else:
        df["proxy_capability"] = 0.0
    return df


def _fit_count_channel(
    y: np.ndarray, x: np.ndarray, d: int, x_disp: np.ndarray | None = None
) -> tuple[float, np.ndarray, float]:
    """Poisson GLM for the mean, method-of-moments for the dispersion.

    `x_disp` is the proxy the dispersion is measured against. The engagement
    proxy is log total activity, so a channel that dominates the total is
    regressed on a proxy that contains it: its residuals are too small and phi
    comes out far too high (synthetic content_view: 22 against a true 4), which
    makes the filter over-trust that channel. Measuring dispersion against a
    proxy built from the OTHER channels removes the self-inclusion, but that
    proxy is noisier and biases phi low (forum/quiz/resource: 2.6-3.1 against
    4, where the full proxy gives 3.5-4.2). The caller therefore uses the
    leave-one-out proxy only for a channel that is most of the total.
    """
    loading = np.zeros(d)
    if len(y) < 10 or np.all(y == y[0]):
        return float(np.log(max(y.mean(), 0.1))), loading, 4.0
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        glm = PoissonRegressor(alpha=1e-6, max_iter=500).fit(x.reshape(-1, 1), y)
    loading[0] = float(glm.coef_[0])
    intercept = float(glm.intercept_)
    mu = np.exp(np.clip(intercept + loading[0] * x, -12, 12))
    if x_disp is not None and np.std(x_disp) > _EPS:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            g2 = PoissonRegressor(alpha=1e-6, max_iter=500).fit(x_disp.reshape(-1, 1), y)
        mu = np.exp(np.clip(g2.intercept_ + g2.coef_[0] * x_disp, -12, 12))
    # NegBin: E[(y - mu)^2 - mu] = mu^2 / phi, row by row. Summing both sides
    # gives phi = sum(mu^2) / sum((y - mu)^2 - mu). An earlier version used
    # mean(mu)^2 in the numerator, which is only right when mu is constant; with
    # heterogeneous means it understates phi and inflates simulated count noise.
    excess = float(np.sum((y - mu) ** 2 - mu))
    phi = float(np.sum(mu**2)) / excess if excess > 0.05 * float(np.sum(mu)) else 50.0
    return intercept, loading, float(np.clip(phi, 0.25, 200.0))


def _ar1_with_noise(dev: np.ndarray, sid: np.ndarray) -> tuple[float, float, float] | None:
    """Moment estimates (alpha, Q, measurement variance) for a noisy AR(1).

    The proxy is z_t = x_t + e_t, where x_t - theta follows AR(1) with
    coefficient rho = 1 - alpha and innovation variance Q, and e_t is proxy
    measurement noise. Regressing dz on (theta - z) - the earlier estimator -
    puts e_{t+1} - e_t into the residual, so Q absorbs twice the measurement
    variance, and e_t sits on both sides, which inflates alpha (A-03, A-14).

    Pooled within-student autocovariances separate the two:
        g0 = Vx + s2,  g1 = rho Vx,  g2 = rho^2 Vx
    so rho = g2 / g1, Vx = g1 / rho, s2 = g0 - Vx, Q = Vx (1 - rho^2).
    Returns None when the moments are not consistent with that model.
    """
    same1 = sid[1:] == sid[:-1]
    same2 = sid[2:] == sid[:-2]
    if same2.sum() < 50:
        return None
    g0 = float(np.mean(dev * dev))
    g1 = float(np.mean((dev[1:] * dev[:-1])[same1]))
    g2 = float(np.mean((dev[2:] * dev[:-2])[same2]))
    if g1 <= _EPS or g2 <= _EPS:
        return None
    rho = g2 / g1
    if not 0.05 <= rho <= 0.99:
        return None
    vx = g1 / rho
    s2 = g0 - vx
    if s2 < 0 or vx <= _EPS:
        return None
    return 1.0 - rho, vx * (1.0 - rho * rho), s2


def fit_twin(
    data: AdapterOutput,
    obs: pd.DataFrame,
    context_frame: pd.DataFrame | None = None,
    config: Config | None = None,
    *,
    n_em_iters: int = 0,
) -> TwinParameters:
    """Fit the state-space model. Returns parameters; states come from the filter."""
    cfg = config or Config()
    scfg: StateConfig = cfg.state
    d = scfg.n_dims

    df = build_proxies(obs)
    pe = df["proxy_engagement"].to_numpy(dtype=float)
    pm = df["proxy_capability"].to_numpy(dtype=float)

    # --- Stage 2: emissions ---------------------------------------------
    count_params: dict[str, tuple[float, np.ndarray, float]] = {}
    for col in BEHAVIOR_COLS:
        # A channel the dataset declares unavailable is a column of filled
        # zeros. Fitting an emission to it would let the filter "observe" a
        # channel that was never measured.
        if col not in df.columns or col not in data.coverage.available:
            continue
        y = df[col].fillna(0.0).to_numpy(dtype=float)
        others = [c for c in BEHAVIOR_COLS
                  if c != col and c in df.columns and c in data.coverage.available]
        # Self-inclusion only biases a channel that makes up most of the
        # proxy; for the rest the full proxy is the less noisy reference.
        total = df[[col, *others]].fillna(0.0).to_numpy(dtype=float).sum()
        share = float(y.sum() / total) if total > 0 else 0.0
        x_disp = None
        if others and share > 0.5:
            loo = df[["context_id"]].copy()
            loo["_lo"] = np.log1p(df[others].fillna(0.0).sum(axis=1))
            x_disp = _zscore_within(loo, "_lo", "context_id").fillna(0.0).to_numpy(dtype=float)
        count_params[col] = _fit_count_channel(y, pe, d, x_disp)

    submit_params = None
    sub_col = CanonicalType.SUBMISSION.value
    if sub_col in df.columns:
        ysub = (df[sub_col].fillna(0.0).to_numpy(dtype=float) > 0).astype(int)
        if 0 < ysub.sum() < len(ysub):
            X = np.column_stack([pe, pm])[:, :d]
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                lr = LogisticRegression(max_iter=1000, C=1e3).fit(X, ysub)
            w = np.zeros(d)
            w[: X.shape[1]] = lr.coef_[0]
            submit_params = (float(lr.intercept_[0]), w)

    score_params = None
    sc_col = CanonicalType.SCORE.value
    if sc_col in df.columns and df[sc_col].notna().any():
        mask = df[sc_col].notna().to_numpy()
        s = df.loc[mask, sc_col].clip(1e-4, 1 - 1e-4).to_numpy(dtype=float)
        y_logit = np.log(s / (1 - s))
        if d >= 2 and mask.sum() >= 10:
            xm = pm[mask].reshape(-1, 1)
            reg = LinearRegression().fit(xm, y_logit)
            w = np.zeros(d)
            w[1] = float(reg.coef_[0])
            resid = y_logit - reg.predict(xm)
            score_params = (float(reg.intercept_), w, float(max(resid.std(), 0.1)))

    # --- Stage 3: set points, transition --------------------------------
    proxy_cols = ["proxy_engagement", "proxy_capability"][:d]
    per_student = (
        df.groupby(["student_id", "context_id"], observed=True)[proxy_cols].mean().reset_index()
    )
    context_means = {
        str(cid): grp[proxy_cols].mean().to_numpy(dtype=float)
        for cid, grp in per_student.groupby("context_id", observed=True)
    }
    mu0 = per_student[proxy_cols].mean().to_numpy(dtype=float)

    # --- variance components -> empirical-Bayes shrinkage --------------
    # A one-way random-effects decomposition of the proxy:
    #   sigma_w^2  average within-student variance
    #   tau^2      between-student variance of the student means, corrected for
    #              the sampling noise those means carry (Var(ybar) = tau^2 + sw^2/n)
    # The shrinkage constant is the ratio k = sigma_w^2 / tau^2. Estimating it is
    # the difference between a set point that tracks a student's real norm and one
    # that is mostly resampled noise; see TwinParameters.setpoint.
    grp = df.groupby(["student_id", "context_id"], observed=True)[proxy_cols]
    within = grp.var(ddof=1)
    sigma_w2 = within.mean().to_numpy(dtype=float)
    sigma_w2 = np.where(np.isfinite(sigma_w2) & (sigma_w2 > 0), sigma_w2, 1.0)
    n_bar = float(max(grp.size().mean(), 1.0))
    var_means = per_student[proxy_cols].var(ddof=1).to_numpy(dtype=float)
    tau2 = np.maximum(var_means - sigma_w2 / n_bar, 1e-3)
    shrink = np.clip(sigma_w2 / tau2, 0.05, 200.0)

    setpoints = {
        str(r["student_id"]): r[proxy_cols].to_numpy(dtype=float)
        for _, r in per_student.iterrows()
    }
    # Apply the shrinkage to the raw student means so the stored set points are
    # the empirical-Bayes estimates, not the unshrunk averages.
    ctx_of = per_student.set_index("student_id")["context_id"].to_dict()
    n_of = grp.size().reset_index().set_index(["student_id", "context_id"])[0].to_dict()
    for sid, ybar in list(setpoints.items()):
        cid = str(ctx_of.get(sid, ""))
        mu_c = np.asarray(context_means.get(cid, mu0), dtype=float)
        n_i = float(n_of.get((sid, cid), 1))
        setpoints[sid] = (n_i * ybar + shrink * mu_c) / (n_i + shrink)

    # alpha and Q from the proxy dynamics: regress (z_{t+1} - z_t) on (theta - z_t)
    ordered = df.sort_values(["student_id", "context_id", "t"])
    alpha = np.array(scfg.alpha_init[:d], dtype=float)
    Q = np.diag(np.array(scfg.process_noise_init[:d], dtype=float))
    for j, col in enumerate(proxy_cols):
        z = ordered[col].to_numpy(dtype=float)
        sid = ordered["student_id"].to_numpy()
        theta_vec = np.array([setpoints[str(s)][j] for s in sid])
        same = sid[:-1] == sid[1:]
        dz = (z[1:] - z[:-1])[same]
        gap = (theta_vec[:-1] - z[:-1])[same]
        dev = z - theta_vec
        # Remove the cohort-wide component of each context-week (an assessment
        # week moves everyone at once). That is calendar structure shared by
        # the cohort, not one student's process noise, and left in it inflates Q.
        cw = pd.Series(dev).groupby(
            [ordered["context_id"].to_numpy(), ordered["t"].to_numpy()]
        ).transform("mean").to_numpy()
        mom = _ar1_with_noise(dev - cw, sid)
        if mom is not None:
            a, q, _ = mom
            alpha[j] = float(np.clip(a, 0.01, 0.95))
            Q[j, j] = float(max(q, 1e-3))
        elif len(dz) > 20 and np.std(gap) > _EPS:
            # Fallback when the noisy-AR(1) moments are inconsistent: the naive
            # regression, which overstates both alpha and Q.
            a = float(np.clip(np.dot(gap, dz) / max(np.dot(gap, gap), _EPS), 0.01, 0.95))
            resid = dz - a * gap
            alpha[j] = a
            Q[j, j] = float(max(np.var(resid), 1e-3))

    ctx_names = tuple(c for c in TRANSITION_COVARIATES
                      if context_frame is not None and c in context_frame.columns)
    B = np.zeros((d, len(ctx_names)))
    if ctx_names:
        merged = ordered.merge(
            context_frame[["context_id", "t", *ctx_names]], on=["context_id", "t"], how="left"
        )
        U = merged[list(ctx_names)].fillna(0.0).to_numpy(dtype=float)
        sid = merged["student_id"].to_numpy()
        same = sid[:-1] == sid[1:]
        for j, col in enumerate(proxy_cols):
            z = merged[col].to_numpy(dtype=float)
            theta_vec = np.array([setpoints[str(s)][j] for s in sid])
            dz = (z[1:] - z[:-1])[same]
            gap = (theta_vec[:-1] - z[:-1])[same]
            resid = dz - alpha[j] * gap
            Uu = U[:-1][same]
            if len(resid) > 20 and np.linalg.matrix_rank(Uu) == Uu.shape[1]:
                B[j] = LinearRegression(fit_intercept=False).fit(Uu, resid).coef_

    # --- intervention matrix --------------------------------------------
    # C is NOT estimated. OULAD records no interventions, so there is nothing to
    # estimate it from. These are declared simulation sensitivities; see
    # simulation/intervention.py and docs/assumptions.md A-08.
    from ..simulation.intervention import INTERVENTION_NAMES, default_C

    C = default_C(d)

    params = TwinParameters(
        n_dims=d,
        dim_names=tuple(scfg.dim_names[:d]),
        alpha=alpha,
        Q=Q,
        B=B,
        C=C,
        context_covariates=ctx_names,
        intervention_names=INTERVENTION_NAMES,
        count_params=count_params,
        submit_params=submit_params,
        score_params=score_params,
        mu0=mu0,
        P0=np.eye(d) * scfg.initial_state_variance,
        setpoint_shrinkage=shrink,
        between_var=tau2,
        within_var=sigma_w2,
        context_means=context_means,
        fitted_on=data.coverage.dataset,
        synthetic=(data.coverage.dataset == "synthetic"),
    )
    params.student_setpoints = setpoints  # type: ignore[attr-defined]

    if n_em_iters:
        params = _em_refine(params, obs, context_frame, cfg, n_iters=n_em_iters)
    return params


# --------------------------------------------------------------------------
# EM refinement
# --------------------------------------------------------------------------

def _fit_phi_mle(y: np.ndarray, mu: np.ndarray) -> float:
    """Maximum-likelihood negative-binomial dispersion, given fitted means.

    Replaces the method-of-moments estimate, which is badly biased when the mean
    is itself estimated from a noisy proxy.
    """
    from scipy.optimize import minimize_scalar
    from scipy.special import gammaln

    y = np.asarray(y, dtype=float)
    mu = np.clip(np.asarray(mu, dtype=float), 1e-6, None)

    def nll(log_phi: float) -> float:
        phi = float(np.exp(log_phi))
        return -float(np.sum(
            gammaln(y + phi) - gammaln(phi) - gammaln(y + 1.0)
            + phi * (np.log(phi) - np.log(phi + mu))
            + y * (np.log(mu) - np.log(phi + mu))
        ))

    try:
        res = minimize_scalar(nll, bounds=(np.log(0.25), np.log(200.0)), method="bounded")
        return float(np.clip(np.exp(res.x), 0.25, 200.0))
    except Exception:
        return 4.0


def _em_refine(
    params: TwinParameters,
    obs: pd.DataFrame,
    context_frame: pd.DataFrame | None,
    cfg: Config,
    *,
    n_iters: int,
    tol: float = 1e-3,
) -> TwinParameters:
    """Iterate filter/smooth -> refit, starting from the two-stage estimate.

    The two-stage fit is a good initialiser and a poor final answer: it regresses
    against observable proxies, so proxy measurement noise is absorbed into the
    transition as if it were process noise. That inflates both alpha (apparent
    over-reversion) and Q. Refitting against SMOOTHED states removes that path.
    """
    from .filter import TwinFilter

    d = params.n_dims
    setpoints = dict(getattr(params, "student_setpoints", {}))

    for it in range(n_iters):
        prev_alpha = params.alpha.copy()

        # --- E step: filter then smooth every student ----------------------
        filt = TwinFilter(params, cfg.state)
        trajs = filt.filter_all(obs, context_frame, setpoints=setpoints)

        rows: list[pd.DataFrame] = []
        for sid, traj in trajs.items():
            if len(traj) < 2:
                continue
            m_s, _, _ = filt.smooth(traj)
            rec = pd.DataFrame(m_s, columns=[f"s_{n}" for n in params.dim_names])
            rec["student_id"] = sid
            rec["context_id"] = traj.context_id
            rec["t"] = [s.t for s in traj.states]
            rows.append(rec)
        if not rows:
            break
        smooth_df = pd.concat(rows, ignore_index=True)

        merged = obs.merge(smooth_df, on=["student_id", "context_id", "t"], how="inner")
        if merged.empty:
            break
        S = merged[[f"s_{n}" for n in params.dim_names]].to_numpy(dtype=float)

        # --- M step: emissions against smoothed states ---------------------
        new_counts: dict[str, tuple[float, np.ndarray, float]] = {}
        for col in BEHAVIOR_COLS:
            if col not in merged.columns:
                continue
            y = merged[col].fillna(0.0).to_numpy(dtype=float)
            if len(y) < 10 or np.all(y == y[0]):
                new_counts[col] = params.count_params.get(
                    col, (float(np.log(max(y.mean(), 0.1))), np.zeros(d), 4.0)
                )
                continue
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                glm = PoissonRegressor(alpha=1e-6, max_iter=500).fit(S[:, [0]], y)
            load = np.zeros(d)
            load[0] = float(glm.coef_[0])
            b0 = float(glm.intercept_)
            mu = np.exp(np.clip(b0 + S[:, 0] * load[0], -12, 12))
            new_counts[col] = (b0, load, _fit_phi_mle(y, mu))
        params.count_params = new_counts

        sub_col = CanonicalType.SUBMISSION.value
        if sub_col in merged.columns:
            ysub = (merged[sub_col].fillna(0.0).to_numpy(dtype=float) > 0).astype(int)
            if 0 < ysub.sum() < len(ysub):
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    lr = LogisticRegression(max_iter=1000, C=1e3).fit(S, ysub)
                params.submit_params = (float(lr.intercept_[0]), lr.coef_[0].copy())

        sc_col = CanonicalType.SCORE.value
        if sc_col in merged.columns and merged[sc_col].notna().any() and d >= 2:
            mask = merged[sc_col].notna().to_numpy()
            if mask.sum() >= 10:
                s = merged.loc[mask, sc_col].clip(1e-4, 1 - 1e-4).to_numpy(dtype=float)
                y_logit = np.log(s / (1 - s))
                reg = LinearRegression().fit(S[mask][:, [1]], y_logit)
                w = np.zeros(d)
                w[1] = float(reg.coef_[0])
                resid = y_logit - reg.predict(S[mask][:, [1]])
                params.score_params = (
                    float(reg.intercept_), w, float(max(resid.std(), 0.05))
                )

        # --- M step: set points and transition -----------------------------
        scols = [f"s_{n}" for n in params.dim_names]
        per_student = (
            smooth_df.groupby(["student_id", "context_id"], observed=True)[scols]
            .mean().reset_index()
        )
        setpoints = {
            str(r["student_id"]): r[scols].to_numpy(dtype=float)
            for _, r in per_student.iterrows()
        }
        params.context_means = {
            str(cid): grp[scols].mean().to_numpy(dtype=float)
            for cid, grp in per_student.groupby("context_id", observed=True)
        }

        ordered = smooth_df.sort_values(["student_id", "t"])
        sid_arr = ordered["student_id"].to_numpy()
        same = sid_arr[:-1] == sid_arr[1:]
        alpha = params.alpha.copy()
        Q = params.Q.copy()
        for j, col in enumerate(scols):
            z = ordered[col].to_numpy(dtype=float)
            th = np.array([setpoints[str(s)][j] for s in sid_arr])
            dz = (z[1:] - z[:-1])[same]
            gap = (th[:-1] - z[:-1])[same]
            if len(dz) > 20 and np.dot(gap, gap) > _EPS:
                a = float(np.clip(np.dot(gap, dz) / np.dot(gap, gap), 0.01, 0.95))
                alpha[j] = a
                Q[j, j] = float(max(np.var(dz - a * gap), 1e-4))
        params.alpha = alpha
        params.Q = Q

        if float(np.max(np.abs(alpha - prev_alpha))) < tol:
            break

    params.student_setpoints = setpoints  # type: ignore[attr-defined]
    params.em_iterations = it + 1  # type: ignore[attr-defined]
    return params
