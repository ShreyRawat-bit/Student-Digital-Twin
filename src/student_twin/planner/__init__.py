"""Goals and tasks: what a student plans, and how the plan is going.

The companion to `daily/`. `daily` records what happened; `planner`
records what a student intends to do and turns their ticks into progress.

    plan    closed vocabularies, rule-based plan templates, and the pure
            progress and weekly-summary arithmetic over task rows.

Same isolation rule as `daily/`: **nothing here imports the model, an
adapter, or the store**, and nothing here produces a model quantity.
Progress is a count over rows the student wrote. Task completion is the
channel a future pilot refit would use (A-07), which is exactly why it is
recorded the same way for everyone - and why it is not model input yet.
"""

from __future__ import annotations

from .plan import (
    EFFORT_LABELS,
    GOAL_KINDS,
    GOAL_STATUSES,
    TASK_SOURCES,
    PlanError,
    goal_progress,
    suggest_plan,
    week_task_summary,
)

__all__ = [
    "EFFORT_LABELS",
    "GOAL_KINDS",
    "GOAL_STATUSES",
    "TASK_SOURCES",
    "PlanError",
    "goal_progress",
    "suggest_plan",
    "week_task_summary",
]
