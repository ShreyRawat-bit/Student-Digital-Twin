"""HTTP routes for goals, tasks and the Today screen.

The planning half of what a student writes. Same conventions as
`routes_daily.py`, and for the same reasons:

* every path that touches a student's rows begins `/profiles/{profile_id}`,
  and every repository call is scoped by it, so another profile's goal or
  task is a 404 rather than an edit
* writes ride the `allow_profiles` switch, because plans are the same
  category of personal data as days
* errors are `{"error": slug, "detail": sentence, "hint": optional}`

Ticking a task is the one write here with a server-side value: the
completion date is stamped as today, never accepted from the client. A
client that could send its own `done_on` could back-date every task to
look on time, and the on-time rate is the signal this feature exists to
collect.
"""

from __future__ import annotations

import sqlite3
from datetime import date as _date

from fastapi import APIRouter, Body, Depends, HTTPException, Path, Query

from ..planner import PlanError, suggest_plan
from ..store.repository import Repository
from . import services
from .deps import get_repo, get_settings_dep
from .routes_daily import _guard_writes, _profile_or_404, _reject_before_week_one
from .schemas import (
    CheckIn,
    CheckInUpdate,
    GoalCreate,
    GoalOut,
    GoalUpdate,
    PlanPreview,
    TaskCreate,
    TaskOut,
    TaskUpdate,
    TodayOut,
)
from .settings import Settings

router = APIRouter()

PLAN_NOTE = ("A rule-based starting point, not advice from the model. Edit, move "
             "or delete any task; the model has never seen a task and has no "
             "basis for saying what anyone should do.")


def _today() -> str:
    return _date.today().isoformat()


def _goal_or_404(repo: Repository, profile_id: str, goal_id: str) -> dict:
    g = repo.goal(profile_id, goal_id)
    if not g:
        raise HTTPException(404, detail={
            "error": "goal_not_found",
            "detail": f"goal {goal_id!r} is not on this profile"})
    return g


def _task_or_404(repo: Repository, profile_id: str, task_id: str) -> dict:
    t = repo.task(profile_id, task_id)
    if not t:
        raise HTTPException(404, detail={
            "error": "task_not_found",
            "detail": f"task {task_id!r} is not on this profile"})
    return t


def _plan_or_422(kind: str, title: str, deadline: str | None) -> list[dict]:
    try:
        return suggest_plan(kind, title, _today(), deadline)
    except PlanError as exc:
        raise HTTPException(422, detail={"error": "cannot_plan", "detail": str(exc)}) from exc


def _integrity_422(exc: sqlite3.IntegrityError, what: str) -> HTTPException:
    return HTTPException(422, detail={"error": f"invalid_{what}", "detail": str(exc)})


# --------------------------------------------------------------- preview

@router.get("/planner/suggest", response_model=PlanPreview, tags=["planner"],
            summary="Preview the suggested task list for a goal, without saving")
def preview_plan(kind: str = Query(...), title: str = Query(..., min_length=1),
                 deadline: str | None = Query(None)) -> PlanPreview:
    tasks = _plan_or_422(kind, title, deadline)
    return PlanPreview(tasks=[TaskCreate(**t) for t in tasks], note=PLAN_NOTE)


# ----------------------------------------------------------------- goals

@router.get("/profiles/{profile_id}/goals", response_model=list[GoalOut],
            tags=["planner"], summary="Every goal, with its tasks and progress")
def list_goals(profile_id: str = Path(...),
               repo: Repository = Depends(get_repo)) -> list[GoalOut]:
    _profile_or_404(repo, profile_id)
    today = _today()
    return [services.goal_out(repo, profile_id, g, today) for g in repo.goals(profile_id)]


@router.post("/profiles/{profile_id}/goals", response_model=GoalOut, status_code=201,
             tags=["planner"], summary="Create a goal, optionally with a suggested plan")
def create_goal(profile_id: str = Path(...), body: GoalCreate = Body(...),
                repo: Repository = Depends(get_repo),
                settings: Settings = Depends(get_settings_dep)) -> GoalOut:
    """The plan is computed before the goal is written.

    A goal whose suggested plan cannot be made (a deadline already past)
    is rejected whole, rather than created empty with a 422 the client
    then has to reconcile.
    """
    _guard_writes(settings)
    _profile_or_404(repo, profile_id)
    plan = _plan_or_422(body.kind, body.title, body.deadline) if body.suggest_plan else []
    try:
        goal_id = repo.create_goal(profile_id, body.model_dump())
    except sqlite3.IntegrityError as exc:
        raise _integrity_422(exc, "goal") from exc
    if plan:
        repo.create_tasks(profile_id, goal_id, plan, source="suggested")
    return services.goal_out(repo, profile_id, repo.goal(profile_id, goal_id), _today())


@router.get("/profiles/{profile_id}/goals/{goal_id}", response_model=GoalOut,
            tags=["planner"], summary="One goal")
def get_goal(profile_id: str = Path(...), goal_id: str = Path(...),
             repo: Repository = Depends(get_repo)) -> GoalOut:
    _profile_or_404(repo, profile_id)
    return services.goal_out(repo, profile_id, _goal_or_404(repo, profile_id, goal_id),
                             _today())


@router.put("/profiles/{profile_id}/goals/{goal_id}", response_model=GoalOut,
            tags=["planner"], summary="Edit a goal. Omitted fields are unchanged.")
def update_goal(profile_id: str = Path(...), goal_id: str = Path(...),
                body: GoalUpdate = Body(...),
                repo: Repository = Depends(get_repo),
                settings: Settings = Depends(get_settings_dep)) -> GoalOut:
    _guard_writes(settings)
    _profile_or_404(repo, profile_id)
    _goal_or_404(repo, profile_id, goal_id)
    try:
        repo.update_goal(profile_id, goal_id, body.model_dump(exclude_unset=True))
    except sqlite3.IntegrityError as exc:
        raise _integrity_422(exc, "goal") from exc
    return services.goal_out(repo, profile_id, repo.goal(profile_id, goal_id), _today())


@router.delete("/profiles/{profile_id}/goals/{goal_id}", status_code=204,
               tags=["planner"], summary="Delete a goal and all its tasks")
def delete_goal(profile_id: str = Path(...), goal_id: str = Path(...),
                repo: Repository = Depends(get_repo),
                settings: Settings = Depends(get_settings_dep)) -> None:
    _guard_writes(settings)
    _profile_or_404(repo, profile_id)
    if not repo.delete_goal(profile_id, goal_id):
        raise HTTPException(404, detail={
            "error": "goal_not_found",
            "detail": f"goal {goal_id!r} is not on this profile"})


@router.post("/profiles/{profile_id}/goals/{goal_id}/suggest", response_model=GoalOut,
             tags=["planner"], summary="Append the suggested plan to an existing goal")
def suggest_into_goal(profile_id: str = Path(...), goal_id: str = Path(...),
                      repo: Repository = Depends(get_repo),
                      settings: Settings = Depends(get_settings_dep)) -> GoalOut:
    _guard_writes(settings)
    _profile_or_404(repo, profile_id)
    g = _goal_or_404(repo, profile_id, goal_id)
    plan = _plan_or_422(g["kind"], g["title"], g["deadline"])
    repo.create_tasks(profile_id, goal_id, plan, source="suggested")
    return services.goal_out(repo, profile_id, repo.goal(profile_id, goal_id), _today())


# ----------------------------------------------------------------- tasks

@router.post("/profiles/{profile_id}/goals/{goal_id}/tasks", response_model=TaskOut,
             status_code=201, tags=["planner"], summary="Add one task to a goal")
def create_task(profile_id: str = Path(...), goal_id: str = Path(...),
                body: TaskCreate = Body(...),
                repo: Repository = Depends(get_repo),
                settings: Settings = Depends(get_settings_dep)) -> TaskOut:
    _guard_writes(settings)
    _profile_or_404(repo, profile_id)
    _goal_or_404(repo, profile_id, goal_id)
    try:
        task_id = repo.create_tasks(profile_id, goal_id, [body.model_dump()])[0]
    except sqlite3.IntegrityError as exc:
        raise _integrity_422(exc, "task") from exc
    return services.task_out(repo.task(profile_id, task_id), _today())


@router.put("/profiles/{profile_id}/tasks/{task_id}", response_model=TaskOut,
            tags=["planner"], summary="Edit, tick or reopen a task")
def update_task(profile_id: str = Path(...), task_id: str = Path(...),
                body: TaskUpdate = Body(...),
                repo: Repository = Depends(get_repo),
                settings: Settings = Depends(get_settings_dep)) -> TaskOut:
    _guard_writes(settings)
    _profile_or_404(repo, profile_id)
    current = _task_or_404(repo, profile_id, task_id)
    fields = body.model_dump(exclude_unset=True)
    done = fields.pop("done", None)
    if done is True and not current["done_on"]:
        fields["done_on"] = _today()
    elif done is False:
        fields["done_on"] = None
    try:
        repo.update_task(profile_id, task_id, fields)
    except sqlite3.IntegrityError as exc:
        raise _integrity_422(exc, "task") from exc
    return services.task_out(repo.task(profile_id, task_id), _today())


@router.delete("/profiles/{profile_id}/tasks/{task_id}", status_code=204,
               tags=["planner"], summary="Delete one task")
def delete_task(profile_id: str = Path(...), task_id: str = Path(...),
                repo: Repository = Depends(get_repo),
                settings: Settings = Depends(get_settings_dep)) -> None:
    _guard_writes(settings)
    _profile_or_404(repo, profile_id)
    if not repo.delete_task(profile_id, task_id):
        raise HTTPException(404, detail={
            "error": "task_not_found",
            "detail": f"task {task_id!r} is not on this profile"})


# ----------------------------------------------------------------- today

@router.get("/profiles/{profile_id}/today", response_model=TodayOut,
            tags=["planner"], summary="Due, overdue and upcoming tasks, the check-in, "
                                      "and this week's counts")
def today(profile_id: str = Path(...),
          repo: Repository = Depends(get_repo)) -> TodayOut:
    _profile_or_404(repo, profile_id)
    return services.today_view(repo, profile_id, _today())


@router.put("/profiles/{profile_id}/checkin", response_model=CheckIn,
            tags=["planner"], summary="Save today's check-in. Omitted fields are unchanged; "
                                      "null clears one.")
def save_checkin(profile_id: str = Path(...), body: CheckInUpdate = Body(...),
                 repo: Repository = Depends(get_repo),
                 settings: Settings = Depends(get_settings_dep)) -> CheckIn:
    """Stored in today's daily record, so the journal data and the check-in
    are one history rather than two that can disagree."""
    _guard_writes(settings)
    _profile_or_404(repo, profile_id)
    iso = _today()
    _reject_before_week_one(repo, profile_id, iso)
    services.save_checkin(repo, profile_id, iso, body.model_dump(exclude_unset=True))
    return services.read_checkin(repo.day(profile_id, iso))
