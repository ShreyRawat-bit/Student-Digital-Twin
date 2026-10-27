"""Planner arithmetic: plan templates, progress, weekly counts. No database."""

from __future__ import annotations

import ast
import pathlib

import pytest

from student_twin.planner import PlanError, goal_progress, suggest_plan, week_task_summary

TODAY = "2026-10-27"          # a Tuesday


# ------------------------------------------------------------- templates

@pytest.mark.parametrize("kind,deadline", [
    ("exam", "2026-11-24"), ("assignment", "2026-11-10"),
    ("skill", None), ("skill", "2026-11-20"), ("habit", None),
])
def test_every_suggested_task_is_dated_inside_the_plan_window(kind, deadline):
    tasks = suggest_plan(kind, "DBMS", TODAY, deadline)
    assert tasks
    for t in tasks:
        assert t["due_date"] >= TODAY
        if deadline and kind != "habit":
            assert t["due_date"] <= deadline
        assert t["effort"] in (1, 2, 3)
        assert t["title"].strip()


def test_exam_plan_has_weekly_blocks_then_a_paper_then_a_review():
    tasks = suggest_plan("exam", "DBMS", TODAY, "2026-11-24")   # 28 days
    titles = [t["title"] for t in tasks]
    assert sum("block" in x for x in titles) == 4
    assert titles[-2].startswith("Practice paper") and tasks[-2]["due_date"] == "2026-11-21"
    assert titles[-1].startswith("Final light review") and tasks[-1]["due_date"] == "2026-11-23"


def test_assignment_plan_ends_with_submission_on_the_deadline():
    tasks = suggest_plan("assignment", "ML report", TODAY, "2026-11-10")
    assert tasks[-1]["title"].startswith("Submit")
    assert tasks[-1]["due_date"] == "2026-11-10"
    assert [t["due_date"] for t in tasks] == sorted(t["due_date"] for t in tasks)


def test_exam_far_away_is_capped_not_flooded():
    tasks = suggest_plan("exam", "Finals", TODAY, "2027-10-27")
    assert sum("block" in t["title"] for t in tasks) == 8


@pytest.mark.parametrize("kind,deadline,msg", [
    ("exam", None, "needs a deadline"),
    ("assignment", "2026-10-27", "not after today"),
    ("exam", "2026-10-01", "not after today"),
    ("hobby", None, "unknown goal kind"),
])
def test_a_plan_that_cannot_be_made_says_why(kind, deadline, msg):
    with pytest.raises(PlanError, match=msg):
        suggest_plan(kind, "x", TODAY, deadline)


# -------------------------------------------------------------- progress

def _t(effort, due=None, done=None):
    return {"effort": effort, "due_date": due, "done_on": done}


def test_progress_is_effort_weighted():
    p = goal_progress([_t(3, done="2026-10-20"), _t(1), _t(2)], TODAY)
    assert p["n_tasks"] == 3 and p["n_done"] == 1
    assert p["percent"] == pytest.approx(50.0)


def test_a_goal_with_no_tasks_has_no_percent_rather_than_zero():
    p = goal_progress([], TODAY)
    assert p["percent"] is None
    assert p["on_time_rate"] is None


def test_overdue_and_on_time_rate():
    p = goal_progress([
        _t(1, due="2026-10-20", done="2026-10-19"),     # on time
        _t(1, due="2026-10-20", done="2026-10-22"),     # late
        _t(1, due="2026-10-25"),                        # overdue, open
        _t(1, due="2026-10-30"),                        # open, not yet due
    ], TODAY)
    assert p["overdue"] == 1
    assert p["on_time_rate"] == pytest.approx(0.5)


def test_week_summary_counts_the_monday_to_sunday_week():
    rows = [
        _t(1, due="2026-10-26", done="2026-10-26"),     # Mon, on time
        _t(1, due="2026-10-26"),                        # Mon, overdue by Tuesday
        _t(1, due="2026-10-27", done="2026-10-28"),     # late
        _t(1, due="2026-11-01"),                        # Sun, still open
        _t(1, due="2026-10-19", done="2026-10-27"),     # last week's task, done this week
        _t(1, due="2026-11-02"),                        # next week
    ]
    w = week_task_summary(rows, TODAY, "2026-10-28")
    assert (w["start_date"], w["end_date"]) == ("2026-10-26", "2026-11-01")
    assert w["due"] == 4
    assert w["done_of_due"] == 2
    assert w["on_time"] == 1 and w["late"] == 1
    assert w["open_overdue"] == 1
    assert w["completed"] == 3


def test_the_planner_package_does_not_import_the_model_or_the_store():
    """Same boundary as daily/: plans are raw input and must stay importable
    without the model, and the model must not be one import away from them."""
    import student_twin.planner as pkg

    forbidden = ("adapters", "store", "state", "models", "simulation",
                 "evaluation", "pipeline", "features", "api")
    offenders = []
    for path in sorted(pathlib.Path(pkg.__file__).parent.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.level >= 2:
                bare = (node.module or "").split(".")[0]
                if bare in forbidden:
                    offenders.append(f"{path.name}: {node.module}")
    assert not offenders, offenders
