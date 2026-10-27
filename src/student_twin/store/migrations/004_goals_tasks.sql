-- ============================================================
-- 004 - goals and tasks: what a student intends to do
-- ------------------------------------------------------------
-- Daily records (003) are what HAPPENED. Goals and tasks are what a
-- student PLANS, and ticking a task off is the moment the plan meets
-- what happened. That tick - when it was done, and whether it was by the
-- due date - is the most consistent behavioural signal the product can
-- collect from a real student, because every student records it the same
-- way. It is stored now so a future pilot refit has it (A-07); it is NOT
-- model input today.
--
-- Same three properties as 003, for the same reasons:
--   1. No run_id. Plans are raw input, independent of any model run.
--   2. Owned by a PROFILE and erased with it (ON DELETE CASCADE).
--   3. Absence is preserved: an unfinished task has done_on NULL, never
--      a placeholder date, and an unset course is NULL, never ''.
-- ============================================================

PRAGMA foreign_keys = ON;

CREATE TABLE goals (
    goal_id     TEXT PRIMARY KEY,                -- uuid4 hex
    profile_id  TEXT NOT NULL REFERENCES profiles(profile_id) ON DELETE CASCADE,
    title       TEXT NOT NULL,
    kind        TEXT NOT NULL,                   -- planner.vocab.GOAL_KINDS
    course      TEXT,                            -- NULL = not given
    deadline    TEXT,                            -- ISO date; NULL = open-ended (habits)
    status      TEXT NOT NULL DEFAULT 'active',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,

    CHECK (length(trim(title)) > 0),
    CHECK (kind IN ('exam', 'assignment', 'skill', 'habit')),
    CHECK (deadline IS NULL OR deadline IS strftime('%Y-%m-%d', deadline)),
    CHECK (status IN ('active', 'done', 'archived'))
);

CREATE INDEX ix_goals_profile ON goals (profile_id, status, deadline);

-- `profile_id` is carried on the task as well as reachable through its
-- goal. Every read is scoped by it, so "tasks due today for this student"
-- is one indexed scan, and a task id from another profile cannot be
-- resolved by a query that names this profile.
CREATE TABLE tasks (
    task_id     TEXT PRIMARY KEY,
    goal_id     TEXT NOT NULL REFERENCES goals(goal_id) ON DELETE CASCADE,
    profile_id  TEXT NOT NULL REFERENCES profiles(profile_id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    title       TEXT NOT NULL,
    due_date    TEXT,                            -- NULL = no date
    effort      INTEGER NOT NULL DEFAULT 2,      -- 1 small, 2 medium, 3 large
    done_on     TEXT,                            -- ISO date it was ticked; NULL = open
    source      TEXT NOT NULL DEFAULT 'student', -- 'suggested' = from a plan template
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,

    CHECK (length(trim(title)) > 0),
    CHECK (due_date IS NULL OR due_date IS strftime('%Y-%m-%d', due_date)),
    CHECK (done_on IS NULL OR done_on IS strftime('%Y-%m-%d', done_on)),
    CHECK (effort BETWEEN 1 AND 3),
    CHECK (seq >= 0),
    CHECK (source IN ('student', 'suggested'))
);

CREATE INDEX ix_tasks_goal ON tasks (goal_id, seq);
CREATE INDEX ix_tasks_profile_due ON tasks (profile_id, due_date);
CREATE INDEX ix_tasks_profile_done ON tasks (profile_id, done_on);
