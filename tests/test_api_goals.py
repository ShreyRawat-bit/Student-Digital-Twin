"""Goal, task and Today routes: CRUD, server-stamped ticks, isolation, absence."""

from __future__ import annotations

import os
from datetime import date, timedelta

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from student_twin.store import migrate  # noqa: E402

TODAY = date.today()
D = lambda n: (TODAY + timedelta(days=n)).isoformat()  # noqa: E731


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("apig") / "goals.db"
    migrate(db_path)
    import student_twin.api.settings as st
    st.get_settings.cache_clear()
    os.environ["STUDYTWIN_DB"] = str(db_path)
    os.environ["STUDYTWIN_SERVE_WEB"] = "0"
    from student_twin.api.app import create_app

    with TestClient(create_app()) as c:
        yield c
    st.get_settings.cache_clear()


def new_profile(client, name="A"):
    r = client.post("/api/profiles", json={
        "display_name": name, "consent": True, "payload": {}, "term_start": None})
    assert r.status_code == 201, r.text
    return r.json()["profile_id"]


def new_goal(client, pid, **kw):
    body = {"title": "DBMS exam", "kind": "exam", "deadline": D(28), **kw}
    r = client.post(f"/api/profiles/{pid}/goals", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_goal_with_suggested_plan(client):
    pid = new_profile(client)
    g = new_goal(client, pid, suggest_plan=True)
    assert g["progress"]["n_tasks"] == len(g["tasks"]) > 3
    assert all(t["source"] == "suggested" for t in g["tasks"])
    assert g["progress"]["percent"] == 0.0
    assert g["days_left"] == 28
    assert g["model_input"] is False


def test_goal_without_tasks_reports_no_percent(client):
    pid = new_profile(client)
    g = new_goal(client, pid)
    assert g["tasks"] == [] and g["progress"]["percent"] is None


def test_exam_without_deadline_is_rejected(client):
    pid = new_profile(client)
    r = client.post(f"/api/profiles/{pid}/goals",
                    json={"title": "x", "kind": "exam"})
    assert r.status_code == 422


def test_unplannable_goal_is_rejected_whole(client):
    pid = new_profile(client)
    r = client.post(f"/api/profiles/{pid}/goals", json={
        "title": "late", "kind": "assignment", "deadline": D(-1), "suggest_plan": True})
    assert r.status_code == 422 and r.json()["detail"]["error"] == "cannot_plan"
    assert client.get(f"/api/profiles/{pid}/goals").json() == []


def test_ticking_is_stamped_by_the_server_and_moves_progress(client):
    pid = new_profile(client)
    g = new_goal(client, pid)
    t = client.post(f"/api/profiles/{pid}/goals/{g['goal_id']}/tasks",
                    json={"title": "Chapter 1", "due_date": D(1), "effort": 3}).json()
    client.post(f"/api/profiles/{pid}/goals/{g['goal_id']}/tasks",
                json={"title": "Chapter 2", "effort": 1})
    r = client.put(f"/api/profiles/{pid}/tasks/{t['task_id']}", json={"done": True})
    assert r.status_code == 200
    assert r.json()["done_on"] == TODAY.isoformat() and r.json()["status"] == "done"
    g2 = client.get(f"/api/profiles/{pid}/goals/{g['goal_id']}").json()
    assert g2["progress"]["percent"] == pytest.approx(75.0)
    assert g2["progress"]["on_time_rate"] == 1.0

    # a client cannot send its own completion date
    r = client.put(f"/api/profiles/{pid}/tasks/{t['task_id']}",
                   json={"done_on": "2000-01-01"})
    assert client.get(f"/api/profiles/{pid}/goals/{g['goal_id']}").json()[
        "tasks"][0]["done_on"] == TODAY.isoformat()

    r = client.put(f"/api/profiles/{pid}/tasks/{t['task_id']}", json={"done": False})
    assert r.json()["done_on"] is None


def test_another_profile_cannot_reach_a_goal_or_task(client):
    a, b = new_profile(client, "A"), new_profile(client, "B")
    g = new_goal(client, a, suggest_plan=True)
    task_id = g["tasks"][0]["task_id"]
    assert client.get(f"/api/profiles/{b}/goals/{g['goal_id']}").status_code == 404
    assert client.put(f"/api/profiles/{b}/tasks/{task_id}",
                      json={"done": True}).status_code == 404
    assert client.delete(f"/api/profiles/{b}/tasks/{task_id}").status_code == 404
    assert client.delete(f"/api/profiles/{b}/goals/{g['goal_id']}").status_code == 404
    assert client.get(f"/api/profiles/{a}/goals/{g['goal_id']}").json()[
        "tasks"][0]["done_on"] is None


def test_today_buckets_tasks_and_counts_the_week(client):
    pid = new_profile(client)
    g = new_goal(client, pid)
    gid = g["goal_id"]
    mk = lambda title, due: client.post(  # noqa: E731
        f"/api/profiles/{pid}/goals/{gid}/tasks", json={"title": title, "due_date": due}).json()
    due_now, late, soon = mk("now", D(0)), mk("late", D(-2)), mk("soon", D(3))
    mk("far", D(30))
    client.put(f"/api/profiles/{pid}/tasks/{due_now['task_id']}", json={"done": True})

    t = client.get(f"/api/profiles/{pid}/today").json()
    assert [x["title"] for x in t["done_today"]] == ["now"]
    assert [x["title"] for x in t["overdue"]] == ["late"]
    assert [x["title"] for x in t["upcoming"]] == ["soon"]
    assert t["due_today"] == []
    assert t["streak_days"] == 1
    assert t["week"]["completed"] == 1
    assert t["model_input"] is False
    assert all(x["goal_title"] == "DBMS exam" for x in t["overdue"])
    _ = (late, soon)


def test_archived_goals_leave_today(client):
    pid = new_profile(client)
    g = new_goal(client, pid)
    client.post(f"/api/profiles/{pid}/goals/{g['goal_id']}/tasks",
                json={"title": "x", "due_date": D(0)})
    client.put(f"/api/profiles/{pid}/goals/{g['goal_id']}", json={"status": "archived"})
    assert client.get(f"/api/profiles/{pid}/today").json()["due_today"] == []


def test_checkin_absent_until_entered_then_merged_into_the_day(client):
    pid = new_profile(client)
    c = client.get(f"/api/profiles/{pid}/today").json()["checkin"]
    assert c == {"focus": None, "stress": None, "study_minutes": None, "note": None}

    # a rating recorded elsewhere in the day must survive the check-in
    client.put(f"/api/profiles/{pid}/days/{TODAY.isoformat()}",
               json={"observations": {"sleep_hours": 7}, "reflections": {}})
    r = client.put(f"/api/profiles/{pid}/checkin",
                   json={"focus": 4, "study_minutes": 90, "note": "ok day"})
    assert r.status_code == 200
    assert r.json() == {"focus": 4.0, "stress": None, "study_minutes": 90, "note": "ok day"}
    day = client.get(f"/api/profiles/{pid}/days/{TODAY.isoformat()}").json()
    assert day["observations"] == {"sleep_hours": 7.0, "focus": 4.0}

    # a second save updates the study minutes rather than adding more
    client.put(f"/api/profiles/{pid}/checkin", json={"study_minutes": 30})
    t = client.get(f"/api/profiles/{pid}/today").json()
    assert t["checkin"]["study_minutes"] == 30 and t["checkin"]["focus"] == 4.0
    assert t["week_minutes"] == 30

    # null clears
    client.put(f"/api/profiles/{pid}/checkin", json={"focus": None, "study_minutes": None})
    c = client.get(f"/api/profiles/{pid}/today").json()["checkin"]
    assert c["focus"] is None and c["study_minutes"] is None and c["note"] == "ok day"


def test_deleting_a_profile_erases_its_goals_and_tasks(client):
    pid = new_profile(client)
    new_goal(client, pid, suggest_plan=True)
    assert client.delete(f"/api/profiles/{pid}").status_code == 204
    assert client.get(f"/api/profiles/{pid}/goals").status_code == 404


def test_plan_preview_does_not_write(client):
    r = client.get("/api/planner/suggest",
                   params={"kind": "assignment", "title": "Report", "deadline": D(10)})
    assert r.status_code == 200
    assert r.json()["tasks"][-1]["due_date"] == D(10)
