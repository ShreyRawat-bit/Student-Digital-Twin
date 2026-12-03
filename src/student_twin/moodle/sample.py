"""A sample Moodle account, for trying the product without one.

Deterministic, dated relative to today so it never goes stale, and
labelled `sample` everywhere it is shown. Its story is simple and typical:
a steady start, a three-week slump (a missed assignment, fewer
activities, weak grades), a recovery, then a fresh dip in the last two
weeks (activity falling, last week's lab sheet missed) - the moment the
twin exists to catch - with deadlines coming up.

It is NOT a student and nothing computed from it is a finding.
"""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

import numpy as np

from .fetch import item

COURSES = [
    (101, "CS301", "Data Structures and Algorithms"),
    (102, "CS305", "Database Management Systems"),
    (103, "MA210", "Probability and Statistics"),
    (104, "HS120", "Professional Communication"),
]
WEEKS = 14
SLUMP = (7, 8, 9)
#: The recent dip the demo should surface: milder than the slump, and current.
DIP = (12, 13)


def _ts(d: date, hour: int = 23, minute: int = 59) -> int:
    return int(datetime(d.year, d.month, d.day, hour, minute).timestamp())


def sample_snapshot(today: date | None = None) -> dict[str, Any]:
    today = today or date.today()
    rng = np.random.default_rng(7)
    monday = today - timedelta(days=today.weekday())
    start = monday - timedelta(weeks=WEEKS)
    items: list[dict[str, Any]] = []

    for w in range(WEEKS):
        wk = start + timedelta(weeks=w)
        slump = w in SLUMP
        dip = w in DIP
        # platform activity: pages read, files opened, forum posts
        for cid, short, _ in COURSES:
            n_pages = int(rng.poisson(1.0 if slump else 1.4 if dip else 3.0))
            n_files = int(rng.poisson(0.5 if slump else 0.7 if dip else 1.6))
            n_forum = int(rng.poisson(0.1 if slump or dip else 0.4))
            for kind, n, mod in (("page", n_pages, "page"), ("file", n_files, "resource"),
                                 ("forum", n_forum, "forum")):
                for i in range(n):
                    day = wk + timedelta(days=int(rng.integers(0, 7)))
                    items.append(item(key=f"done:{cid}:{w}:{kind}:{i}", kind="activity",
                                      course_id=cid, course=short, modname=mod,
                                      completed_at=_ts(day, 10 + i, 0)))
        # one assignment a week, rotating through the first three courses
        cid, short, _ = COURSES[w % 3]
        due = wk + timedelta(days=4)
        missed = w in (8, 13)
        late = w in (7, 12)
        sub_at = None if missed else _ts(due + timedelta(days=1 if late else -1), 20, 0)
        items.append(item(key=f"assign:s{w}", kind="assignment", course_id=cid, course=short,
                          name=f"Lab sheet {w + 1}", modname="assign", due_at=_ts(due),
                          submitted=0 if missed else 1, submitted_at=sub_at,
                          status="new" if missed else "submitted"))
        if not missed:
            base = 0.58 if slump else 0.68 if dip else 0.78
            g = float(np.clip(base + rng.normal(0, 0.06), 0.2, 0.98))
            items.append(item(key=f"grade:s{w}", kind="grade", course_id=cid, course=short,
                              name=f"Lab sheet {w + 1}", modname="assign", grade=round(g, 3),
                              graded_at=sub_at))
        # a fortnightly quiz in MA210
        if w % 2 == 1:
            qd = wk + timedelta(days=5)
            items.append(item(key=f"quiz:s{w}", kind="quiz", course_id=103, course="MA210",
                              name=f"Weekly quiz {w // 2 + 1}", modname="quiz",
                              due_at=_ts(qd), submitted=1, submitted_at=_ts(qd, 18, 0),
                              status="finished"))
            items.append(item(key=f"quizattempt:s{w}", kind="activity", course_id=103,
                              course="MA210", name=f"Weekly quiz {w // 2 + 1}",
                              modname="quiz", completed_at=_ts(qd, 18, 0)))
            gq = float(np.clip((0.45 if slump else 0.74) + rng.normal(0, 0.07), 0.1, 1.0))
            items.append(item(key=f"grade:q{w}", kind="grade", course_id=103, course="MA210",
                              name=f"Weekly quiz {w // 2 + 1}", modname="quiz",
                              grade=round(gq, 3), graded_at=_ts(qd, 18, 0)))

    # this week and next: something overdue, something due soon, a quiz
    overdue = today - timedelta(days=2)
    items.append(item(key="assign:up0", kind="assignment", course_id=104, course="HS120",
                      name="Reflective essay draft", modname="assign", due_at=_ts(overdue),
                      submitted=0, status="new"))
    for i, (cid, short, name, days) in enumerate((
            (101, "CS301", "Assignment 3: Graph algorithms", 2),
            (102, "CS305", "Mini project: ER diagram", 6),
            (103, "MA210", "Mid-term practice quiz", 9))):
        d = today + timedelta(days=days)
        items.append(item(key=f"{'quiz' if 'quiz' in name else 'assign'}:up{i + 1}",
                          kind="quiz" if "quiz" in name else "assignment",
                          course_id=cid, course=short, name=name,
                          modname="quiz" if "quiz" in name else "assign",
                          due_at=_ts(d), submitted=0, status="new"))

    return {
        "site_name": "Sample College Moodle (sample data)",
        "user_id": 0,
        "fullname": "Sample student",
        "courses": [{"id": cid, "name": short, "fullname": full,
                     "startdate": _ts(start, 0, 0), "enddate": None, "progress": None,
                     "url": None} for cid, short, full in COURSES],
        "items": items,
        "notes": ["This is SAMPLE data generated for demonstration. Connect a real "
                  "Moodle account to see your own."],
        "fetched_at": datetime.fromtimestamp(time.time(), UTC).isoformat(timespec="seconds"),
    }
