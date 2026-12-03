"""The live twin: the fitted model, run on one real student's Moodle weeks.

What transfers from the OULAD fit and what does not
---------------------------------------------------
The OULAD run fitted two kinds of number:

* dynamics and sensitivities - how fast the state reverts (alpha), how
  much it wanders (Q), and how strongly each channel loads on each
  dimension (the loadings / weights). These describe how students change
  and are used here unchanged.
* intercepts - the activity level an average OU student shows at the
  average state. These are platform-specific: an OU module logs dozens of
  clicks a week, a college Moodle a handful of completions. Using OULAD's
  intercepts on Moodle counts would read every student as disengaged.

So each channel's intercept is RE-ANCHORED to this student's own average
over the weeks observed. The state therefore measures movement relative to
the student's own normal, which is what the product claims to show anyway.
This is an assumption, not a fit, and the payload lists it.

Channels
--------
    content_view   pages, books, lessons, H5P completed      (Moodle completion)
    resource       files, links, folders opened/completed    (Moodle completion)
    forum          forum / wiki / chat activity completed    (Moodle completion)
    quiz_attempt   finished quiz attempts                    (Moodle quizzes)
    submission     share of the week's deadlines met on time (Moodle assignments/quizzes)
    score          mean grade (fraction of max) that week    (Moodle grade report)
    study          minutes the student logged in check-ins   (this app; ASSUMED loading)

A channel with too little history is declared unavailable and skipped,
never filled with zeros.
"""

from __future__ import annotations

import copy
import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Iterable

import numpy as np

from ..simulation.forward import simulate_forward
from ..simulation.intervention import InterventionScenario
from ..state.filter import TwinFilter
from ..state.model import TwinParameters, TwinState

#: How many weeks back the twin reads, at most.
MAX_WEEKS = 26
FORECAST_WEEKS = 4
N_PARTICLES = 400
#: A deadline submitted within this many seconds after the due time counts as on time.
GRACE_SECONDS = 3600

MOD_CHANNEL = {
    "page": "content_view", "book": "content_view", "lesson": "content_view",
    "h5pactivity": "content_view", "hvp": "content_view", "scorm": "content_view",
    "imscp": "content_view", "label": "content_view", "subsection": "content_view",
    "workshop": "content_view",
    "resource": "resource", "url": "resource", "folder": "resource",
    "glossary": "resource", "data": "resource",
    "forum": "forum", "wiki": "forum", "chat": "forum", "bigbluebuttonbn": "forum",
    "choice": "quiz_attempt", "feedback": "quiz_attempt", "survey": "quiz_attempt",
    "quiz": "quiz_attempt",
}
COUNT_CHANNELS = ("content_view", "resource", "forum", "quiz_attempt")

LABEL = {
    "content_view": "pages and lessons completed",
    "resource": "files and links opened",
    "forum": "forum and discussion activity",
    "quiz_attempt": "quiz attempts",
    "submission": "deadlines met on time",
    "score": "grades",
    "study": "study time you logged",
}
SOURCE = {
    "content_view": "Moodle activity completion", "resource": "Moodle activity completion",
    "forum": "Moodle activity completion", "quiz_attempt": "Moodle quiz attempts",
    "submission": "Moodle assignments and quizzes", "score": "Moodle grade report",
    "study": "your Today check-ins",
}
#: Minimum evidence before a channel is used at all.
MIN_COUNT_TOTAL = 3
MIN_DEADLINES = 2
MIN_GRADES = 2
MIN_STUDY_WEEKS = 2
STUDY_UNIT_MIN = 15.0
#: A week counts toward a "below your usual" streak at this deviation (in
#: within-student SDs). Milder than the single-week 'below' label on purpose:
#: the streak is what makes a mild dip worth mentioning.
STREAK_LEVEL = -0.25

ASSUMPTIONS = [
    "Dynamics (how fast you drift back to your normal, how much weeks vary) and channel "
    "sensitivities come from the model fitted on the Open University dataset (OULAD) and "
    "are assumed to carry over to your college.",
    "Each channel's baseline level is re-anchored to your own average, so the twin shows "
    "movement relative to YOUR normal, not a comparison with other students.",
    "'Engagement' and 'capability' are the model's names for two hidden dimensions. They "
    "summarise your Moodle activity and grades; they are not a measure of intelligence "
    "or motivation.",
    "Forecasts show where the model's dynamics would take you if nothing changes. They "
    "are not a prediction of what you will choose to do.",
]


# ------------------------------------------------------------------ helpers

def _sigmoid(x: np.ndarray | float) -> np.ndarray | float:
    return 1.0 / (1.0 + np.exp(-np.asarray(x, dtype=float)))


def _logit(p: float) -> float:
    p = min(max(p, 1e-3), 1 - 1e-3)
    return math.log(p / (1 - p))


def _local_date(ts: int | float) -> date:
    return datetime.fromtimestamp(float(ts)).date()


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def params_from_json(pj: dict[str, Any]) -> TwinParameters:
    """Rebuild TwinParameters from a stored run's `params_json`.

    Context covariates and interventions are dropped: the live twin has no
    course-calendar covariates and applies no intervention.
    """
    d = int(pj["n_dims"])
    counts = {k: (float(v["intercept"]), np.asarray(v["loading"], dtype=float), float(v["phi"]))
              for k, v in (pj.get("count_params") or {}).items()}
    sp = pj.get("submit_params")
    sc = pj.get("score_params")
    p = TwinParameters(
        n_dims=d, dim_names=tuple(pj["dim_names"]),
        alpha=np.asarray(pj["alpha"], dtype=float),
        Q=np.diag(np.asarray(pj["Q_diag"], dtype=float)),
        B=np.zeros((d, 0)), C=np.zeros((d, 0)),
        context_covariates=(), intervention_names=(),
        count_params=counts,
        submit_params=(float(sp["intercept"]), np.asarray(sp["weights"], dtype=float)) if sp else None,
        score_params=(float(sc["intercept"]), np.asarray(sc["weights"], dtype=float),
                      float(sc["sigma"])) if sc else None,
        mu0=np.asarray(pj["mu0"], dtype=float),
        P0=np.diag(np.asarray(pj.get("P0_diag") or [1.0] * d, dtype=float)),
        setpoint_shrinkage=np.asarray(pj.get("setpoint_shrinkage") or [4.0] * d, dtype=float),
        within_var=np.asarray(pj["within_var"], dtype=float) if pj.get("within_var") else None,
        between_var=np.asarray(pj["between_var"], dtype=float) if pj.get("between_var") else None,
        fitted_on=str(pj.get("fitted_on") or "unknown"),
        synthetic=bool(pj.get("synthetic")),
    )
    return p


# ---------------------------------------------------------- observations

def _on_time(it: dict[str, Any]) -> bool:
    if not it.get("submitted"):
        return False
    sa, due = it.get("submitted_at"), it.get("due_at")
    return sa is None or due is None or int(sa) <= int(due) + GRACE_SECONDS


def weekly_observations(items: Iterable[dict[str, Any]], today: date,
                        study_by_week: dict[str, int] | None = None) -> dict[str, Any]:
    """Grid the items into complete weeks, oldest first.

    The current week is not included: it is not over, and a half-week of
    activity would read as a drop. The deadline radar covers it instead.
    """
    items = list(items)
    this_monday = _monday(today)
    earliest: date | None = None
    for it in items:
        for f in ("completed_at", "graded_at", "submitted_at"):
            if it.get(f):
                d = _local_date(it[f])
                earliest = d if earliest is None or d < earliest else earliest
        if it.get("due_at") and it["kind"] in ("assignment", "quiz") and \
                it.get("submitted") is not None:
            d = _local_date(it["due_at"])
            if d < today:
                earliest = d if earliest is None or d < earliest else earliest
    for wk in (study_by_week or {}):
        d = date.fromisoformat(wk)
        earliest = d if earliest is None or d < earliest else earliest
    if earliest is None:
        return {"weeks": [], "start": None}
    start = max(_monday(earliest), this_monday - timedelta(weeks=MAX_WEEKS))
    n = (this_monday - start).days // 7
    if n <= 0:
        return {"weeks": [], "start": start.isoformat()}

    def widx(d: date) -> int | None:
        i = (d - start).days // 7
        return i if 0 <= i < n else None

    counts = {c: [0] * n for c in COUNT_CHANNELS}
    due = [0] * n
    met = [0] * n
    deadlines: list[list[dict[str, Any]]] = [[] for _ in range(n)]
    grades: list[list[float]] = [[] for _ in range(n)]
    for it in items:
        if it["kind"] == "activity" and it.get("completed_at"):
            ch = MOD_CHANNEL.get(str(it.get("modname") or ""), "content_view")
            i = widx(_local_date(it["completed_at"]))
            if i is not None:
                counts[ch][i] += 1
        elif it["kind"] in ("assignment", "quiz") and it.get("due_at") and \
                it.get("submitted") is not None:
            i = widx(_local_date(it["due_at"]))
            if i is not None:
                due[i] += 1
                ok = _on_time(it)
                met[i] += int(ok)
                deadlines[i].append({"name": it.get("name"), "course": it.get("course"),
                                     "on_time": ok, "submitted": bool(it.get("submitted"))})
        elif it["kind"] == "grade" and it.get("grade") is not None and it.get("graded_at"):
            i = widx(_local_date(it["graded_at"]))
            if i is not None:
                grades[i].append(float(it["grade"]))

    study: list[int | None] = [None] * n
    for wk, mins in (study_by_week or {}).items():
        i = widx(date.fromisoformat(wk))
        if i is not None:
            study[i] = int(mins)

    weeks = []
    for i in range(n):
        weeks.append({
            "t": i,
            "start": (start + timedelta(weeks=i)).isoformat(),
            "counts": {c: counts[c][i] for c in COUNT_CHANNELS},
            "deadlines_due": due[i], "deadlines_met": met[i],
            "deadlines": deadlines[i],
            "grades": grades[i],
            "study_minutes": study[i],
        })
    return {"weeks": weeks, "start": start.isoformat()}


def _channel_plan(weeks: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Which channels have enough history, and each one's own average."""
    n = len(weeks)
    plan: dict[str, dict[str, Any]] = {}
    for c in COUNT_CHANNELS:
        tot = sum(w["counts"][c] for w in weeks)
        plan[c] = {"available": tot >= MIN_COUNT_TOTAL, "usual": tot / n if n else 0.0,
                   "evidence": f"{tot} in {n} weeks"}
    n_due = sum(w["deadlines_due"] for w in weeks)
    n_met = sum(w["deadlines_met"] for w in weeks)
    plan["submission"] = {"available": n_due >= MIN_DEADLINES,
                          "usual": (n_met + 1) / (n_due + 2) if n_due else None,
                          "evidence": f"{n_met} of {n_due} deadlines met on time"}
    g = [x for w in weeks for x in w["grades"]]
    plan["score"] = {"available": len(g) >= MIN_GRADES,
                     "usual": float(np.mean(g)) if g else None,
                     "evidence": f"{len(g)} grades"}
    sw = [w["study_minutes"] for w in weeks if w["study_minutes"] is not None]
    plan["study"] = {"available": len(sw) >= MIN_STUDY_WEEKS,
                     "usual": float(np.mean(sw)) if sw else None,
                     "evidence": f"{len(sw)} weeks with check-ins"}
    return plan


def _anchored_params(base: TwinParameters, weeks: list[dict[str, Any]],
                     plan: dict[str, dict[str, Any]]) -> TwinParameters:
    """Copy of the fitted parameters with intercepts re-anchored (see module doc)."""
    p = copy.deepcopy(base)
    mu0 = np.asarray(p.mu0, dtype=float)
    n = len(weeks)
    counts: dict[str, tuple[float, np.ndarray, float]] = {}
    for c in COUNT_CHANNELS:
        if not plan[c]["available"] or c not in base.count_params:
            continue
        _, load, phi = base.count_params[c]
        mean = (sum(w["counts"][c] for w in weeks) + 0.5) / n
        counts[c] = (math.log(mean) - float(load @ mu0), load, phi)
    if plan["study"]["available"] and "content_view" in base.count_params:
        _, load, phi = base.count_params["content_view"]
        sw = [w["study_minutes"] / STUDY_UNIT_MIN for w in weeks
              if w["study_minutes"] is not None]
        mean = float(np.mean(sw)) + 0.5 / len(sw)
        counts["study"] = (math.log(mean) - float(load @ mu0), load, phi)
    p.count_params = counts

    if plan["submission"]["available"] and base.submit_params is not None:
        _, w = base.submit_params
        p.submit_params = (_logit(plan["submission"]["usual"]) - float(w @ mu0), w)
    else:
        p.submit_params = None

    if plan["score"]["available"] and base.score_params is not None:
        _, w, sig = base.score_params
        g = [x for wk in weeks for x in wk["grades"]]
        mean_logit = float(np.mean([_logit(x) for x in g]))
        p.score_params = (mean_logit - float(w @ mu0), w, sig)
    else:
        p.score_params = None
    return p


def _obs_rows(weeks: list[dict[str, Any]], p: TwinParameters) -> list[dict[str, float]]:
    rows = []
    for w in weeks:
        r: dict[str, float] = {"t": w["t"]}
        for c in COUNT_CHANNELS:
            if c in p.count_params:
                r[c] = float(w["counts"][c])
        if "study" in p.count_params and w["study_minutes"] is not None:
            r["study"] = w["study_minutes"] / STUDY_UNIT_MIN
        if p.submit_params is not None and w["deadlines_due"]:
            r["submission"] = w["deadlines_met"] / w["deadlines_due"]
        if p.score_params is not None and w["grades"]:
            r["score"] = float(np.clip(np.mean(w["grades"]), 0.02, 0.98))
        rows.append(r)
    return rows


# ------------------------------------------------------------ narrative

def _status(dev_sd: float) -> str:
    if dev_sd <= -1.0:
        return "well below your usual"
    if dev_sd <= -0.4:
        return "below your usual"
    if dev_sd >= 1.0:
        return "well above your usual"
    if dev_sd >= 0.4:
        return "above your usual"
    return "around your usual"


NOUN = {
    "content_view": ("page or lesson completed", "pages or lessons completed"),
    "resource": ("file or link opened", "files or links opened"),
    "forum": ("forum or discussion activity", "forum or discussion activities"),
    "quiz_attempt": ("quiz attempt", "quiz attempts"),
}


def _observed_phrase(ch: str, w: dict[str, Any], plan: dict[str, dict[str, Any]]) -> str:
    if ch in COUNT_CHANNELS:
        n = w["counts"][ch]
        return f"{n} {NOUN[ch][0 if n == 1 else 1]} (usual {plan[ch]['usual']:.1f})"
    if ch == "submission":
        due, met = w["deadlines_due"], w["deadlines_met"]
        if met == due:
            return f"{'the' if due == 1 else 'all ' + str(due)} deadline{'s' if due > 1 else ''} met on time"
        return f"{due - met} of {due} deadline{'s' if due > 1 else ''} missed or late"
    if ch == "score":
        return (f"grades averaged {100 * float(np.mean(w['grades'])):.0f}% "
                f"(usual {100 * plan['score']['usual']:.0f}%)")
    if ch == "study":
        return (f"{w['study_minutes']} min of study logged "
                f"(usual {plan['study']['usual']:.0f})")
    return LABEL.get(ch, ch)


def _drivers(attr, w: dict[str, Any], plan: dict[str, dict[str, Any]],
             dims: tuple[str, ...]) -> list[dict[str, Any]]:
    out = []
    for ch, vec in attr.per_channel.items():
        eff = {dims[i]: float(vec[i]) for i in range(len(dims))}
        mag = max(abs(v) for v in eff.values())
        if mag < 0.03:
            continue
        out.append({"channel": ch, "label": LABEL.get(ch, ch), "effect": eff,
                    "direction": "up" if sum(eff.values()) > 0 else "down",
                    "observed": _observed_phrase(ch, w, plan), "magnitude": mag})
    out.sort(key=lambda d: d["magnitude"], reverse=True)
    return out[:4]


# ------------------------------------------------------------------ main

def run_live_twin(items: Iterable[dict[str, Any]], base_params: TwinParameters,
                  today: date | None = None, study_by_week: dict[str, int] | None = None,
                  seed: int = 20260813) -> dict[str, Any]:
    today = today or date.today()
    grid = weekly_observations(items, today, study_by_week)
    weeks = grid["weeks"]
    dims = base_params.dim_names
    if not weeks:
        return {"ready": False,
                "reason": "There is not yet a full week of Moodle activity, deadlines or "
                          "grades to learn from. The twin updates every Monday.",
                "weeks": [], "channels": [], "assumptions": ASSUMPTIONS}

    plan = _channel_plan(weeks)
    channels = [{"name": c, "label": LABEL[c], "source": SOURCE[c],
                 "available": bool(plan[c]["available"]), "evidence": plan[c]["evidence"],
                 "assumed_loading": c == "study"}
                for c in (*COUNT_CHANNELS, "submission", "score", "study")]
    if not any(ch["available"] for ch in channels):
        return {"ready": False,
                "reason": "Moodle returned too little to model yet: the twin needs at least "
                          "a few completed activities, two past deadlines, or two grades.",
                "weeks": [], "channels": channels, "assumptions": ASSUMPTIONS}

    p = _anchored_params(base_params, weeks, plan)
    rows = _obs_rows(weeks, p)
    filt = TwinFilter(p)
    theta = np.asarray(p.mu0, dtype=float)
    traj = filt.filter_student("me", "moodle", rows, theta)
    # Empirical-Bayes set point from the student's own filtered history, then refilter.
    means = traj.means()
    theta = p.setpoint("moodle", means.mean(axis=0), len(rows))
    traj = filt.filter_student("me", "moodle", rows, theta)

    within_sd = np.sqrt(np.asarray(p.within_var if p.within_var is not None
                                   else np.ones(p.n_dims), dtype=float))
    out_weeks = []
    for w, s, a in zip(weeks, traj.states, traj.attributions):
        dev = (s.mean - theta) / within_sd
        drivers = _drivers(a, w, plan, dims)
        out_weeks.append({
            "t": w["t"], "start": w["start"],
            "state": {dims[i]: {"mean": float(s.mean[i]), "sd": float(s.sd[i]),
                                "deviation": float(dev[i]), "status": _status(float(dev[i]))}
                      for i in range(len(dims))},
            "observed": {"counts": w["counts"], "deadlines_due": w["deadlines_due"],
                         "deadlines_met": w["deadlines_met"], "deadlines": w["deadlines"],
                         "grades": w["grades"], "study_minutes": w["study_minutes"]},
            "drivers": drivers,
        })

    # -- forecast -----------------------------------------------------------
    cur: TwinState = traj.current
    sim = simulate_forward(cur, theta, p, InterventionScenario.baseline(),
                           horizon=FORECAST_WEEKS, n_particles=N_PARTICLES,
                           rng=np.random.default_rng(seed))
    last_start = date.fromisoformat(weeks[-1]["start"])
    forecast = []
    for h in range(FORECAST_WEEKS):
        z = sim.states[:, h, :]
        row: dict[str, Any] = {
            "start": (last_start + timedelta(weeks=h + 1)).isoformat(),
            "state": {dims[i]: {"q05": float(np.quantile(z[:, i], 0.05)),
                                "q50": float(np.quantile(z[:, i], 0.50)),
                                "q95": float(np.quantile(z[:, i], 0.95))}
                      for i in range(len(dims))},
        }
        if p.submit_params is not None:
            b0, wv = p.submit_params
            pr = _sigmoid(b0 + z @ wv)
            row["p_on_time"] = {"mean": float(pr.mean()), "q05": float(np.quantile(pr, 0.05)),
                                "q95": float(np.quantile(pr, 0.95))}
        forecast.append(row)

    last = out_weeks[-1]
    eng = last["state"][dims[0]]
    # Consecutive recent weeks a little below the student's normal. One such
    # week is within the twin's uncertainty; several in a row is a pattern.
    streak = 0
    for w in reversed(out_weeks):
        if w["state"][dims[0]]["deviation"] <= STREAK_LEVEL:
            streak += 1
        else:
            break
    going = "down" if eng["deviation"] < 0 else "up"
    cause = next((d for d in last["drivers"] if d["direction"] == going), None)
    if eng["status"] != "around your usual":
        headline = f"Last week your {dims[0]} was {eng['status']}"
        headline += f", mainly because of {cause['observed']}." if cause else "."
    elif streak >= 2:
        headline = (f"Your {dims[0]} has been a little below your usual for {streak} weeks "
                    "running")
        headline += f", mainly because of {cause['observed']}." if cause else "."
    else:
        headline = f"Last week your {dims[0]} was {eng['status']}."

    return {
        "ready": True,
        "dim_names": list(dims),
        "baseline": {dims[i]: float(theta[i]) for i in range(len(dims))},
        "within_sd": {dims[i]: float(within_sd[i]) for i in range(len(dims))},
        "weeks": out_weeks,
        "forecast": forecast,
        "headline": headline,
        "below_streak": streak,
        "channels": channels,
        "usual": {k: v["usual"] for k, v in plan.items()},
        "assumptions": ASSUMPTIONS,
        "model": {"fitted_on": base_params.fitted_on, "synthetic": base_params.synthetic,
                  "method": "laplace_approximate"},
    }


# ------------------------------------------------------------ the radar

def deadline_radar(items: Iterable[dict[str, Any]], now: float) -> dict[str, Any]:
    """Plain facts, no model: what is due, what is overdue, what was missed."""
    items = list(items)
    upcoming, overdue, done_recent = [], [], []
    for it in items:
        if it["kind"] not in ("assignment", "quiz", "event") or not it.get("due_at"):
            continue
        due = int(it["due_at"])
        row = {k: it.get(k) for k in ("key", "kind", "course", "name", "url", "due_at",
                                      "submitted", "submitted_at", "status")}
        row["hours_left"] = round((due - now) / 3600.0, 1)
        if due >= now:
            if it.get("submitted") == 1:
                done_recent.append(row)
            elif due - now <= 21 * 86400:
                upcoming.append(row)
        elif it.get("submitted") == 0 and now - due <= 14 * 86400:
            overdue.append(row)
    upcoming.sort(key=lambda r: r["due_at"])
    overdue.sort(key=lambda r: r["due_at"])
    return {"upcoming": upcoming, "overdue": overdue, "submitted_early": done_recent}


def course_summary(items: Iterable[dict[str, Any]], courses: list[dict[str, Any]],
                   now: float) -> list[dict[str, Any]]:
    """Per course: grades so far, the trend of the last three, and quiet spells."""
    items = list(items)
    by: dict[Any, dict[str, list]] = defaultdict(lambda: {"grades": [], "activity": [],
                                                          "missed": []})
    for it in items:
        cid = it.get("course_id") or it.get("course")
        if it["kind"] == "grade" and it.get("grade") is not None:
            by[cid]["grades"].append((it.get("graded_at") or 0, float(it["grade"]),
                                      it.get("name")))
        elif it["kind"] == "activity" and it.get("completed_at"):
            by[cid]["activity"].append(int(it["completed_at"]))
        elif it["kind"] in ("assignment", "quiz") and it.get("submitted") == 0 and \
                it.get("due_at") and int(it["due_at"]) < now:
            by[cid]["missed"].append(it.get("name"))
    out = []
    for c in courses:
        d = by.get(c["id"]) or by.get(c["name"]) or {"grades": [], "activity": [], "missed": []}
        g = sorted(d["grades"])
        vals = [x[1] for x in g]
        last_act = max(d["activity"]) if d["activity"] else None
        trend = None
        if len(vals) >= 4:
            trend = float(np.mean(vals[-3:]) - np.mean(vals[:-3]))
        out.append({
            "id": c["id"], "name": c["name"], "fullname": c.get("fullname"),
            "url": c.get("url"),
            "n_grades": len(vals),
            "average": float(np.mean(vals)) if vals else None,
            "recent": [{"name": x[2], "grade": x[1], "at": x[0] or None} for x in g[-3:]],
            "trend": trend,
            "days_since_activity": round((now - last_act) / 86400.0, 1) if last_act else None,
            "missed": len(d["missed"]),
        })
    return out


def insights(radar: dict[str, Any], courses: list[dict[str, Any]],
             twin: dict[str, Any] | None) -> list[dict[str, str]]:
    """The few sentences worth reading first. Rule-based and checkable."""
    out: list[dict[str, str]] = []
    if radar["overdue"]:
        names = ", ".join(r["name"] for r in radar["overdue"][:3])
        out.append({"level": "alert", "text": f"{len(radar['overdue'])} overdue: {names}. "
                    "Check whether late submission is still open."})
    soon = [r for r in radar["upcoming"] if r["hours_left"] <= 48]
    if soon:
        out.append({"level": "warn", "text": "Due in the next 48 hours: " +
                    ", ".join(f"{r['name']} ({r['course']})" for r in soon[:3]) + "."})
    for c in courses:
        if c["trend"] is not None and c["trend"] <= -0.08:
            out.append({"level": "warn", "text": f"{c['name']}: your last three grades are "
                        f"{abs(c['trend']) * 100:.0f} points below your earlier average."})
        if c["days_since_activity"] is not None and c["days_since_activity"] >= 14 and \
                any(o["days_since_activity"] is not None and o["days_since_activity"] < 7
                    for o in courses):
            out.append({"level": "info", "text": f"No activity completed in {c['name']} for "
                        f"{c['days_since_activity']:.0f} days."})
    if twin and twin.get("ready"):
        out.append({"level": "info", "text": twin["headline"]})
        fc = twin.get("forecast") or []
        if fc and "p_on_time" in fc[0]:
            p = fc[0]["p_on_time"]
            out.append({"level": "info", "text":
                        f"If this week goes like your recent ones, the model puts your chance "
                        f"of meeting a deadline on time at about {p['mean'] * 100:.0f}% "
                        f"(range {p['q05'] * 100:.0f}-{p['q95'] * 100:.0f}%)."})
    return out
