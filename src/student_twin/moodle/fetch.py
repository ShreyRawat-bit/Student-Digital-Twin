"""Pull one student's coursework out of Moodle into a flat list of items.

Every step is optional. Moodle sites differ in what they switch on
(activity completion, quizzes, the grade report), so a step that fails is
recorded in `notes` and the rest carry on. The live twin then declares the
matching channel unavailable rather than reading its absence as zero.

Item shape (one dict per row of `moodle_items`):

    key, kind, course_id, course, name, url, modname,
    due_at, submitted, submitted_at, status, grade, graded_at, completed_at
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any, Callable

from .client import MoodleClient, MoodleError

#: How far back to read. A term is ~16-20 weeks; half a year covers it.
HISTORY_DAYS = 200
#: Courses that ended longer ago than this are skipped.
ENDED_GRACE_DAYS = 60
MAX_COURSES = 25
MAX_WORKERS = 6

ITEM_FIELDS = ("key", "kind", "course_id", "course", "name", "url", "modname",
               "due_at", "submitted", "submitted_at", "status", "grade",
               "graded_at", "completed_at")


def item(**kw: Any) -> dict[str, Any]:
    out = {f: None for f in ITEM_FIELDS}
    out.update(kw)
    return out


def _course_name(c: dict[str, Any]) -> str:
    return str(c.get("shortname") or c.get("fullname") or f"Course {c.get('id')}")


def fetch_snapshot(client: MoodleClient, now: float | None = None) -> dict[str, Any]:
    """Everything the twin and the deadline radar need, in one pass."""
    now = float(now if now is not None else time.time())
    since = now - HISTORY_DAYS * 86400
    notes: list[str] = []
    items: list[dict[str, Any]] = []

    info = client.call("core_webservice_get_site_info")
    uid = int(info["userid"])
    enabled = {f.get("name") for f in info.get("functions") or [] if isinstance(f, dict)}

    def allowed(fn: str) -> bool:
        # An empty list means the site did not say; try and let it fail.
        return not enabled or fn in enabled

    courses_raw = client.call("core_enrol_get_users_courses", userid=uid) or []
    courses = []
    for c in courses_raw:
        end = int(c.get("enddate") or 0)
        if end and end < now - ENDED_GRACE_DAYS * 86400:
            continue
        courses.append({"id": int(c["id"]), "name": _course_name(c),
                        "fullname": str(c.get("fullname") or _course_name(c)),
                        "startdate": int(c.get("startdate") or 0) or None,
                        "enddate": end or None,
                        "progress": c.get("progress"),
                        "url": f"{client.site}/course/view.php?id={int(c['id'])}"})
    courses = courses[:MAX_COURSES]
    names = {c["id"]: c["name"] for c in courses}
    cids = list(names)
    if not cids:
        notes.append("No current courses were found on this account.")

    def guarded(label: str, fn: Callable[[], None], wsfunction: str) -> None:
        if not allowed(wsfunction):
            notes.append(f"{label}: this Moodle does not allow {wsfunction}.")
            return
        try:
            fn()
        except MoodleError as exc:
            notes.append(f"{label}: {exc}")
        except (KeyError, TypeError, ValueError) as exc:
            notes.append(f"{label}: unexpected answer from Moodle ({exc.__class__.__name__}).")

    pool = ThreadPoolExecutor(max_workers=MAX_WORKERS)
    try:
        # -- assignments + their submission status --------------------
        def assignments() -> None:
            res = client.call("mod_assign_get_assignments", courseids=cids)
            todo = []
            for c in res.get("courses") or []:
                for a in c.get("assignments") or []:
                    due = int(a.get("duedate") or 0) or None
                    if a.get("nosubmissions"):
                        continue
                    if due is not None and due < since:
                        continue
                    todo.append((int(c["id"]), a, due))

            def status(row: tuple[int, dict, int | None]) -> dict[str, Any]:
                cid, a, due = row
                sub_status, sub_at = None, None
                try:
                    st = client.call("mod_assign_get_submission_status", assignid=int(a["id"]))
                    sub = ((st.get("lastattempt") or {}).get("submission")
                           or (st.get("lastattempt") or {}).get("teamsubmission") or {})
                    sub_status = sub.get("status")
                    sub_at = int(sub.get("timemodified") or 0) or None
                except MoodleError:
                    pass
                submitted = None if sub_status is None else int(sub_status == "submitted")
                return item(key=f"assign:{a['id']}", kind="assignment", course_id=cid,
                            course=names.get(cid), name=str(a.get("name") or "Assignment"),
                            url=f"{client.site}/mod/assign/view.php?id={a.get('cmid')}",
                            modname="assign", due_at=due, submitted=submitted,
                            submitted_at=sub_at if submitted else None, status=sub_status)

            items.extend(pool.map(status, todo))

        guarded("Assignments", assignments, "mod_assign_get_assignments")

        # -- quizzes + attempts ----------------------------------------
        def quizzes() -> None:
            res = client.call("mod_quiz_get_quizzes_by_courses", courseids=cids)
            qs = [q for q in res.get("quizzes") or []]

            def attempts(q: dict[str, Any]) -> list[dict[str, Any]]:
                out = []
                close = int(q.get("timeclose") or 0) or None
                try:
                    at = client.call("mod_quiz_get_user_attempts", quizid=int(q["id"]),
                                     status="all", includepreviews=0)
                    finished = sorted(int(x.get("timefinish") or 0)
                                      for x in at.get("attempts") or []
                                      if x.get("state") == "finished" and x.get("timefinish"))
                except MoodleError:
                    finished = None
                cid = int(q.get("course"))
                for i, tf in enumerate(finished or []):
                    if tf >= since:
                        out.append(item(key=f"quizattempt:{q['id']}:{i}", kind="activity",
                                        course_id=cid, course=names.get(cid),
                                        name=str(q.get("name")), modname="quiz",
                                        completed_at=tf))
                if close is None or close >= since:
                    first = finished[0] if finished else None
                    out.append(item(key=f"quiz:{q['id']}", kind="quiz", course_id=cid,
                                    course=names.get(cid), name=str(q.get("name") or "Quiz"),
                                    url=f"{client.site}/mod/quiz/view.php?id={q.get('coursemodule')}",
                                    modname="quiz", due_at=close,
                                    submitted=None if finished is None else int(bool(finished)),
                                    submitted_at=first,
                                    status=None if finished is None else
                                    ("finished" if finished else "not attempted")))
                return out

            for rows in pool.map(attempts, qs):
                items.extend(rows)

        guarded("Quizzes", quizzes, "mod_quiz_get_quizzes_by_courses")

        # -- grades -----------------------------------------------------
        def grades() -> None:
            def one(cid: int) -> list[dict[str, Any]]:
                res = client.call("gradereport_user_get_grade_items", courseid=cid, userid=uid)
                out = []
                for ug in res.get("usergrades") or []:
                    for g in ug.get("gradeitems") or []:
                        if g.get("itemtype") not in ("mod", "manual"):
                            continue
                        raw = g.get("graderaw")
                        gmax, gmin = g.get("grademax"), g.get("grademin") or 0
                        if raw is None or gmax is None or float(gmax) <= float(gmin):
                            continue
                        when = int(g.get("gradedatesubmitted") or 0) or \
                            int(g.get("gradedategraded") or 0) or None
                        if when is not None and when < since:
                            continue
                        frac = (float(raw) - float(gmin)) / (float(gmax) - float(gmin))
                        out.append(item(key=f"grade:{cid}:{g.get('id')}", kind="grade",
                                        course_id=cid, course=names.get(cid),
                                        name=str(g.get("itemname") or "Grade"),
                                        modname=g.get("itemmodule"),
                                        grade=max(0.0, min(1.0, frac)), graded_at=when))
                return out

            for rows in pool.map(one, cids):
                items.extend(rows)

        guarded("Grades", grades, "gradereport_user_get_grade_items")

        # -- activity completion ---------------------------------------
        def completion() -> None:
            def one(cid: int) -> list[dict[str, Any]]:
                try:
                    res = client.call("core_completion_get_activities_completion_status",
                                      courseid=cid, userid=uid)
                except MoodleError:
                    return []          # completion off in this course: not an error
                out = []
                for s in res.get("statuses") or []:
                    tc = int(s.get("timecompleted") or 0)
                    mod = s.get("modname")
                    if not tc or tc < since or int(s.get("state") or 0) == 0:
                        continue
                    if mod in ("assign", "quiz"):
                        continue        # counted by their own channels
                    out.append(item(key=f"done:{s.get('cmid')}", kind="activity",
                                    course_id=cid, course=names.get(cid), modname=mod,
                                    completed_at=tc))
                return out

            got = 0
            for rows in pool.map(one, cids):
                items.extend(rows)
                got += len(rows)
            if not got:
                notes.append("Activity completion: no completed activities found - your "
                             "courses may not track completion, so platform activity is "
                             "not used.")

        guarded("Activity completion", completion,
                "core_completion_get_activities_completion_status")

        # -- other dated actions (workshops, lessons, ...) --------------
        def calendar() -> None:
            res = client.call("core_calendar_get_action_events_by_timesort",
                              timesortfrom=int(now - 14 * 86400), limitnum=50)
            have = {(i["modname"], i["name"], i["course_id"]) for i in items
                    if i["kind"] in ("assignment", "quiz")}
            for e in res.get("events") or []:
                mod = e.get("modulename")
                course = e.get("course") or {}
                cid = int(course.get("id") or 0) or None
                name = re.sub(r"\s+(is due|closes|opens)$", "", str(e.get("name") or ""))
                if mod in ("assign", "quiz"):
                    continue
                if (mod, name, cid) in have:
                    continue
                items.append(item(key=f"event:{e.get('id')}", kind="event", course_id=cid,
                                  course=names.get(cid) or course.get("shortname"),
                                  name=name or "Event", url=e.get("url"), modname=mod,
                                  due_at=int(e.get("timesort") or 0) or None))

        guarded("Calendar", calendar, "core_calendar_get_action_events_by_timesort")
    finally:
        pool.shutdown(wait=True)

    return {
        "site_name": info.get("sitename"),
        "user_id": uid,
        "fullname": info.get("fullname"),
        "courses": courses,
        "items": items,
        "notes": notes,
        "fetched_at": datetime.fromtimestamp(now, UTC).isoformat(timespec="seconds"),
    }
