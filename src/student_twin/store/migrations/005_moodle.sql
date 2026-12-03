-- ============================================================
-- 005 - Moodle connection: a student's real coursework
-- ------------------------------------------------------------
-- The first table in the database that holds data the student did not
-- type and the pipeline did not produce: it is pulled from the student's
-- own Moodle account with their own token. It feeds the live twin
-- (src/student_twin/moodle/twin.py) and the deadline radar.
--
-- Owned by a PROFILE and erased with it (ON DELETE CASCADE), like 003/004.
-- No run_id: the live twin reads a model run's fitted parameters, but the
-- student's data never becomes part of a run.
--
-- Security note: `token` is a Moodle web-service token stored in plain
-- text. It grants read access to the student's Moodle as that student.
-- Fine on a laptop or a pilot server you control; a public deployment
-- must encrypt it at rest. The password used to obtain it is never stored.
-- ============================================================

PRAGMA foreign_keys = ON;

CREATE TABLE moodle_links (
    profile_id         TEXT PRIMARY KEY REFERENCES profiles(profile_id) ON DELETE CASCADE,
    method             TEXT NOT NULL,           -- 'token' | 'ics' | 'sample'
    site_url           TEXT,                    -- NULL for 'sample'
    token              TEXT,                    -- 'token' method only
    ics_url            TEXT,                    -- 'ics' method only
    moodle_user_id     INTEGER,
    moodle_fullname    TEXT,
    site_name          TEXT,
    courses_json       TEXT NOT NULL DEFAULT '[]',
    notes_json         TEXT NOT NULL DEFAULT '[]',  -- what could not be fetched, and why
    connected_at       TEXT NOT NULL,
    last_sync_at       TEXT,
    last_sync_error    TEXT,
    import_to_planner  INTEGER NOT NULL DEFAULT 1,
    share_with_mentor  INTEGER NOT NULL DEFAULT 0,

    CHECK (method IN ('token', 'ics', 'sample')),
    CHECK (import_to_planner IN (0, 1)),
    CHECK (share_with_mentor IN (0, 1))
);

-- One row per thing fetched. `kind` decides which columns mean anything:
--   assignment / quiz / event  -> due_at, submitted, submitted_at
--   grade                      -> grade (fraction of max, 0..1), graded_at
--   activity                   -> modname, completed_at (one completion or
--                                 one finished quiz attempt)
-- Times are unix seconds, as Moodle reports them.
CREATE TABLE moodle_items (
    profile_id    TEXT NOT NULL REFERENCES profiles(profile_id) ON DELETE CASCADE,
    item_key      TEXT NOT NULL,
    kind          TEXT NOT NULL,
    course_id     INTEGER,
    course        TEXT,
    name          TEXT,
    url           TEXT,
    modname       TEXT,
    due_at        INTEGER,
    submitted     INTEGER,                      -- 1/0; NULL = unknown (calendar feed)
    submitted_at  INTEGER,
    status        TEXT,
    grade         REAL,
    graded_at     INTEGER,
    completed_at  INTEGER,

    PRIMARY KEY (profile_id, item_key),
    CHECK (kind IN ('assignment', 'quiz', 'event', 'grade', 'activity')),
    CHECK (submitted IS NULL OR submitted IN (0, 1)),
    CHECK (grade IS NULL OR (grade >= 0 AND grade <= 1))
);

CREATE INDEX ix_moodle_items_kind ON moodle_items (profile_id, kind, due_at);

-- Which planner goal a Moodle deadline became, so a re-sync updates that
-- goal instead of creating a second one. Deleting the goal frees the
-- deadline to be imported again only if the student asks; see routes.
CREATE TABLE moodle_goal_links (
    profile_id  TEXT NOT NULL REFERENCES profiles(profile_id) ON DELETE CASCADE,
    item_key    TEXT NOT NULL,
    goal_id     TEXT REFERENCES goals(goal_id) ON DELETE SET NULL,
    PRIMARY KEY (profile_id, item_key)
);
