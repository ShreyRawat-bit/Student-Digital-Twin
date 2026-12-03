/* ============================================================
   StudyTwin  ·  Goals, tasks and Today

   Where a student plans and ticks things off. Two screens:

     Today   tasks due today, overdue and coming up; tick to complete;
             an optional ten-second check-in; this week's counts.
     Goals   create a goal (exam, assignment, skill, habit), optionally
             with a suggested plan; edit tasks; see effort-weighted
             progress.

   Same three rules as journal.js:
   1. Nothing is shown that was not recorded. A check-in field never
      filled is empty, not 0; a goal with no tasks has no percentage.
   2. No local fallback. A failed save says so and keeps what was typed.
   3. Raw stays raw. Ticks and check-ins are stored the same way for
      every student so a future pilot refit can use them (A-07). They do
      not move the twin's state today, and the screens say so.
   ============================================================ */
(function () {
  "use strict";

  let X = null;          // helpers from app.js: el, icon, go
  let PID = null;
  let root = null;
  let mode = "today";    // which screen is mounted
  let showNewGoal = false;
  let openAdd = null;    // goal_id whose add-task form is open
  let armedDelete = null;

  const el = (t, a, k) => X.el(t, a, k);
  const api = () => window.ST_Api.planner;
  const KINDS = [["exam", "Exam"], ["assignment", "Assignment"], ["skill", "Skill"],
                 ["habit", "Habit"]];
  const EFFORT = { 1: "S", 2: "M", 3: "L" };
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep",
                  "Oct", "Nov", "Dec"];

  /* String-first dates, as in journal.js: `new Date("2026-08-13")` is UTC
     midnight and renders as the 12th west of Greenwich. */
  function dayNum(iso) {
    const p = iso.split("-").map(Number);
    return Date.UTC(p[0], p[1] - 1, p[2]) / 86400000;
  }
  function shortDate(iso) {
    const p = iso.split("-").map(Number);
    return p[2] + " " + MONTHS[p[1] - 1];
  }
  function dueLabel(due, today) {
    if (!due) return "no date";
    const d = dayNum(due) - dayNum(today);
    if (d === 0) return "today";
    if (d === 1) return "tomorrow";
    if (d === -1) return "yesterday";
    if (d < 0) return -d + " days late";
    if (d < 7) return "in " + d + " days";
    return shortDate(due);
  }
  function errText(err) { return err && err.message ? err.message : String(err); }

  /* ---------------------------------------------- shared pieces ---- */

  function taskRow(t, today, opts) {
    const o = opts || {};
    const done = !!t.done_on;
    const box = el("button", { type: "button", class: "pl-box" + (done ? " on" : ""),
      "aria-pressed": String(done),
      "aria-label": (done ? "Reopen: " : "Mark done: ") + t.title });
    if (done) box.appendChild(X.icon("check", 14));
    box.addEventListener("click", () => act(() =>
      api().updateTask(PID, t.task_id, { done: !done })));

    const meta = [];
    if (o.goal && t.goal_title) meta.push(t.goal_title);
    meta.push(done ? "done " + dueLabel(t.done_on, today).replace(" late", " ago")
                   : dueLabel(t.due_date, today));
    const row = el("div", { class: "pl-task " + t.status }, [
      box,
      el("div", { class: "pl-task-b" }, [
        el("span", { class: "pl-task-t", text: t.title }),
        el("span", { class: "pl-task-m", text: meta.join(" · ") }),
      ]),
      el("span", { class: "pl-eff", title: "effort", text: EFFORT[t.effort] }),
    ]);
    if (o.removable) {
      const x = el("button", { type: "button", class: "pl-x", "aria-label": "Delete task",
        text: "×" });
      x.addEventListener("click", () => act(() => api().deleteTask(PID, t.task_id)));
      row.appendChild(x);
    }
    return row;
  }

  function seg(options, value, onPick, cls) {
    const wrap = el("div", { class: "seg wrap " + (cls || "") });
    options.forEach(([v, label]) => {
      const b = el("button", { type: "button", class: "seg-b", text: label,
        "aria-pressed": String(v === value) });
      b.addEventListener("click", () => {
        wrap.querySelectorAll(".seg-b").forEach((x) => x.setAttribute("aria-pressed", "false"));
        const again = b.dataset.on === "1";
        wrap.querySelectorAll(".seg-b").forEach((x) => { x.dataset.on = ""; });
        if (again && cls === "clearable") { onPick(null); return; }
        b.setAttribute("aria-pressed", "true");
        b.dataset.on = "1";
        onPick(v);
      });
      if (v === value) b.dataset.on = "1";
      wrap.appendChild(b);
    });
    return wrap;
  }

  function field(label, input, hint) {
    return el("div", { class: "jn-fld" }, [
      el("label", { class: "jn-lbl", text: label }), input,
      hint ? el("p", { class: "jn-hint", text: hint }) : null]);
  }

  function rawNote() {
    return el("div", { class: "note" }, [X.icon("info", 16), el("div", { html:
      "<b>How this feeds your twin.</b> Study minutes from check-ins count toward your " +
      "Live Twin once you have logged them in two different weeks. Ticks, focus and " +
      "stress are stored for you and do not move the twin." })]);
  }

  /** Run a write, then reload. A failure is shown, nothing is retried silently. */
  async function act(fn, errHost) {
    try {
      await fn();
      armedDelete = null;
      await reload();
    } catch (err) {
      const host = errHost || root.querySelector(".pl-err-top");
      if (host) { host.hidden = false; host.textContent = errText(err); }
    }
  }

  /* ================================================================
     TODAY
     ================================================================ */

  function renderToday(t) {
    const v = el("div", { class: "view pl" });
    v.appendChild(el("div", { class: "view-head" }, [
      el("div", {}, [
        el("h1", { class: "view-t", text: "Today" }),
        el("p", { class: "view-s", text: shortDate(t.today) +
          ". Tick what you finish. The check-in below is optional and takes ten seconds." }),
      ]),
      el("span", { class: "chip" }, [el("i", { class: "chip-dot" }),
        el("span", { text: "Raw input" })]),
    ]));
    v.appendChild(el("p", { class: "jn-err pl-err-top", hidden: "" }));

    const w = t.week;
    const strip = el("div", { class: "mstrip" });
    [["This week", w.due ? w.done_of_due + " / " + w.due : "—",
      w.due ? "due tasks done" : "nothing due this week"],
     ["On time", w.done_of_due ? w.on_time + " / " + w.done_of_due : "—",
      w.late ? w.late + " done late" : "of the ones done"],
     ["Study time", t.week_minutes ? Math.round(t.week_minutes / 6) / 10 + " h" : "—",
      t.week_activities_without_duration
        ? "+ " + t.week_activities_without_duration + " entries with no duration"
        : "logged this week"],
     ["Streak", String(t.streak_days), t.streak_days === 1 ? "day with a tick" : "days with a tick"],
    ].forEach((r) => strip.appendChild(el("div", { class: "mchip" }, [
      el("div", { class: "mchip-l" }, [el("span", { class: "mchip-lbl", text: r[0] }),
        el("span", { class: "mchip-val", text: r[1] }),
        el("span", { class: "mchip-sub", text: r[2] })])])));
    v.appendChild(strip);

    const nothing = !t.due_today.length && !t.overdue.length && !t.upcoming.length &&
      !t.done_today.length;
    if (nothing) {
      const go = el("button", { type: "button", class: "btn btn-primary",
        style: "margin-top:1rem" }, [el("span", { text: "Create a goal" }), X.icon("arrow", 16)]);
      go.addEventListener("click", () => X.go("twin/goals"));
      v.appendChild(el("section", { class: "panel" }, [
        el("p", { class: "empty-title", text: "Nothing planned for the next week" }),
        el("p", { class: "empty-why", text: "Tasks come from your goals. Create one, and " +
          "let the planner suggest a schedule you can edit." }), go]));
    }

    const list = (title, rows, sub) => {
      if (!rows.length) return;
      const sec = el("section", { class: "panel pl-list" });
      sec.appendChild(el("div", { class: "panel-h" }, [el("div", {}, [
        el("h2", { class: "panel-t", text: title + " (" + rows.length + ")" }),
        sub ? el("p", { class: "panel-s", text: sub }) : null])]));
      rows.forEach((r) => sec.appendChild(taskRow(r, t.today, { goal: true })));
      v.appendChild(sec);
    };
    list("Overdue", t.overdue, "Still open after their due date.");
    list("Due today", t.due_today);
    list("Coming up", t.upcoming, "Due in the next seven days.");
    list("Done today", t.done_today);

    v.appendChild(checkinPanel(t.checkin));
    v.appendChild(rawNote());
    return v;
  }

  function checkinPanel(c) {
    const sec = el("section", { class: "panel" });
    sec.appendChild(el("div", { class: "panel-h" }, [el("div", {}, [
      el("h2", { class: "panel-t", text: "Check-in" }),
      el("p", { class: "panel-s", text: "Optional. Anything you skip stays blank, " +
        "never zero. Saved into today's daily record." })])]));
    const draft = { focus: c.focus, stress: c.stress, study_minutes: c.study_minutes,
                    note: c.note };
    const mins = el("input", { class: "inp jn-num", type: "number", min: "1", max: "1440",
      placeholder: "e.g. 90", value: c.study_minutes == null ? "" : String(c.study_minutes) });
    const scale = [1, 2, 3, 4, 5].map((n) => [n, String(n)]);
    const note = el("textarea", { class: "inp ta", rows: "2",
      placeholder: "One line about today (optional)" });
    note.value = c.note || "";
    const err = el("p", { class: "jn-err", hidden: "" });
    const ok = el("p", { class: "jn-hint", hidden: "" });

    sec.appendChild(field("Study minutes today", mins));
    sec.appendChild(field("Focus (1 low, 5 high)",
      seg(scale, c.focus == null ? null : Math.round(c.focus),
          (v) => { draft.focus = v; }, "clearable"), "Click a selected value again to clear it."));
    sec.appendChild(field("Stress (1 low, 5 high)",
      seg(scale, c.stress == null ? null : Math.round(c.stress),
          (v) => { draft.stress = v; }, "clearable")));
    sec.appendChild(field("Note", note));

    const save = el("button", { type: "button", class: "btn btn-primary", text: "Save check-in" });
    save.addEventListener("click", async () => {
      err.hidden = true; ok.hidden = true;
      const m = mins.value.trim();
      const body = {
        focus: draft.focus, stress: draft.stress,
        study_minutes: m === "" ? null : Number(m),
        note: note.value.trim() || null,
      };
      save.disabled = true;
      try {
        await api().checkin(PID, body);
        ok.hidden = false; ok.textContent = "Saved.";
        await reload();
      } catch (e) {
        err.hidden = false; err.textContent = errText(e);
      } finally { save.disabled = false; }
    });
    sec.appendChild(el("div", { class: "jn-formacts" }, [save, ok, err]));
    return sec;
  }

  /* ================================================================
     GOALS
     ================================================================ */

  function renderGoals(goals, today) {
    const v = el("div", { class: "view pl" });
    const newBtn = el("button", { type: "button", class: "btn btn-primary" },
      [el("span", { text: showNewGoal ? "Close" : "New goal" })]);
    newBtn.addEventListener("click", () => { showNewGoal = !showNewGoal; draw(); });
    v.appendChild(el("div", { class: "view-head" }, [
      el("div", {}, [
        el("h1", { class: "view-t", text: "Goals" }),
        el("p", { class: "view-s", text: "What you are working toward, broken into tasks. " +
          "Progress is weighted by each task's effort." }),
      ]), newBtn]));
    v.appendChild(el("p", { class: "jn-err pl-err-top", hidden: "" }));

    if (showNewGoal || !goals.length) v.appendChild(newGoalForm(today));
    const active = goals.filter((g) => g.status === "active");
    const rest = goals.filter((g) => g.status !== "active");
    active.forEach((g) => v.appendChild(goalCard(g, today)));
    if (rest.length) {
      v.appendChild(el("h2", { class: "panel-t pl-sub", text: "Finished and archived" }));
      rest.forEach((g) => v.appendChild(goalCard(g, today)));
    }
    v.appendChild(rawNote());
    return v;
  }

  function newGoalForm(today) {
    const sec = el("section", { class: "panel" });
    sec.appendChild(el("div", { class: "panel-h" }, [el("div", {}, [
      el("h2", { class: "panel-t", text: "New goal" }),
      el("p", { class: "panel-s", text: "Give it a type and a deadline, and the planner " +
        "can suggest dated tasks. You can change every one of them." })])]));
    const d = { kind: "exam" };
    const title = el("input", { class: "inp", placeholder: "e.g. Pass the DBMS exam",
      maxlength: "200" });
    const deadline = el("input", { class: "inp jn-num", type: "date", min: today });
    const course = el("input", { class: "inp", placeholder: "Optional", maxlength: "120" });
    const suggest = el("input", { type: "checkbox", checked: "" });
    const dlHint = el("p", { class: "jn-hint" });
    const preview = el("div", { class: "pl-preview" });
    const err = el("p", { class: "jn-err", hidden: "" });
    const setHint = () => {
      dlHint.textContent = (d.kind === "exam" || d.kind === "assignment")
        ? "Required: the plan counts back from it."
        : "Optional. A skill plan without one runs six weeks; a habit, seven days.";
    };
    setHint();

    sec.appendChild(field("What is the goal?", title));
    sec.appendChild(field("Type", seg(KINDS, d.kind, (v) => { d.kind = v; setHint(); })));
    const dl = field("Deadline", deadline); dl.appendChild(dlHint);
    sec.appendChild(dl);
    sec.appendChild(field("Course", course));
    sec.appendChild(el("label", { class: "pl-check" }, [suggest,
      el("span", { text: "Suggest a plan (rule-based; edit it afterwards)" })]));

    const body = () => ({ title: title.value.trim(), kind: d.kind,
      deadline: deadline.value || null, course: course.value.trim() || null,
      suggest_plan: suggest.checked });

    const prev = el("button", { type: "button", class: "btn btn-ghost", text: "Preview plan" });
    prev.addEventListener("click", async () => {
      err.hidden = true; preview.innerHTML = "";
      const b = body();
      if (!b.title) { err.hidden = false; err.textContent = "Give the goal a title first."; return; }
      try {
        const p = await api().preview(b.kind, b.title, b.deadline);
        p.tasks.forEach((t) => preview.appendChild(el("div", { class: "pl-prev-r" }, [
          el("span", { class: "pl-prev-d", text: shortDate(t.due_date) }),
          el("span", { text: t.title }),
          el("span", { class: "pl-eff", text: EFFORT[t.effort] })])));
        preview.appendChild(el("p", { class: "jn-hint", text: p.note }));
      } catch (e) { err.hidden = false; err.textContent = errText(e); }
    });
    const create = el("button", { type: "button", class: "btn btn-primary", text: "Create goal" });
    create.addEventListener("click", async () => {
      err.hidden = true;
      const b = body();
      if (!b.title) { err.hidden = false; err.textContent = "Give the goal a title."; return; }
      create.disabled = true;
      try {
        await api().createGoal(PID, b);
        showNewGoal = false;
        await reload();
      } catch (e) {
        err.hidden = false; err.textContent = errText(e);
        create.disabled = false;
      }
    });
    sec.appendChild(el("div", { class: "jn-formacts" }, [create, prev, err]));
    sec.appendChild(preview);
    return sec;
  }

  function goalCard(g, today) {
    const p = g.progress;
    const sec = el("section", { class: "panel pl-goal" + (g.status !== "active" ? " dim" : "") });
    const when = g.deadline
      ? shortDate(g.deadline) + (g.days_left >= 0 ? " · " + g.days_left + " days left"
                                                  : " · deadline passed")
      : "no deadline";
    sec.appendChild(el("div", { class: "panel-h" }, [el("div", {}, [
      el("h2", { class: "panel-t", text: g.title }),
      el("p", { class: "panel-s", text: [KINDS.find((k) => k[0] === g.kind)[1],
        g.course, when, g.status !== "active" ? g.status : null].filter(Boolean).join(" · ") }),
    ])]));

    const bar = el("div", { class: "pl-bar" }, [el("i", {
      style: "width:" + (p.percent == null ? 0 : p.percent.toFixed(1)) + "%" })]);
    sec.appendChild(el("div", { class: "pl-prog" }, [
      el("span", { class: "pl-pct", text: p.percent == null ? "No tasks yet"
        : Math.round(p.percent) + "%" }),
      bar,
      el("span", { class: "pl-stats", text: [
        p.n_done + " of " + p.n_tasks + " tasks",
        p.overdue ? p.overdue + " overdue" : null,
        p.on_time_rate == null ? null : Math.round(p.on_time_rate * 100) + "% on time",
      ].filter(Boolean).join(" · ") }),
    ]));

    // By due date, undated last, so a task added by hand sits where it falls
    // in the schedule rather than at the bottom of the list.
    const list = el("div", { class: "pl-list" });
    [...g.tasks].sort((a, b) => (a.due_date || "9999").localeCompare(b.due_date || "9999")
      || a.seq - b.seq)
      .forEach((t) => list.appendChild(taskRow(t, today, { removable: true })));
    sec.appendChild(list);

    const err = el("p", { class: "jn-err", hidden: "" });
    const acts = el("div", { class: "jn-formacts" });
    if (g.status === "active") {
      const add = el("button", { type: "button", class: "btn btn-ghost",
        text: openAdd === g.goal_id ? "Cancel" : "Add task" });
      add.addEventListener("click", () => { openAdd = openAdd === g.goal_id ? null : g.goal_id; draw(); });
      acts.appendChild(add);
      if (!g.tasks.length) {
        const sg = el("button", { type: "button", class: "btn btn-ghost", text: "Suggest a plan" });
        sg.addEventListener("click", () => act(() => api().suggestInto(PID, g.goal_id), err));
        acts.appendChild(sg);
      }
      const fin = el("button", { type: "button", class: "btn btn-quiet", text: "Mark goal done" });
      fin.addEventListener("click", () => act(() =>
        api().updateGoal(PID, g.goal_id, { status: "done" }), err));
      acts.appendChild(fin);
    } else {
      const re = el("button", { type: "button", class: "btn btn-quiet", text: "Reopen" });
      re.addEventListener("click", () => act(() =>
        api().updateGoal(PID, g.goal_id, { status: "active" }), err));
      acts.appendChild(re);
    }
    const del = el("button", { type: "button", class: "btn btn-quiet",
      text: armedDelete === g.goal_id ? "Delete goal and its tasks: click again" : "Delete" });
    del.addEventListener("click", () => {
      if (armedDelete !== g.goal_id) { armedDelete = g.goal_id; draw(); return; }
      act(() => api().deleteGoal(PID, g.goal_id), err);
    });
    acts.appendChild(del);
    acts.appendChild(err);
    if (openAdd === g.goal_id) sec.appendChild(addTaskForm(g, today));
    sec.appendChild(acts);
    return sec;
  }

  function addTaskForm(g, today) {
    const wrap = el("div", { class: "pl-add" });
    const title = el("input", { class: "inp", placeholder: "Task", maxlength: "200" });
    const due = el("input", { class: "inp", type: "date" });
    if (g.deadline) due.max = g.deadline;
    let effort = 2;
    const err = el("p", { class: "jn-err", hidden: "" });
    const save = el("button", { type: "button", class: "btn btn-primary", text: "Add" });
    save.addEventListener("click", () => {
      if (!title.value.trim()) { err.hidden = false; err.textContent = "Give the task a title."; return; }
      openAdd = g.goal_id;
      act(() => api().addTask(PID, g.goal_id, { title: title.value.trim(),
        due_date: due.value || null, effort: effort }), err);
    });
    wrap.appendChild(title);
    wrap.appendChild(due);
    wrap.appendChild(seg([[1, "S"], [2, "M"], [3, "L"]], 2, (v) => { effort = v; }, "tiny"));
    wrap.appendChild(save);
    wrap.appendChild(err);
    setTimeout(() => title.focus(), 0);
    return wrap;
  }

  /* ================================================================
     LOADING
     ================================================================ */

  let cache = null;

  async function reload() {
    if (mode === "today") {
      cache = { today: await api().today(PID) };
    } else {
      const [goals, t] = await Promise.all([api().goals(PID), api().today(PID)]);
      cache = { goals: goals, todayIso: t.today };
    }
    draw();
  }

  function draw() {
    if (!root || !cache) return;
    const node = mode === "today" ? renderToday(cache.today)
                                  : renderGoals(cache.goals, cache.todayIso);
    root.innerHTML = "";
    root.appendChild(node);
  }

  function mount(ctx, which) {
    X = ctx;
    mode = which;
    root = el("div", {});
    root.appendChild(el("div", { class: "view" }, [
      el("p", { class: "jn-hint", text: "Loading…" })]));
    (async function () {
      try {
        PID = await window.ST_Journal.ensureProfile(ctx.local);
        await reload();
      } catch (err) {
        root.innerHTML = "";
        root.appendChild(el("div", { class: "view" }, [el("div", { class: "empty err" }, [
          el("p", { class: "empty-title", text: "Could not reach your record on the server" }),
          el("p", { class: "empty-why", text: errText(err) +
            " Start the API and reload; nothing is stored on this device instead." })])]));
      }
    })();
    return root;
  }

  window.ST_Planner = {
    today: (ctx) => mount(ctx, "today"),
    goals: (ctx) => mount(ctx, "goals"),
    reset: () => { PID = null; cache = null; showNewGoal = false; openAdd = null; },
  };
})();
