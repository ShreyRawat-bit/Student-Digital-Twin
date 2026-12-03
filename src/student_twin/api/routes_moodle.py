"""HTTP routes for the Moodle connection, the live twin and the mentor view.

    POST   /profiles/{id}/moodle/connect   link an account (password, token,
                                           calendar link, or sample data) and sync
    POST   /profiles/{id}/moodle/sync      pull again
    GET    /profiles/{id}/moodle           deadlines, courses, insights
    GET    /profiles/{id}/moodle/twin      the live twin on the student's own weeks
    PUT    /profiles/{id}/moodle/settings  planner import / share with mentor
    DELETE /profiles/{id}/moodle           disconnect and erase the fetched data
    GET    /mentor/overview                students who chose to share

Moodle is called synchronously inside the request. A sync is a few dozen
small calls made in parallel and finishes in seconds; a job queue would be
machinery this project does not need yet.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Path
from pydantic import BaseModel, Field

from ..moodle.client import MoodleClient, MoodleError, fetch_ics, get_token, normalise_site
from ..moodle.fetch import fetch_snapshot
from ..moodle.ics import parse_ics
from ..moodle.sample import sample_snapshot
from ..moodle.twin import (
    course_summary,
    deadline_radar,
    insights,
    params_from_json,
    run_live_twin,
)
from ..planner import PlanError, suggest_plan
from ..store.repository import Repository
from .deps import get_repo, get_settings_dep
from .routes_daily import _guard_writes, _profile_or_404
from .settings import Settings

router = APIRouter()

#: Deadlines further out than this are not imported into the planner yet;
#: the next sync will pick them up when they come closer.
IMPORT_HORIZON_DAYS = 35


class ConnectIn(BaseModel):
    method: Literal["password", "token", "ics", "sample"]
    site_url: str | None = None
    username: str | None = None
    password: str | None = Field(default=None, repr=False)
    token: str | None = Field(default=None, repr=False)
    ics_url: str | None = None


class SettingsIn(BaseModel):
    import_to_planner: bool | None = None
    share_with_mentor: bool | None = None


def _moodle_http_error(exc: MoodleError) -> HTTPException:
    status = 502 if exc.code in ("unreachable", "http_error") else 422
    return HTTPException(status, detail={"error": exc.code, "detail": str(exc),
                                         "hint": exc.hint})


def _link_or_404(repo: Repository, profile_id: str) -> dict[str, Any]:
    link = repo.moodle_link(profile_id)
    if not link:
        raise HTTPException(404, detail={"error": "moodle_not_connected",
                                         "detail": "No Moodle account is connected.",
                                         "hint": "Connect one on the Moodle screen."})
    return link


def _public_link(link: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in link.items() if k not in ("token", "ics_url")}
    out["has_token"] = bool(link.get("token"))
    return out


# ------------------------------------------------------------------ sync

def _snapshot(link: dict[str, Any]) -> dict[str, Any]:
    if link["method"] == "sample":
        return sample_snapshot()
    if link["method"] == "ics":
        items = parse_ics(fetch_ics(link["ics_url"]))
        names = sorted({i["course"] for i in items if i.get("course")})
        return {"items": items, "courses": [{"id": n, "name": n, "fullname": n,
                                             "url": None} for n in names],
                "notes": ["Calendar link: Moodle shares deadlines only this way, so the "
                          "twin has no submissions, grades or activity to learn from. "
                          "Connect with your login or a token for the full picture."],
                "site_name": link.get("site_name"), "fullname": None}
    with MoodleClient(link["site_url"], link["token"]) as client:
        return fetch_snapshot(client)


def _local_day(ts: int) -> date:
    return datetime.fromtimestamp(int(ts)).date()


def _import_deadlines(repo: Repository, profile_id: str,
                      items: list[dict[str, Any]]) -> dict[str, int]:
    """Moodle deadlines -> planner goals, once each.

    A goal the student deleted stays deleted (its link row keeps a NULL
    goal_id). A deadline submitted in Moodle marks its goal done. A due date
    moved in Moodle moves the goal.
    """
    links = repo.moodle_goal_links(profile_id)
    today = date.today()
    created = updated = closed = 0
    for it in items:
        if it["kind"] not in ("assignment", "quiz", "event") or not it.get("due_at"):
            continue
        due = _local_day(it["due_at"])
        key = it["key"]
        if key in links:
            gid = links[key]
            g = repo.goal(profile_id, gid) if gid else None
            if not g or g["status"] != "active":
                continue
            if it.get("submitted") == 1:
                repo.update_goal(profile_id, gid, {"status": "done"})
                closed += 1
            elif g["deadline"] != due.isoformat():
                repo.update_goal(profile_id, gid, {"deadline": due.isoformat()})
                updated += 1
            continue
        if it.get("submitted") == 1 or due <= today or \
                due > today + timedelta(days=IMPORT_HORIZON_DAYS):
            continue
        kind = "exam" if it["kind"] == "quiz" else "assignment"
        title = str(it.get("name") or "Moodle deadline")[:200]
        gid = repo.create_goal(profile_id, {"title": title, "kind": kind,
                                            "course": it.get("course"),
                                            "deadline": due.isoformat()})
        try:
            plan = suggest_plan(kind, title, today, due)
        except PlanError:
            plan = []
        if plan:
            repo.create_tasks(profile_id, gid, plan, source="suggested")
        repo.link_moodle_goal(profile_id, key, gid)
        created += 1
    return {"created": created, "updated": updated, "closed": closed}


def _sync(repo: Repository, profile_id: str, link: dict[str, Any]) -> dict[str, Any]:
    try:
        snap = _snapshot(link)
    except MoodleError as exc:
        repo.record_moodle_sync(profile_id, None, error=str(exc))
        raise _moodle_http_error(exc) from exc
    repo.record_moodle_sync(profile_id, snap)
    imported = {"created": 0, "updated": 0, "closed": 0}
    if link.get("import_to_planner", True):
        imported = _import_deadlines(repo, profile_id, snap["items"])
    return imported


# ------------------------------------------------------------ the twin

def _base_params(repo: Repository):
    run_id = repo.latest_run_id("oulad") or repo.latest_run_id()
    run = repo.run(run_id) if run_id else None
    if not run or not run.get("params"):
        raise HTTPException(503, detail={
            "error": "no_model_run",
            "detail": "The database has no fitted model to run the twin with.",
            "hint": "Run: python scripts/ingest_run.py --adapter oulad"})
    return run_id, params_from_json(run["params"])


def _study_by_week(repo: Repository, profile_id: str) -> dict[str, int]:
    """Weekly totals of study minutes from check-ins and the journal.

    A week with no recorded day is absent, not zero.
    """
    today = date.today()
    start = today - timedelta(weeks=27)
    out: dict[str, int] = {}
    for d in repo.days_between(profile_id, start.isoformat(), today.isoformat()):
        day = date.fromisoformat(d["date"])
        mon = (day - timedelta(days=day.weekday())).isoformat()
        mins = sum(int(a["minutes"]) for a in d.get("activities") or []
                   if a.get("category") == "study" and a.get("minutes") is not None)
        out[mon] = out.get(mon, 0) + mins
    return out


def _twin_payload(repo: Repository, profile_id: str,
                  items: list[dict[str, Any]]) -> dict[str, Any]:
    run_id, params = _base_params(repo)
    twin = run_live_twin(items, params, study_by_week=_study_by_week(repo, profile_id))
    twin["model_run"] = run_id
    return twin


def _overview(repo: Repository, profile_id: str, link: dict[str, Any],
              with_twin: bool = True) -> dict[str, Any]:
    items = repo.moodle_items(profile_id)
    now = time.time()
    radar = deadline_radar(items, now)
    courses = course_summary(items, link.get("courses") or [], now)
    twin = None
    if with_twin and link["method"] != "ics":
        try:
            twin = _twin_payload(repo, profile_id, items)
        except HTTPException:
            twin = None
    return {"link": _public_link(link), "radar": radar, "courses": courses,
            "insights": insights(radar, courses, twin),
            "sample": link["method"] == "sample",
            "counts": {"items": len(items)}}


# --------------------------------------------------------------- routes

@router.post("/profiles/{profile_id}/moodle/connect", tags=["moodle"],
             summary="Connect a Moodle account and pull it once")
def connect(profile_id: str = Path(...), body: ConnectIn = Body(...),
            repo: Repository = Depends(get_repo),
            settings: Settings = Depends(get_settings_dep)) -> dict[str, Any]:
    _guard_writes(settings)
    _profile_or_404(repo, profile_id)
    site = token = ics = None
    uid = fullname = site_name = None
    try:
        if body.method in ("password", "token"):
            site = normalise_site(body.site_url or "")
            if body.method == "password":
                if not body.username or not body.password:
                    raise MoodleError("Enter your Moodle username and password.", "missing")
                token = get_token(site, body.username, body.password)
            else:
                token = (body.token or "").strip()
                if not token:
                    raise MoodleError("Paste your Moodle token.", "missing")
            with MoodleClient(site, token) as c:
                info = c.call("core_webservice_get_site_info")
            uid, fullname, site_name = int(info["userid"]), info.get("fullname"), \
                info.get("sitename")
        elif body.method == "ics":
            ics = (body.ics_url or "").strip()
            parse_ics(fetch_ics(ics))          # validate before saving
            site_name = "Moodle calendar"
        else:
            site_name = "Sample College Moodle (sample data)"
            fullname = "Sample student"
    except MoodleError as exc:
        raise _moodle_http_error(exc) from exc

    repo.save_moodle_link(profile_id, method="token" if body.method == "password"
                          else body.method, site_url=site, token=token, ics_url=ics,
                          moodle_user_id=uid, moodle_fullname=fullname,
                          site_name=site_name)
    link = repo.moodle_link(profile_id)
    imported = _sync(repo, profile_id, link)
    out = _overview(repo, profile_id, repo.moodle_link(profile_id))
    out["imported"] = imported
    return out


@router.post("/profiles/{profile_id}/moodle/sync", tags=["moodle"],
             summary="Pull the latest from Moodle")
def sync(profile_id: str = Path(...), repo: Repository = Depends(get_repo),
         settings: Settings = Depends(get_settings_dep)) -> dict[str, Any]:
    _guard_writes(settings)
    _profile_or_404(repo, profile_id)
    link = _link_or_404(repo, profile_id)
    imported = _sync(repo, profile_id, link)
    out = _overview(repo, profile_id, repo.moodle_link(profile_id))
    out["imported"] = imported
    return out


@router.get("/profiles/{profile_id}/moodle", tags=["moodle"],
            summary="Deadlines, courses and insights from the last sync")
def overview(profile_id: str = Path(...), repo: Repository = Depends(get_repo)) -> dict:
    _profile_or_404(repo, profile_id)
    link = repo.moodle_link(profile_id)
    if not link:
        return {"link": None}
    return _overview(repo, profile_id, link)


@router.get("/profiles/{profile_id}/moodle/twin", tags=["moodle"],
            summary="The live twin, run on this student's own Moodle weeks")
def live_twin(profile_id: str = Path(...), repo: Repository = Depends(get_repo)) -> dict:
    _profile_or_404(repo, profile_id)
    link = _link_or_404(repo, profile_id)
    payload = _twin_payload(repo, profile_id, repo.moodle_items(profile_id))
    payload["sample"] = link["method"] == "sample"
    payload["calendar_only"] = link["method"] == "ics"
    return payload


@router.put("/profiles/{profile_id}/moodle/settings", tags=["moodle"])
def update_settings(profile_id: str = Path(...), body: SettingsIn = Body(...),
                    repo: Repository = Depends(get_repo),
                    settings: Settings = Depends(get_settings_dep)) -> dict:
    _guard_writes(settings)
    _profile_or_404(repo, profile_id)
    _link_or_404(repo, profile_id)
    repo.update_moodle_settings(profile_id, body.model_dump(exclude_none=True))
    return {"link": _public_link(repo.moodle_link(profile_id))}


@router.delete("/profiles/{profile_id}/moodle", status_code=204, tags=["moodle"],
               summary="Disconnect and erase everything fetched from Moodle")
def disconnect(profile_id: str = Path(...), repo: Repository = Depends(get_repo),
               settings: Settings = Depends(get_settings_dep)) -> None:
    _guard_writes(settings)
    _profile_or_404(repo, profile_id)
    repo.delete_moodle_link(profile_id)


@router.get("/mentor/overview", tags=["mentor"],
            summary="Students who chose to share, most in need of a check-in first")
def mentor_overview(repo: Repository = Depends(get_repo),
                    settings: Settings = Depends(get_settings_dep),
                    x_mentor_code: str | None = Header(default=None)) -> dict:
    if settings.mentor_code and x_mentor_code != settings.mentor_code:
        raise HTTPException(403, detail={"error": "mentor_code",
                                         "detail": "Enter the mentor access code."})
    now = time.time()
    try:
        run_id, params = _base_params(repo)
    except HTTPException:
        run_id, params = None, None
    students = []
    for s in repo.shared_moodle_profiles():
        pid = s["profile_id"]
        link = repo.moodle_link(pid)
        items = repo.moodle_items(pid)
        radar = deadline_radar(items, now)
        courses = course_summary(items, link.get("courses") or [], now)
        twin = None
        if params is not None and link["method"] != "ics":
            twin = run_live_twin(items, params, study_by_week=_study_by_week(repo, pid))
        last = (twin or {}).get("weeks", [None])[-1] if twin and twin.get("ready") else None
        eng = None
        if last:
            dim = twin["dim_names"][0]
            eng = {"deviation": last["state"][dim]["deviation"],
                   "status": last["state"][dim]["status"],
                   "below_streak": twin.get("below_streak", 0),
                   "drivers": [d["observed"] for d in last["drivers"][:2]]}
        graded = [c["average"] for c in courses if c["average"] is not None]
        flags = len(radar["overdue"]) * 2 + sum(1 for c in courses if c["trend"] is not None
                                                and c["trend"] <= -0.08)
        if eng and eng["deviation"] <= -0.4:
            flags += 2 if eng["deviation"] <= -1.0 else 1
        elif eng and eng["below_streak"] >= 2:
            flags += 1
        students.append({
            "profile_id": pid, "name": s["display_name"] or "Unnamed student",
            "sample": link["method"] == "sample", "last_sync_at": s["last_sync_at"],
            "overdue": [r["name"] for r in radar["overdue"]],
            "due_this_week": sum(1 for r in radar["upcoming"] if r["hours_left"] <= 168),
            "average_grade": sum(graded) / len(graded) if graded else None,
            "falling_courses": [c["name"] for c in courses
                                if c["trend"] is not None and c["trend"] <= -0.08],
            "engagement": eng,
            "attention": flags,
        })
    students.sort(key=lambda r: (-r["attention"], r["name"]))
    return {"students": students, "model_run": run_id,
            "code_required": bool(settings.mentor_code)}
