"""Moodle connection, the live twin, planner import and the mentor view.

Moodle itself is replaced by an httpx MockTransport that answers with the
response shapes Moodle's web services document, so these tests exercise the
real client code without a network.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import date, datetime, timedelta

import httpx
import numpy as np
import pytest

from student_twin.moodle import client as mc
from student_twin.moodle.client import MoodleClient, MoodleError, normalise_site
from student_twin.moodle.fetch import fetch_snapshot, item
from student_twin.moodle.ics import parse_ics
from student_twin.moodle.sample import SLUMP, WEEKS, sample_snapshot
from student_twin.moodle.twin import (
    deadline_radar,
    params_from_json,
    run_live_twin,
    weekly_observations,
)

#: Parameters in the shape `model_runs.params_json` stores (values from an OULAD run).
PARAMS = {
    "n_dims": 2, "dim_names": ["engagement", "capability"],
    "alpha": [0.5567, 0.2279], "Q_diag": [0.162, 0.2195],
    "mu0": [-0.0379, -0.0192], "P0_diag": [1.0, 1.0],
    "setpoint_shrinkage": [1.656, 1.708], "between_var": [0.383, 0.285],
    "within_var": [0.635, 0.487], "context_covariates": ["assessment_due"],
    "count_params": {
        "content_view": {"intercept": 2.08, "loading": [1.49, 0.0], "phi": 0.69},
        "forum": {"intercept": 0.66, "loading": [1.92, 0.0], "phi": 1.07},
        "quiz_attempt": {"intercept": 0.18, "loading": [2.11, 0.0], "phi": 0.34},
        "resource": {"intercept": -0.48, "loading": [1.51, 0.0], "phi": 0.25}},
    "submit_params": {"intercept": -2.0, "weights": [1.06, -0.13]},
    "score_params": {"intercept": 2.64, "weights": [0.0, 3.05], "sigma": 1.54},
    "fitted_on": "oulad", "synthetic": False,
}


def ts(d: date, h: int = 12) -> int:
    return int(datetime(d.year, d.month, d.day, h).timestamp())


# ================================================================ client

def test_normalise_site_accepts_what_people_paste():
    assert normalise_site("moodle.college.edu/") == "https://moodle.college.edu"
    assert normalise_site("https://lms.x.ac.in/moodle/login/index.php") == \
        "https://lms.x.ac.in/moodle"
    assert normalise_site("http://10.0.0.5/my/") == "http://10.0.0.5"
    with pytest.raises(MoodleError):
        normalise_site("")


def test_flatten_matches_moodle_rest_format():
    out: dict[str, str] = {}
    mc._flatten("courseids", [3, 9], out)
    mc._flatten("options", {"a": True, "b": [1]}, out)
    assert out == {"courseids[0]": "3", "courseids[1]": "9", "options[a]": "1",
                   "options[b][0]": "1"}


def _fake_moodle(now: float):
    """A Moodle with two courses, two assignments, one quiz, grades, completion."""
    d0 = datetime.fromtimestamp(now).date()
    past, future = ts(d0 - timedelta(days=10)), ts(d0 + timedelta(days=5))

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/login/token.php"):
            form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
            if form.get("password") == "right":
                return httpx.Response(200, json={"token": "tok123"})
            return httpx.Response(200, json={"error": "Invalid login",
                                             "errorcode": "invalidlogin"})
        form = dict(httpx.QueryParams(req.content.decode()))
        if form.get("wstoken") != "tok123":
            return httpx.Response(200, json={"exception": "x", "errorcode": "invalidtoken",
                                             "message": "Invalid token"})
        fn = form["wsfunction"]
        if fn == "core_webservice_get_site_info":
            return httpx.Response(200, json={"userid": 42, "fullname": "Asha K",
                                             "sitename": "College LMS", "functions": []})
        if fn == "core_enrol_get_users_courses":
            return httpx.Response(200, json=[
                {"id": 1, "shortname": "CS301", "fullname": "DSA", "startdate": 0,
                 "enddate": 0},
                {"id": 2, "shortname": "OLD", "fullname": "Old", "startdate": 0,
                 "enddate": int(now - 400 * 86400)}])
        if fn == "mod_assign_get_assignments":
            assert form["courseids[0]"] == "1" and "courseids[1]" not in form
            return httpx.Response(200, json={"courses": [{"id": 1, "assignments": [
                {"id": 10, "cmid": 100, "name": "A1", "duedate": past},
                {"id": 11, "cmid": 101, "name": "A2", "duedate": future},
                {"id": 12, "cmid": 102, "name": "Offline", "duedate": past,
                 "nosubmissions": 1}]}]})
        if fn == "mod_assign_get_submission_status":
            st = "submitted" if form["assignid"] == "10" else "new"
            return httpx.Response(200, json={"lastattempt": {"submission": {
                "status": st, "timemodified": past - 3600}}})
        if fn == "mod_quiz_get_quizzes_by_courses":
            return httpx.Response(200, json={"quizzes": [
                {"id": 7, "course": 1, "coursemodule": 70, "name": "Q1", "timeclose": past}]})
        if fn == "mod_quiz_get_user_attempts":
            return httpx.Response(200, json={"attempts": [
                {"state": "finished", "timefinish": past - 7200}]})
        if fn == "gradereport_user_get_grade_items":
            return httpx.Response(200, json={"usergrades": [{"gradeitems": [
                {"id": 1, "itemtype": "mod", "itemname": "A1", "itemmodule": "assign",
                 "graderaw": 16, "grademin": 0, "grademax": 20, "gradedategraded": past},
                {"id": 2, "itemtype": "course", "graderaw": 80, "grademax": 100}]}]})
        if fn == "core_completion_get_activities_completion_status":
            return httpx.Response(200, json={"statuses": [
                {"cmid": 5, "modname": "page", "state": 1, "timecompleted": past},
                {"cmid": 6, "modname": "resource", "state": 1, "timecompleted": past},
                {"cmid": 8, "modname": "page", "state": 0, "timecompleted": 0}]})
        if fn == "core_calendar_get_action_events_by_timesort":
            return httpx.Response(200, json={"events": [
                {"id": 99, "name": "Peer review closes", "modulename": "workshop",
                 "timesort": future, "course": {"id": 1}, "url": "u"},
                {"id": 98, "name": "A2 is due", "modulename": "assign",
                 "timesort": future, "course": {"id": 1}}]})
        return httpx.Response(200, json={"exception": "x", "errorcode": "invalidrecord",
                                         "message": f"no {fn}"})

    return httpx.MockTransport(handler)


def test_get_token_and_bad_password():
    http = httpx.Client(transport=_fake_moodle(time.time()))
    assert mc.get_token("lms.example", "asha", "right", http=http) == "tok123"
    with pytest.raises(MoodleError) as e:
        mc.get_token("lms.example", "asha", "wrong", http=http)
    assert e.value.code == "invalidlogin" and "token" in e.value.hint


def test_moodle_exception_with_http_200_is_an_error():
    http = httpx.Client(transport=_fake_moodle(time.time()))
    with pytest.raises(MoodleError) as e:
        MoodleClient("lms.example", "bad", http=http).call("core_webservice_get_site_info")
    assert e.value.code == "invalidtoken"


def test_fetch_snapshot_normalises_everything():
    now = time.time()
    http = httpx.Client(transport=_fake_moodle(now))
    snap = fetch_snapshot(MoodleClient("lms.example", "tok123", http=http), now=now)
    assert snap["fullname"] == "Asha K" and [c["name"] for c in snap["courses"]] == ["CS301"]
    by = {i["key"]: i for i in snap["items"]}
    assert by["assign:10"]["submitted"] == 1 and by["assign:11"]["submitted"] == 0
    assert "assign:12" not in by                     # offline assignment skipped
    assert by["quiz:7"]["submitted"] == 1
    assert by["grade:1:1"]["grade"] == pytest.approx(0.8)
    assert not any(k.startswith("grade:1:2") for k in by)   # course total skipped
    assert {i["modname"] for i in snap["items"] if i["key"].startswith("done:")} == \
        {"page", "resource"}
    assert by["event:99"]["name"] == "Peer review"     # suffix stripped
    assert "event:98" not in by                       # assign events come from assignments


ICS = """BEGIN:VCALENDAR\r
BEGIN:VEVENT\r
UID:55@lms.example\r
SUMMARY:Lab report 2 is due\r
CATEGORIES:CS305\r
DTSTART:20261210T183000Z\r
DTEND:20261210T183000Z\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:56@lms.example\r
SUMMARY:Quiz 4 closes\r
DESCRIPTION:a long\r
  folded line\r
DTSTART;VALUE=DATE:20261212\r
END:VEVENT\r
END:VCALENDAR\r
"""


def test_parse_ics():
    items = parse_ics(ICS)
    assert [i["name"] for i in items] == ["Lab report 2", "Quiz 4"]
    assert items[0]["course"] == "CS305" and items[0]["kind"] == "event"
    assert items[1]["kind"] == "quiz" and items[0]["submitted"] is None
    assert items[0]["due_at"] == int(datetime(2026, 12, 10, 18, 30,
                                              tzinfo=__import__("datetime").UTC).timestamp())


# ============================================================ live twin

def test_current_week_is_not_modelled_and_absent_channels_are_absent():
    today = date(2026, 12, 3)                         # a Thursday
    mon = today - timedelta(days=3)
    items = [item(key="a", kind="activity", modname="page", completed_at=ts(mon)),
             item(key="b", kind="activity", modname="page",
                  completed_at=ts(mon - timedelta(days=7)))]
    grid = weekly_observations(items, today)
    assert len(grid["weeks"]) == 1                    # only last week; this week is open
    assert grid["weeks"][0]["counts"]["content_view"] == 1
    assert grid["weeks"][0]["study_minutes"] is None


def test_live_twin_on_sample_sees_the_slump():
    p = params_from_json(PARAMS)
    snap = sample_snapshot(date(2026, 12, 3))
    twin = run_live_twin(snap["items"], p, today=date(2026, 12, 3))
    assert twin["ready"] and len(twin["weeks"]) == WEEKS
    eng = np.array([w["state"]["engagement"]["mean"] for w in twin["weeks"]])
    slump = eng[list(SLUMP)].mean()
    before = eng[2:SLUMP[0]].mean()
    assert slump < before - 0.2
    avail = {c["name"]: c["available"] for c in twin["channels"]}
    assert avail["submission"] and avail["score"] and not avail["study"]
    fc = twin["forecast"]
    assert len(fc) == 4 and 0 < fc[0]["p_on_time"]["mean"] < 1
    q = fc[0]["state"]["engagement"]
    assert q["q05"] < q["q50"] < q["q95"]


def test_check_in_minutes_become_a_channel():
    p = params_from_json(PARAMS)
    today = date(2026, 12, 3)
    snap = sample_snapshot(today)
    mon = today - timedelta(days=today.weekday())
    study = {(mon - timedelta(weeks=k)).isoformat(): 300 for k in range(1, 6)}
    twin = run_live_twin(snap["items"], p, today=today, study_by_week=study)
    ch = {c["name"]: c for c in twin["channels"]}
    assert ch["study"]["available"] and ch["study"]["assumed_loading"]


def test_nothing_to_learn_from_says_so():
    twin = run_live_twin([], params_from_json(PARAMS), today=date(2026, 12, 3))
    assert twin["ready"] is False and "week" in twin["reason"]


def test_radar_buckets():
    now = time.time()
    items = [item(key="o", kind="assignment", name="late", due_at=int(now - 86400),
                  submitted=0),
             item(key="u", kind="assignment", name="soon", due_at=int(now + 86400),
                  submitted=0),
             item(key="d", kind="assignment", name="done", due_at=int(now + 86400),
                  submitted=1),
             item(key="x", kind="assignment", name="ancient", due_at=int(now - 40 * 86400),
                  submitted=0)]
    r = deadline_radar(items, now)
    assert [x["name"] for x in r["overdue"]] == ["late"]
    assert [x["name"] for x in r["upcoming"]] == ["soon"]
    assert [x["name"] for x in r["submitted_early"]] == ["done"]


# ================================================================== API

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from student_twin.store import migrate  # noqa: E402


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("moodle") / "m.db"
    migrate(db_path)
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO model_runs (run_id, created_at, dataset, synthetic, seed, model_version,"
        " inference_method, n_dims, dim_names, config_json, params_json)"
        " VALUES ('r1', '2026-10-27T00:00:00+00:00', 'oulad', 0, 1, 't', 'laplace_approximate',"
        " 2, '[\"engagement\",\"capability\"]', '{}', ?)", (json.dumps(PARAMS),))
    con.commit()
    con.close()
    import student_twin.api.settings as st
    st.get_settings.cache_clear()
    os.environ["STUDYTWIN_DB"] = str(db_path)
    os.environ["STUDYTWIN_SERVE_WEB"] = "0"
    os.environ.pop("STUDYTWIN_MENTOR_CODE", None)
    from student_twin.api.app import create_app

    with TestClient(create_app()) as c:
        yield c
    st.get_settings.cache_clear()


def new_profile(client, name="Asha"):
    r = client.post("/api/profiles", json={"display_name": name, "consent": True,
                                           "payload": {}, "term_start": None})
    assert r.status_code == 201, r.text
    return r.json()["profile_id"]


def test_sample_connect_end_to_end(client):
    pid = new_profile(client)
    assert client.get(f"/api/profiles/{pid}/moodle").json() == {"link": None}
    r = client.post(f"/api/profiles/{pid}/moodle/connect", json={"method": "sample"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sample"] and body["link"]["method"] == "sample"
    assert "token" not in body["link"]
    assert body["radar"]["overdue"] and body["radar"]["upcoming"]
    assert body["imported"]["created"] == 3           # the three future deadlines
    assert any(i["level"] == "alert" for i in body["insights"])

    goals = client.get(f"/api/profiles/{pid}/goals").json()
    assert len(goals) == 3 and all(g["tasks"] for g in goals)
    assert {g["kind"] for g in goals} == {"assignment", "exam"}

    # a second sync does not duplicate goals
    r = client.post(f"/api/profiles/{pid}/moodle/sync")
    assert r.json()["imported"]["created"] == 0
    assert len(client.get(f"/api/profiles/{pid}/goals").json()) == 3

    tw = client.get(f"/api/profiles/{pid}/moodle/twin").json()
    assert tw["ready"] and tw["model_run"] == "r1" and tw["sample"]


def test_deleted_goal_is_not_reimported(client):
    pid = new_profile(client)
    client.post(f"/api/profiles/{pid}/moodle/connect", json={"method": "sample"})
    g = client.get(f"/api/profiles/{pid}/goals").json()[0]
    assert client.delete(f"/api/profiles/{pid}/goals/{g['goal_id']}").status_code == 204
    client.post(f"/api/profiles/{pid}/moodle/sync")
    assert len(client.get(f"/api/profiles/{pid}/goals").json()) == 2


def test_bad_login_is_a_readable_422(client, monkeypatch):
    import student_twin.api.routes_moodle as rm

    def boom(*a, **k):
        raise MoodleError("Invalid login, please try again", "invalidlogin")

    monkeypatch.setattr(rm, "get_token", boom)
    pid = new_profile(client)
    r = client.post(f"/api/profiles/{pid}/moodle/connect", json={
        "method": "password", "site_url": "lms.example", "username": "a", "password": "b"})
    assert r.status_code == 422
    d = r.json()["detail"]
    assert d["error"] == "invalidlogin" and "token" in d["hint"]
    assert client.get(f"/api/profiles/{pid}/moodle").json() == {"link": None}


def test_mentor_sees_only_students_who_share(client):
    a, b = new_profile(client, "Shares"), new_profile(client, "Private")
    for pid in (a, b):
        client.post(f"/api/profiles/{pid}/moodle/connect", json={"method": "sample"})
    r = client.put(f"/api/profiles/{a}/moodle/settings", json={"share_with_mentor": True})
    assert r.json()["link"]["share_with_mentor"] is True
    assert client.get("/api/mentor/overview").status_code == 403
    assert client.get("/api/mentor/overview",
                      headers={"X-Mentor-Code": "wrong"}).status_code == 403
    ok = client.get("/api/mentor/overview", headers={"X-Mentor-Code": "mentor1234"}).json()
    names = [s["name"] for s in ok["students"]]
    assert "Shares" in names and "Private" not in names and ok["code_required"]
    row = next(s for s in ok["students"] if s["name"] == "Shares")
    assert row["overdue"] and row["engagement"] is not None and row["sample"]


def test_disconnect_and_profile_delete_erase_moodle_data(client):
    pid = new_profile(client)
    client.post(f"/api/profiles/{pid}/moodle/connect", json={"method": "sample"})
    assert client.delete(f"/api/profiles/{pid}/moodle").status_code == 204
    assert client.get(f"/api/profiles/{pid}/moodle").json() == {"link": None}
    client.post(f"/api/profiles/{pid}/moodle/connect", json={"method": "sample"})
    assert client.delete(f"/api/profiles/{pid}").status_code == 204
    import student_twin.api.settings as st
    con = sqlite3.connect(st.get_settings().database_path)
    n = con.execute("SELECT COUNT(*) FROM moodle_items WHERE profile_id = ?", (pid,)).fetchone()
    assert n[0] == 0
