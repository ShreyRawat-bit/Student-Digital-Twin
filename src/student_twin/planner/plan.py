"""Plan templates and progress arithmetic. Pure functions over plain dicts.

Suggested plans are deliberately rule-based. They are a starting point the
student edits, not a recommendation from the model: the model has never
seen a task and has no basis for saying what anyone should do. Each
template is a few lines a reader can check against common study advice.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Iterable

from ..daily.calendar import monday_of, parse_date

#: The same lists the CHECK constraints in migration 004 use.
GOAL_KINDS = ("exam", "assignment", "skill", "habit")
GOAL_STATUSES = ("active", "done", "archived")
TASK_SOURCES = ("student", "suggested")
EFFORT_LABELS = {1: "small", 2: "medium", 3: "large"}

#: Caps so a goal set a year out does not generate fifty tasks.
MAX_EXAM_BLOCKS = 8
SKILL_WEEKS = 6
HABIT_DAYS = 7


class PlanError(ValueError):
    """A plan cannot be suggested for this goal as given."""


def _task(title: str, due: date, effort: int) -> dict[str, Any]:
    return {"title": title, "due_date": due.isoformat(), "effort": effort}


def suggest_plan(kind: str, title: str, today: str | date,
                 deadline: str | date | None) -> list[dict[str, Any]]:
    """A dated task list for a goal, every due date in [today, deadline].

    exam        one revision block per week until the deadline (capped),
                a practice paper three days before, a light review the
                day before
    assignment  brief, research, draft, revise, submit - spread over the
                time available at 10/30/60/85/100 percent
    skill       two practice sessions a week for six weeks (or until the
                deadline), then a small project that uses the skill
    habit       the habit once a day for the next seven days
    """
    if kind not in GOAL_KINDS:
        raise PlanError(f"unknown goal kind {kind!r}; expected one of {GOAL_KINDS}")
    t0 = parse_date(today)
    end = parse_date(deadline) if deadline else None
    if kind in ("exam", "assignment"):
        if end is None:
            raise PlanError(f"an {kind} goal needs a deadline to plan backwards from")
        if end <= t0:
            raise PlanError(f"the deadline {end.isoformat()} is not after today "
                            f"({t0.isoformat()}), so there is no time to plan")
    name = title.strip()

    if kind == "exam":
        tasks = []
        days = (end - t0).days
        n_blocks = max(1, min(MAX_EXAM_BLOCKS, days // 7))
        for i in range(n_blocks):
            due = min(t0 + timedelta(days=7 * (i + 1) - 1), end - timedelta(days=4))
            tasks.append(_task(f"Revise for {name}: block {i + 1} of {n_blocks}",
                               max(due, t0), 2))
        if days >= 4:
            tasks.append(_task(f"Practice paper for {name}", end - timedelta(days=3), 3))
        tasks.append(_task(f"Final light review for {name}",
                           max(end - timedelta(days=1), t0), 1))
        return tasks

    if kind == "assignment":
        span = (end - t0).days
        steps = [("Read the brief and list requirements", 0.10, 1),
                 ("Research and gather material", 0.30, 2),
                 ("Write the first draft", 0.60, 3),
                 ("Revise and check against the brief", 0.85, 2),
                 ("Submit", 1.00, 1)]
        return [_task(f"{step}: {name}", t0 + timedelta(days=round(span * frac)), effort)
                for step, frac, effort in steps]

    if kind == "skill":
        weeks = SKILL_WEEKS
        if end is not None:
            weeks = max(1, min(SKILL_WEEKS, (end - t0).days // 7))
        tasks = []
        for w in range(weeks):
            start = t0 + timedelta(days=7 * w)
            for k, offset in enumerate((1, 4)):
                tasks.append(_task(f"Practice {name}: week {w + 1}, session {k + 1}",
                                   start + timedelta(days=offset), 2))
        last = t0 + timedelta(days=7 * weeks)
        if end is not None:
            last = min(last, end)
        tasks.append(_task(f"Small project using {name}", last, 3))
        return [t for t in tasks if end is None or t["due_date"] <= end.isoformat()]

    # habit
    return [_task(name, t0 + timedelta(days=i), 1) for i in range(HABIT_DAYS)]


def _is_done(t: dict[str, Any]) -> bool:
    return t.get("done_on") is not None


def goal_progress(tasks: Iterable[dict[str, Any]], today: str | date) -> dict[str, Any]:
    """Effort-weighted progress over a goal's tasks.

    `percent` is None for a goal with no tasks: 0% would claim the student
    has done nothing toward something they have not yet broken down.
    `on_time_rate` is None until a dated task has been completed.
    """
    rows = list(tasks)
    t = parse_date(today).isoformat()
    effort_total = sum(int(r["effort"]) for r in rows)
    effort_done = sum(int(r["effort"]) for r in rows if _is_done(r))
    dated_done = [r for r in rows if _is_done(r) and r.get("due_date")]
    on_time = sum(1 for r in dated_done if r["done_on"] <= r["due_date"])
    return {
        "n_tasks": len(rows),
        "n_done": sum(1 for r in rows if _is_done(r)),
        "effort_total": effort_total,
        "effort_done": effort_done,
        "percent": (100.0 * effort_done / effort_total) if effort_total else None,
        "overdue": sum(1 for r in rows
                       if not _is_done(r) and r.get("due_date") and r["due_date"] < t),
        "on_time_rate": (on_time / len(dated_done)) if dated_done else None,
    }


def week_task_summary(tasks: Iterable[dict[str, Any]], any_day: str | date,
                      today: str | date) -> dict[str, Any]:
    """What happened to the tasks of the Monday-Sunday week containing `any_day`.

    due            tasks whose due date falls in the week
    done_of_due    how many of those are ticked (whenever they were ticked)
    on_time        ticked on or before their due date
    late           ticked after their due date
    open_overdue   due in the week, not ticked, and the due date has passed
    completed      tasks ticked during the week, whatever their due date

    These are counts of student-entered rows. They are the candidate pilot
    channels described in A-07 and are not fed to the model.
    """
    mon = monday_of(any_day)
    start, end = mon.isoformat(), (mon + timedelta(days=6)).isoformat()
    t = parse_date(today).isoformat()
    rows = list(tasks)
    due = [r for r in rows if r.get("due_date") and start <= r["due_date"] <= end]
    done_due = [r for r in due if _is_done(r)]
    return {
        "start_date": start,
        "end_date": end,
        "due": len(due),
        "done_of_due": len(done_due),
        "on_time": sum(1 for r in done_due if r["done_on"] <= r["due_date"]),
        "late": sum(1 for r in done_due if r["done_on"] > r["due_date"]),
        "open_overdue": sum(1 for r in due if not _is_done(r) and r["due_date"] < t),
        "completed": sum(1 for r in rows if _is_done(r) and start <= r["done_on"] <= end),
    }
