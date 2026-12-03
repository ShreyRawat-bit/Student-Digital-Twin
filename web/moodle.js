/* ============================================================
   StudyTwin  ·  Moodle, Live Twin, Mentor

   Three screens over /api/profiles/{id}/moodle*:

     Moodle     connect an account (login, token, calendar link or
                sample data), then: what is overdue, what is due,
                how each course is going, what to look at first.
     Live Twin  the fitted model run on the student's own Moodle weeks:
                where they are against their own normal, why it moved,
                and four weeks of forecast with honest spread.
     Mentor     students who chose to share, most in need of a
                check-in first.

   Same rules as the planner: no local fallback, the server's own
   sentence on failure, and nothing drawn that was not returned.
   ============================================================ */
(function () {
  "use strict";

  let X = null;
  const el = (t, a, k) => X.el(t, a, k);
  const enc = encodeURIComponent;

  const API_BASE = (function () {
    const override = new URLSearchParams(location.search).get("api");
    if (override) return override.replace(/\/$/, "");
    if (location.port === "8777") return "http://127.0.0.1:8000";
    return "";
  })();

  /** Like ST_Api.send, but a Moodle sync is dozens of calls to someone
      else's server, so it gets 90 seconds rather than 6. */
  async function req(method, path, body, headers) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 90000);
    try {
      const h = Object.assign({ Accept: "application/json" }, headers || {});
      if (body !== undefined) h["Content-Type"] = "application/json";
      const res = await fetch(API_BASE + path, { method: method, signal: ctrl.signal,
        headers: h, body: body === undefined ? undefined : JSON.stringify(body) });
      if (res.status === 204) return null;
      const parsed = await res.json().catch(() => null);
      if (!res.ok) {
        const d = parsed && parsed.detail;
        let msg = "HTTP " + res.status;
        if (d && typeof d === "object" && !Array.isArray(d) && d.detail) {
          msg = d.detail + (d.hint ? " " + d.hint : "");
        } else if (Array.isArray(d)) {
          msg = d.map((x) => (x.loc || []).filter((p) => p !== "body").join(".") + ": " +
            x.msg).join("; ");
        } else if (typeof d === "string") msg = d;
        const err = new Error(msg);
        err.status = res.status; err.body = parsed;
        throw err;
      }
      return parsed;
    } catch (e) {
      if (e.name === "AbortError") throw new Error("Moodle took too long to answer. Try again.");
      if (e.status === undefined && !(e instanceof Error && e.body !== undefined) &&
          e.message && e.message.indexOf("Failed to fetch") >= 0) {
        throw new Error("Could not reach the StudyTwin server. Is it running?");
      }
      throw e;
    } finally { clearTimeout(timer); }
  }

  const P = (pid) => "/api/profiles/" + enc(pid) + "/moodle";
  const api = {
    overview: (pid) => req("GET", P(pid)),
    connect: (pid, body) => req("POST", P(pid) + "/connect", body),
    sync: (pid) => req("POST", P(pid) + "/sync"),
    twin: (pid) => req("GET", P(pid) + "/twin"),
    settings: (pid, body) => req("PUT", P(pid) + "/settings", body),
    disconnect: (pid) => req("DELETE", P(pid)),
    mentor: (code) => req("GET", "/api/mentor/overview", undefined,
      code ? { "X-Mentor-Code": code } : undefined),
  };

  /* ---------------------------------------------------- formatting ---- */
  const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct",
               "Nov", "Dec"];
  function when(ts) {
    const d = new Date(ts * 1000);
    const hh = String(d.getHours()).padStart(2, "0"), mm = String(d.getMinutes()).padStart(2, "0");
    return d.getDate() + " " + MON[d.getMonth()] + ", " + hh + ":" + mm;
  }
  function isoShort(iso) {
    const p = iso.split("-");
    return Number(p[2]) + " " + MON[Number(p[1]) - 1];
  }
  function left(hours) {
    if (hours < 0) {
      const d = Math.round(-hours / 24);
      return d <= 0 ? "overdue" : d + (d === 1 ? " day" : " days") + " overdue";
    }
    if (hours < 1) return "due within the hour";
    if (hours < 24) return "due in " + Math.round(hours) + " h";
    const d = Math.round(hours / 24);
    return "due in " + d + (d === 1 ? " day" : " days");
  }
  const pct = (x) => (x == null ? "—" : Math.round(x * 100) + "%");
  function ago(iso) {
    if (!iso) return "never";
    const m = Math.round((Date.now() - Date.parse(iso)) / 60000);
    if (m < 1) return "just now";
    if (m < 60) return m + " min ago";
    const h = Math.round(m / 60);
    if (h < 48) return h + " h ago";
    return Math.round(h / 24) + " days ago";
  }
  function errBox(title, err) {
    return el("div", { class: "empty err" }, [
      el("p", { class: "empty-title", text: title }),
      el("p", { class: "empty-why", text: err && err.message ? err.message : String(err) })]);
  }
  function head(title, sub, chip) {
    return el("div", { class: "view-head" }, [
      el("div", {}, [el("h1", { class: "view-t", text: title }),
        sub ? el("p", { class: "view-s", text: sub }) : null]),
      chip || null]);
  }
  function chip(text, cls) {
    return el("span", { class: "chip " + (cls || "") }, [el("i", { class: "chip-dot" }),
      el("span", { text: text })]);
  }
  function panel(title, sub, kids) {
    return el("section", { class: "panel" }, [
      el("div", { class: "panel-h" }, [el("div", {}, [
        el("h2", { class: "panel-t", text: title }),
        sub ? el("p", { class: "panel-s", text: sub }) : null])]),
      ...(kids || [])]);
  }
  function loading(text) {
    return el("div", { class: "view" }, [el("div", { class: "jn-load" }, [
      el("div", { class: "jn-load-bar" }, [el("i")]),
      el("p", { class: "jn-load-t", text: text || "Loading" })])]);
  }
  /** What the sidebar and header show. Merged, so the Moodle screen does not
      erase the week count the Live Twin wrote; null clears it on disconnect. */
  function remember(status) {
    try {
      if (status === null) { localStorage.removeItem("st.moodle.status"); return; }
      const prev = JSON.parse(localStorage.getItem("st.moodle.status") || "null") || {};
      localStorage.setItem("st.moodle.status", JSON.stringify(Object.assign(prev, status)));
    } catch (e) { /* */ }
  }

  /* ================================================================
     MOODLE SCREEN
     ================================================================ */
  let PID = null, root = null, data = null, tab = "password", busy = false;

  async function withPid(ctx) {
    if (!PID) PID = await window.ST_Journal.ensureProfile(ctx.local);
    return PID;
  }

  function mountMoodle(ctx) {
    X = ctx;
    root = el("div", {});
    root.appendChild(loading("Reading your Moodle connection"));
    (async function () {
      try {
        await withPid(ctx);
        data = await api.overview(PID);
        drawMoodle();
        // Refresh in the background when the last pull is old.
        const link = data.link;
        if (link && link.method !== "sample" && (!link.last_sync_at ||
            Date.now() - Date.parse(link.last_sync_at) > 6 * 3600 * 1000)) {
          doSync(true);
        }
      } catch (err) {
        root.innerHTML = "";
        root.appendChild(el("div", { class: "view" }, [errBox("Could not load", err)]));
      }
    })();
    return root;
  }

  function drawMoodle() {
    root.innerHTML = "";
    root.appendChild(data && data.link ? connectedView() : connectView());
  }

  async function doSync(quiet) {
    if (busy) return;
    busy = true;
    const btn = root.querySelector(".md-sync");
    if (btn) { btn.disabled = true; btn.textContent = "Syncing…"; }
    try {
      data = await api.sync(PID);
      const im = data.imported || {};
      data.flash = (im.created ? im.created + " new deadline" + (im.created > 1 ? "s" : "") +
        " added to your planner. " : "") + (im.closed ? im.closed + " goal" +
        (im.closed > 1 ? "s" : "") + " marked done because Moodle shows them submitted. " : "");
    } catch (err) {
      if (!quiet) data.flashErr = err.message;
    } finally {
      busy = false;
      drawMoodle();
    }
  }

  /* ---- not connected ---------------------------------------------- */
  function connectView() {
    const v = el("div", { class: "view md" });
    v.appendChild(head("Connect Moodle",
      "Your twin learns from your real coursework: deadlines, submissions, grades and " +
      "activity. It reads your account with your permission and never posts anything."));

    const tabs = [["password", "Moodle login"], ["token", "Paste a token"],
                  ["ics", "Calendar link"], ["sample", "Try sample data"]];
    const bar = el("div", { class: "seg wrap md-tabs" });
    tabs.forEach(([k, label]) => {
      const b = el("button", { type: "button", class: "seg-b",
        "aria-pressed": tab === k ? "true" : "false", text: label });
      b.addEventListener("click", () => { tab = k; drawMoodle(); });
      bar.appendChild(b);
    });
    v.appendChild(bar);

    const sec = el("section", { class: "panel md-form" });
    const err = el("p", { class: "jn-err", hidden: "" });
    const fld = (label, input, hint) => el("label", { class: "jn-fld" }, [
      el("span", { class: "jn-lbl", text: label }), input,
      hint ? el("span", { class: "jn-hint", html: hint }) : null]);
    const site = el("input", { class: "inp", placeholder: "e.g. lms.yourcollege.edu",
      autocomplete: "url" });
    try { site.value = localStorage.getItem("st.moodle.site") || ""; } catch (e) { /* */ }
    let body = null;

    if (tab === "password") {
      const user = el("input", { class: "inp", autocomplete: "username" });
      const pass = el("input", { class: "inp", type: "password",
        autocomplete: "current-password" });
      sec.appendChild(fld("Moodle address", site,
        "The address of your college Moodle, as it appears in the browser."));
      sec.appendChild(fld("Username", user));
      sec.appendChild(fld("Password", pass,
        "Sent once to <b>your Moodle only</b> to get an access token. The password is " +
        "never stored. If you sign in with Google or Microsoft, use <b>Paste a token</b>."));
      body = () => ({ method: "password", site_url: site.value, username: user.value,
                      password: pass.value });
    } else if (tab === "token") {
      const tok = el("input", { class: "inp", autocomplete: "off", spellcheck: "false" });
      sec.appendChild(fld("Moodle address", site));
      sec.appendChild(fld("Token", tok,
        "In Moodle: your avatar &rarr; <b>Preferences</b> &rarr; <b>Security keys</b>, copy " +
        "the key in the <b>Moodle mobile web service</b> row. If that row is missing, open " +
        "the Moodle app once, or use the calendar link."));
      body = () => ({ method: "token", site_url: site.value, token: tok.value });
    } else if (tab === "ics") {
      const url = el("input", { class: "inp", placeholder: "https://…/calendar/export_execute.php?…" });
      sec.appendChild(fld("Calendar URL", url,
        "Works on every Moodle. In Moodle: <b>Calendar</b> &rarr; <b>Import or export " +
        "calendars</b> &rarr; <b>Export calendar</b>, choose <i>All courses</i> and " +
        "<i>Recent and next 60 days</i>, then <b>Get calendar URL</b>. This gives deadlines " +
        "only, so the twin itself stays empty."));
      body = () => ({ method: "ics", ics_url: url.value });
    } else {
      sec.appendChild(el("p", { class: "panel-s", text:
        "Loads a made-up student with 14 weeks of history (a steady start, a three-week " +
        "slump, a recovery) and a few deadlines coming up. Everything is labelled as " +
        "sample data. Useful for a demo, or to see what the twin shows before connecting." }));
      body = () => ({ method: "sample" });
    }

    const go = el("button", { type: "button", class: "btn btn-primary",
      text: tab === "sample" ? "Load sample data" : "Connect" });
    go.addEventListener("click", async () => {
      err.hidden = true;
      go.disabled = true; go.textContent = "Connecting… this can take 20 seconds";
      try {
        const b = body();
        if (b.site_url) { try { localStorage.setItem("st.moodle.site", b.site_url); } catch (e) { /* */ } }
        data = await api.connect(PID, b);
        remember(null);
        const im = data.imported || {};
        data.flash = "Connected. " + (im.created ? im.created + " upcoming deadline" +
          (im.created > 1 ? "s" : "") + " added to your planner." : "");
        drawMoodle();
      } catch (e) {
        err.hidden = false; err.textContent = e.message;
        go.disabled = false; go.textContent = tab === "sample" ? "Load sample data" : "Connect";
      }
    });
    sec.appendChild(el("div", { class: "jn-formacts" }, [go, err]));
    v.appendChild(sec);

    v.appendChild(el("div", { class: "note" }, [X.icon("info", 16), el("div", { html:
      "<b>What is read:</b> your courses, assignment and quiz deadlines and whether you " +
      "submitted, your grades, and which activities you completed. <b>Stored:</b> on this " +
      "StudyTwin server only, deleted when you disconnect. Nothing is shared with a mentor " +
      "unless you switch that on." })]));
    return v;
  }

  /* ---- connected --------------------------------------------------- */
  function deadlineRow(r) {
    const overdue = r.hours_left < 0;
    const row = el("div", { class: "pl-task md-dl" + (overdue ? " overdue" : "") }, [
      el("div", { class: "pl-task-b" }, [
        el("span", { class: "pl-task-t", text: r.name }),
        el("span", { class: "pl-task-m", text: (r.course ? r.course + " · " : "") +
          when(r.due_at) + " · " + left(r.hours_left) })]),
      el("span", { class: "pl-eff", text: r.kind })]);
    if (r.url) {
      const a = el("a", { class: "btn btn-ghost md-open", href: r.url, target: "_blank",
        rel: "noopener", text: "Open" });
      row.appendChild(a);
    }
    return row;
  }

  function connectedView() {
    const d = data, link = d.link;
    remember({ site: link.site_name, sample: d.sample, synced: link.last_sync_at });
    const v = el("div", { class: "view md pl" });
    const sync = el("button", { type: "button", class: "btn btn-ghost md-sync",
      text: link.method === "sample" ? "Regenerate" : "Sync now" });
    sync.addEventListener("click", () => doSync(false));
    v.appendChild(el("div", { class: "view-head" }, [
      el("div", {}, [
        el("h1", { class: "view-t", text: link.site_name || "Moodle" }),
        el("p", { class: "view-s", text: (link.moodle_fullname ? link.moodle_fullname + " · " : "") +
          (link.method === "ics" ? "calendar link" : link.method === "sample" ? "sample data"
            : "connected") + " · synced " + ago(link.last_sync_at) })]),
      el("div", { class: "jn-actions" }, [d.sample ? chip("Sample data", "chip-synthetic")
        : chip("Your real data", "chip-observed"), sync])]));

    if (d.flash) v.appendChild(el("div", { class: "note md-flash" }, [X.icon("check", 16),
      el("div", { text: d.flash })]));
    if (d.flashErr || link.last_sync_error) v.appendChild(el("div", { class: "note warn" }, [
      X.icon("alert", 16), el("div", { text: "Last sync failed: " +
        (d.flashErr || link.last_sync_error) + " Showing the data from the sync before." })]));
    d.flash = null; d.flashErr = null;

    // first: what to look at
    if (d.insights && d.insights.length) {
      const list = el("div", { class: "md-ins" });
      d.insights.forEach((i) => list.appendChild(el("div", { class: "md-in " + i.level }, [
        X.icon(i.level === "info" ? "info" : "alert", 16), el("span", { text: i.text })])));
      v.appendChild(panel("Look at this first", null, [list]));
    }

    const rd = d.radar;
    const cols = el("div", { class: "md-cols" });
    const dl = (title, rows, empty, sub) => {
      const sec = panel(title + (rows.length ? " (" + rows.length + ")" : ""), sub);
      sec.classList.add("pl-list");
      if (!rows.length) sec.appendChild(el("p", { class: "panel-s", text: empty }));
      rows.forEach((r) => sec.appendChild(deadlineRow(r)));
      return sec;
    };
    cols.appendChild(dl("Overdue", rd.overdue, "Nothing overdue in the last two weeks.",
      "Past the due date and not submitted."));
    cols.appendChild(dl("Coming up", rd.upcoming, "Nothing due in the next three weeks.",
      link.import_to_planner ? "Next three weeks. Each one is also a goal in your planner."
        : "Next three weeks."));
    v.appendChild(cols);
    if (rd.submitted_early.length) {
      v.appendChild(dl("Already submitted", rd.submitted_early, "", "Due later, done early."));
    }

    // courses
    if (d.courses && d.courses.length) {
      const t = el("table", { class: "md-tab" });
      t.appendChild(el("thead", {}, [el("tr", {}, ["Course", "Average", "Recent trend",
        "Last activity", "Missed"].map((h) => el("th", { text: h })))]));
      const tb = el("tbody");
      d.courses.forEach((c) => {
        const tr = c.trend == null ? "—" : (c.trend >= 0 ? "▲ " : "▼ ") +
          Math.abs(Math.round(c.trend * 100)) + " pts";
        const name = c.url ? el("a", { href: c.url, target: "_blank", rel: "noopener",
          text: c.name }) : el("span", { text: c.name });
        tb.appendChild(el("tr", {}, [
          el("td", {}, [name, c.fullname && c.fullname !== c.name
            ? el("span", { class: "md-sub", text: c.fullname }) : null]),
          el("td", { class: "num", text: c.n_grades ? pct(c.average) + " (" + c.n_grades + ")" : "—" }),
          el("td", { class: "num " + (c.trend == null ? "" : c.trend <= -0.08 ? "down" :
            c.trend >= 0.08 ? "up" : ""), text: tr }),
          el("td", { class: "num", text: c.days_since_activity == null ? "—" :
            c.days_since_activity < 1 ? "today" : Math.round(c.days_since_activity) + " days ago" }),
          el("td", { class: "num " + (c.missed ? "down" : ""), text: String(c.missed) })]));
      });
      t.appendChild(tb);
      v.appendChild(panel("Courses", "Averages are the share of marks you got. Trend compares " +
        "your last three grades with the ones before.", [el("div", { class: "md-scroll" }, [t])]));
    }

    if (link.method !== "ics") {
      const toTwin = el("button", { type: "button", class: "btn btn-primary" },
        [el("span", { text: "Open your Live Twin" }), X.icon("arrow", 16)]);
      toTwin.addEventListener("click", () => X.go("twin"));
      v.appendChild(panel("Your Live Twin is up to date",
        "Built from these weeks of coursework, measured against your own normal.", [toTwin]));
    }

    // settings
    const toggle = (key, label, hint) => {
      const box = el("input", { type: "checkbox" });
      box.checked = !!link[key];
      box.addEventListener("change", async () => {
        box.disabled = true;
        try {
          const r = await api.settings(PID, { [key]: box.checked });
          data.link = Object.assign(data.link, r.link);
        } catch (e) { box.checked = !box.checked; alert(e.message); }
        finally { box.disabled = false; }
      });
      return el("label", { class: "pl-check" }, [box, el("span", {}, [
        el("span", { text: label }), el("span", { class: "md-sub", text: hint })])]);
    };
    const dis = el("button", { type: "button", class: "btn btn-ghost md-danger",
      text: "Disconnect and delete Moodle data" });
    let armed = false;
    dis.addEventListener("click", async () => {
      if (!armed) { armed = true; dis.textContent = "Click again to confirm"; return; }
      dis.disabled = true;
      try { await api.disconnect(PID); data = { link: null }; remember(null); drawMoodle(); }
      catch (e) { alert(e.message); dis.disabled = false; }
    });
    const notes = (link.notes || []).map((n) => el("li", { text: n }));
    v.appendChild(panel("Settings and privacy", null, [
      toggle("import_to_planner", "Add Moodle deadlines to my planner",
        "New deadlines become goals with a suggested plan. Goals you delete stay deleted."),
      toggle("share_with_mentor", "Share a summary with my mentor",
        "Your mentor sees overdue work, grade trends and your twin's weekly status. " +
        "Not your password, token, notes or check-ins."),
      notes.length ? el("div", { class: "md-notes" }, [
        el("p", { class: "panel-s", text: "What could not be read from this Moodle:" }),
        el("ul", {}, notes)]) : null,
      el("div", { class: "jn-formacts" }, [dis])]));
    return v;
  }

  /* ================================================================
     LIVE TWIN
     ================================================================ */
  /* An explained chart: one dimension, against the student's own usual
     range, with a written summary, a legend, and a week inspector that
     hover, tap and the arrow keys all drive. Nothing here is computed that
     the API did not send, except re-expressing its numbers in words. */
  const USUAL_BAND = 0.4;   // |deviation| below this = "around your usual" (twin.py)
  const SLIGHT = 0.25;      // twin.py STREAK_LEVEL: "a little below/above" inside that band

  function statusOf(dev) {
    if (dev <= -1) return "well below your usual";
    if (dev <= -USUAL_BAND) return "below your usual";
    if (dev >= 1) return "well above your usual";
    if (dev >= USUAL_BAND) return "above your usual";
    return "around your usual";
  }
  const toneOf = (dev) => (dev <= -USUAL_BAND ? "lo" : dev >= USUAL_BAND ? "hi"
    : dev <= -SLIGHT ? "slo" : dev >= SLIGHT ? "shi" : "mid");
  function labelOf(dev) {
    if (dev <= -USUAL_BAND || dev >= USUAL_BAND) return statusOf(dev);
    if (dev <= -SLIGHT) return "a little below your usual";
    if (dev >= SLIGHT) return "a little above your usual";
    return "around your usual";
  }

  const DIM_TEXT = {
    engagement: {
      q: "How active have you been, compared with your normal?",
      from: "Built from the pages, files, forum posts and quizzes you complete on Moodle, " +
        "whether you hand work in on time, and study time you log on the Today screen.",
    },
    capability: {
      q: "How are your grades going, compared with your normal?",
      from: "Built mainly from your grades, and a little from on-time submission. It only " +
        "moves when a grade arrives; between grades it drifts slowly back to your normal " +
        "and the twin becomes less sure.",
    },
  };

  function dateRange(a, b) {
    return a === b ? "the week of " + isoShort(a) : isoShort(a) + " to " + isoShort(b);
  }

  function storyFor(tw, dim) {
    const W = tw.weeks, devs = W.map((w) => w.state[dim].deviation);
    const lo = devs.filter((d) => d <= -SLIGHT).length;
    const hi = devs.filter((d) => d >= SLIGHT).length;
    const mid = devs.length - lo - hi;
    const parts = ["Across your last " + W.length + " weeks you were around your usual in " +
      mid + ", below it (even a little) in " + lo + " and above it in " + hi + "."];
    // stretches below usual
    const runs = [];
    let s = -1;
    devs.concat([0]).forEach((d, i) => {
      if (d <= -SLIGHT && i < devs.length) { if (s < 0) s = i; }
      else if (s >= 0) { runs.push([s, i - 1]); s = -1; }
    });
    if (runs.length) {
      parts.push((runs.length === 1 ? "The low stretch was " : "The low stretches were ") +
        runs.slice(-3).map(([a, b]) => dateRange(W[a].start, W[b].start)).join(", ") + ".");
    }
    const last = devs[devs.length - 1];
    parts.push("Last week you were " + labelOf(last) + ".");
    const fc = tw.forecast || [];
    if (fc.length) {
      const end = (fc[fc.length - 1].state[dim].q50 - tw.baseline[dim]) / tw.within_sd[dim];
      parts.push(Math.abs(end) < Math.abs(last) - 0.1
        ? "If the coming weeks go like your recent ones, the twin expects you to drift back " +
          "toward your normal."
        : "If the coming weeks go like your recent ones, the twin expects you to stay about " +
          "where you are.");
    }
    return parts.join(" ");
  }

  function legend() {
    const sw = (cls, svgKids, text) => el("span", { class: "md-leg-i" }, [
      (() => { const g = X.s("svg", { viewBox: "0 0 26 12", width: 26, height: 12,
        class: "md-leg-s " + cls, "aria-hidden": "true" }); svgKids.forEach((k) => g.appendChild(k)); return g; })(),
      el("span", { text: text })]);
    return el("div", { class: "md-leg" }, [
      sw("", [X.s("line", { x1: 1, x2: 25, y1: 6, y2: 6, class: "md-line" }),
        X.s("circle", { cx: 13, cy: 6, r: 3.5, class: "md-dot mid" })], "You, each week"),
      sw("", [X.s("rect", { x: 0, y: 1, width: 26, height: 10, rx: 2, class: "md-band" })],
        "How sure the twin is (wider = less sure)"),
      sw("", [X.s("rect", { x: 0, y: 1, width: 26, height: 10, rx: 2, class: "md-usual" }),
        X.s("line", { x1: 0, x2: 26, y1: 6, y2: 6, class: "md-base" })], "Your usual range"),
      sw("", [X.s("rect", { x: 0, y: 1, width: 26, height: 10, rx: 2, class: "md-fband" }),
        X.s("line", { x1: 0, x2: 26, y1: 6, y2: 6, class: "md-fline" })],
        "Next 4 weeks: the twin's guess"),
      el("span", { class: "md-leg-i" }, [el("i", { class: "md-pip lo" }), el("span", { text: "below usual" }),
        el("i", { class: "md-pip slo" }), el("span", { text: "a little below" }),
        el("i", { class: "md-pip mid" }), el("span", { text: "around" }),
        el("i", { class: "md-pip hi" }), el("span", { text: "above" })]),
    ]);
  }

  function sureness(sd, wsd) {
    const r = sd / (wsd || 1);
    return r < 0.5 ? "The twin is fairly sure about this week (narrow band)."
      : r < 0.9 ? "The twin is somewhat sure about this week."
        : "The twin is not very sure about this week (wide band): there was little evidence.";
  }

  function weekDetail(tw, dim, i) {
    const W = tw.weeks, fc = tw.forecast || [];
    const box = el("div", { class: "md-insp" });
    if (i < W.length) {
      const w = W[i], st = w.state[dim];
      box.appendChild(el("div", { class: "md-insp-h" }, [
        el("b", { text: "Week of " + isoShort(w.start) }),
        el("span", { class: "md-pill " + toneOf(st.deviation), text: labelOf(st.deviation) })]));
      const drv = (w.drivers || []).map((d) => ({ d, e: (d.effect || {})[dim] || 0 }))
        .filter((x) => Math.abs(x.e) >= 0.02).sort((a, b) => Math.abs(b.e) - Math.abs(a.e)).slice(0, 3);
      if (drv.length) {
        box.appendChild(el("p", { class: "md-insp-k", text: "What moved it:" }));
        drv.forEach(({ d, e }) => box.appendChild(el("div", { class: "md-drv " + (e > 0 ? "up" : "down") }, [
          el("span", { class: "md-arr", text: e > 0 ? "▲" : "▼" }),
          el("span", { text: d.observed + (e > 0 ? ", which pushed it up" : ", which pulled it down") })])));
      } else {
        box.appendChild(el("p", { class: "md-sub", text: "Nothing unusual this week, so the " +
          "twin drifted toward your normal." }));
      }
      const missed = ((w.observed || {}).deadlines || []).filter((x) => !x.on_time);
      if (missed.length) box.appendChild(el("p", { class: "md-sub md-missed", text: "Missed or late: " +
        missed.map((x) => x.name + (x.course ? " (" + x.course + ")" : "")).join(", ") }));
      box.appendChild(el("p", { class: "md-sub", text: sureness(st.sd, tw.within_sd[dim]) }));
    } else {
      const f = fc[i - W.length], q = f.state[dim];
      const dv = (v) => (v - tw.baseline[dim]) / tw.within_sd[dim];
      box.appendChild(el("div", { class: "md-insp-h" }, [
        el("b", { text: "Week of " + isoShort(f.start) + " (not happened yet)" }),
        el("span", { class: "md-pill fc", text: "twin's guess" })]));
      box.appendChild(el("p", { class: "md-insp-t", text: "Middle guess: " + statusOf(dv(q.q50)) +
        ". The twin played out 400 possible futures; 9 in 10 of them land inside the purple " +
        "band, from " + statusOf(dv(q.q05)).replace(" your usual", "") + " to " +
        statusOf(dv(q.q95)).replace(" your usual", "") + " your usual." }));
      if (f.p_on_time && dim === tw.dim_names[0]) box.appendChild(el("p", { class: "md-sub",
        text: "Chance of handing a deadline in on time that week: about " + pct(f.p_on_time.mean) +
          " (between " + pct(f.p_on_time.q05) + " and " + pct(f.p_on_time.q95) + ")." }));
      box.appendChild(el("p", { class: "md-sub", text: "This assumes the coming weeks go like " +
        "your recent ones. It is a guess from patterns, not a promise, and what you do changes it." }));
    }
    return box;
  }

  function chart(tw, dim, opts) {
    const W = 760, H = opts.h || 250, L = 92, R = 10, T = 22, B = 30;
    const weeks = tw.weeks, fc = tw.forecast || [];
    const nObs = weeks.length, n = nObs + fc.length;
    const xs = (i) => L + 8 + (n <= 1 ? 0 : (i / (n - 1)) * (W - L - R - 16));
    const base = tw.baseline[dim], wsd = tw.within_sd[dim] || 1;
    const uHi = base + USUAL_BAND * wsd, uLo = base - USUAL_BAND * wsd;
    let lo = uLo, hi = uHi;
    weeks.forEach((w) => { const s = w.state[dim];
      lo = Math.min(lo, s.mean - 1.96 * s.sd); hi = Math.max(hi, s.mean + 1.96 * s.sd); });
    fc.forEach((f) => { lo = Math.min(lo, f.state[dim].q05); hi = Math.max(hi, f.state[dim].q95); });
    const pad = (hi - lo) * 0.06 || 0.5; lo -= pad; hi += pad;
    const ys = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
    const svg = X.s("svg", { viewBox: "0 0 " + W + " " + H, class: "md-chart",
      role: "img", "aria-label": opts.label });
    const txt = (x, y, s, cls, anchor) => { const t = X.s("text", { x, y, class: "md-ax " + (cls || ""),
      "text-anchor": anchor || "start" }); t.textContent = s; svg.appendChild(t); return t; };
    const half = n > 1 ? (xs(1) - xs(0)) / 2 : 20;

    // forecast region background
    if (fc.length) {
      const x0 = xs(nObs - 1) + half;
      svg.appendChild(X.s("rect", { x: x0, y: T - 16, width: W - R - x0, height: H - B - T + 16,
        class: "md-fzone" }));
      txt(x0 + 6, T - 5, "NEXT 4 WEEKS (GUESS)", "md-fz-t");
      txt(x0 - 6, T - 5, "NOW", "md-now-t", "end");
    }
    // usual range + zone words
    svg.appendChild(X.s("rect", { x: L, y: ys(uHi), width: W - L - R, height: ys(uLo) - ys(uHi),
      class: "md-usual" }));
    svg.appendChild(X.s("line", { x1: L, x2: W - R, y1: ys(base), y2: ys(base), class: "md-base" }));
    const yTop = Math.min(ys(uHi) - 6, (T + ys(uHi)) / 2 + 4);
    const yBot = Math.max(ys(uLo) + 14, (ys(uLo) + H - B) / 2 + 4);
    txt(L - 8, yTop, "▲ above usual", "md-zone", "end");
    txt(L - 8, ys(base) + 4, "your usual", "md-base-t", "end");
    txt(L - 8, yBot, "▼ below usual", "md-zone", "end");

    // observed uncertainty band + line
    const up = weeks.map((w, i) => xs(i) + "," + ys(w.state[dim].mean + 1.96 * w.state[dim].sd));
    const dn = weeks.map((w, i) => xs(i) + "," + ys(w.state[dim].mean - 1.96 * w.state[dim].sd)).reverse();
    svg.appendChild(X.s("polygon", { points: up.concat(dn).join(" "), class: "md-band" }));
    if (fc.length) {
      const k0 = nObs - 1, last = weeks[k0].state[dim];
      const fu = [xs(k0) + "," + ys(last.mean + 1.96 * last.sd)].concat(
        fc.map((f, j) => xs(k0 + 1 + j) + "," + ys(f.state[dim].q95)));
      const fd = [xs(k0) + "," + ys(last.mean - 1.96 * last.sd)].concat(
        fc.map((f, j) => xs(k0 + 1 + j) + "," + ys(f.state[dim].q05))).reverse();
      svg.appendChild(X.s("polygon", { points: fu.concat(fd).join(" "), class: "md-fband" }));
      svg.appendChild(X.s("polyline", { class: "md-fline", points: [xs(k0) + "," + ys(last.mean)]
        .concat(fc.map((f, j) => xs(k0 + 1 + j) + "," + ys(f.state[dim].q50))).join(" ") }));
    }
    svg.appendChild(X.s("polyline", { class: "md-line",
      points: weeks.map((w, i) => xs(i) + "," + ys(w.state[dim].mean)).join(" ") }));

    // crosshair (moved by the inspector)
    const cross = X.s("line", { x1: 0, x2: 0, y1: T - 16, y2: H - B, class: "md-cross" });
    svg.appendChild(cross);
    const dots = weeks.map((w, i) => {
      const s = w.state[dim];
      const c = X.s("circle", { cx: xs(i), cy: ys(s.mean), r: 4.5, class: "md-dot " + toneOf(s.deviation) });
      svg.appendChild(c);
      return c;
    });
    fc.forEach((f, j) => dots.push((() => { const c = X.s("circle", { cx: xs(nObs + j),
      cy: ys(f.state[dim].q50), r: 3.5, class: "md-dot fc" }); svg.appendChild(c); return c; })()));

    // x labels: thinned so they never collide
    const step = Math.max(1, Math.ceil(n / 8));
    for (let i = 0; i < n; i++) {
      if (i % step && i !== nObs - 1) continue;
      if (i !== nObs - 1 && Math.abs(i - (nObs - 1)) < step && i < n) continue;
      const iso = i < nObs ? weeks[i].start : fc[i - nObs].start;
      txt(xs(i), H - 10, isoShort(iso), i === nObs - 1 ? "md-ax-now" : "", "middle");
    }

    // hit targets: one column per week, wider than the mark
    const hits = [];
    for (let i = 0; i < n; i++) {
      const r = X.s("rect", { x: xs(i) - half, y: T - 16, width: half * 2, height: H - B - T + 16,
        class: "md-hit" });
      svg.appendChild(r);
      hits.push(r);
    }
    return { svg, hits, dots, cross, xs, n };
  }

  function explainedChart(tw, dim) {
    const txt = DIM_TEXT[dim] || { q: dim, from: "" };
    const wrap = el("div", { class: "md-ec" });
    wrap.appendChild(el("p", { class: "md-story", text: storyFor(tw, dim) }));
    wrap.appendChild(legend());
    const c = chart(tw, dim, { label: txt.q, h: dim === tw.dim_names[0] ? 260 : 220 });
    const frame = el("div", { class: "md-cframe", tabindex: "0", "aria-label": txt.q +
      " Use the left and right arrow keys to move between weeks." }, [c.svg]);
    wrap.appendChild(frame);
    const insp = el("div", { class: "md-insp-host", "aria-live": "polite" });
    wrap.appendChild(insp);
    wrap.appendChild(el("p", { class: "md-hint", text: "Point at or tap any week in the chart to " +
      "see what moved it. Arrow keys work too." }));
    let cur = -1;
    function pick(i) {
      if (i === cur || i < 0 || i >= c.n) return;
      cur = i;
      c.cross.setAttribute("x1", c.xs(i)); c.cross.setAttribute("x2", c.xs(i));
      c.dots.forEach((d, k) => d.classList.toggle("sel", k === i));
      insp.innerHTML = "";
      insp.appendChild(weekDetail(tw, dim, i));
    }
    c.hits.forEach((h, i) => {
      h.addEventListener("mouseenter", () => pick(i));
      h.addEventListener("click", () => pick(i));
    });
    frame.addEventListener("keydown", (e) => {
      if (e.key === "ArrowLeft") { pick(Math.max(0, cur - 1)); e.preventDefault(); }
      if (e.key === "ArrowRight") { pick(Math.min(c.n - 1, cur + 1)); e.preventDefault(); }
    });
    pick(tw.weeks.length - 1);
    // on a phone the chart scrolls sideways: open it at the recent weeks
    setTimeout(() => { frame.scrollLeft = frame.scrollWidth; }, 0);
    return panel(txt.q, txt.from, [wrap]);
  }

  function mountLive(ctx) {
    X = ctx;
    const host = el("div", {});
    host.appendChild(loading("Running your twin"));
    (async function () {
      let tw;
      try {
        await withPid(ctx);
        const ov = await api.overview(PID);
        if (!ov.link) {
          host.innerHTML = "";
          host.appendChild(noLink());
          return;
        }
        if (ov.link.method === "ics") {
          host.innerHTML = "";
          host.appendChild(calendarOnly());
          return;
        }
        tw = await api.twin(PID);
        tw.sample = ov.sample;
        tw.site = ov.link.site_name;
        tw.synced = ov.link.last_sync_at;
      } catch (err) {
        host.innerHTML = "";
        host.appendChild(el("div", { class: "view" }, [errBox("Could not run the twin", err)]));
        return;
      }
      host.innerHTML = "";
      host.appendChild(liveView(tw));
    })();
    return host;
  }

  function noLink() {
    const go = el("button", { type: "button", class: "btn btn-primary" },
      [el("span", { text: "Connect Moodle" }), X.icon("arrow", 16)]);
    go.addEventListener("click", () => X.go("twin/moodle"));
    return el("div", { class: "view md" }, [
      head("Live Twin", "Your twin, learned from your real coursework."),
      el("section", { class: "panel" }, [
        el("p", { class: "empty-title", text: "Connect Moodle to bring your twin to life" }),
        el("p", { class: "empty-why", text: "The twin needs weeks of real evidence: which " +
          "deadlines you met, your grades, and the activities you completed. Connecting takes " +
          "under a minute, and there is a sample account if you just want to look." }),
        el("div", { style: "margin-top:1rem" }, [go])])]);
  }

  function calendarOnly() {
    const go = el("button", { type: "button", class: "btn btn-primary", text: "Change connection" });
    go.addEventListener("click", () => X.go("twin/moodle"));
    return el("div", { class: "view md" }, [head("Live Twin"),
      el("section", { class: "panel" }, [
        el("p", { class: "empty-title", text: "A calendar link has deadlines, not evidence" }),
        el("p", { class: "empty-why", text: "Your deadlines are in the planner and on the Moodle " +
          "screen. For the twin itself, connect with your Moodle login or a token so it can " +
          "see submissions, grades and activity." }),
        el("div", { style: "margin-top:1rem" }, [go])])]);
  }

  function liveView(tw) {
    const v = el("div", { class: "view md" });
    v.appendChild(el("div", { class: "view-head" }, [
      el("div", {}, [el("h1", { class: "view-t", text: "Live Twin" }),
        el("p", { class: "view-s", text: (tw.site ? tw.site + " · " : "") + "synced " +
          ago(tw.synced) + ". Updates every Monday from the week that just ended." })]),
      tw.sample ? chip("Sample data", "chip-synthetic") : chip("Your real data", "chip-observed")]));

    if (!tw.ready) {
      v.appendChild(el("section", { class: "panel" }, [
        el("p", { class: "empty-title", text: "Not enough to learn from yet" }),
        el("p", { class: "empty-why", text: tw.reason })]));
      v.appendChild(channelsPanel(tw));
      return v;
    }
    const dims = tw.dim_names, last = tw.weeks[tw.weeks.length - 1];
    let before = null;
    try { before = (JSON.parse(localStorage.getItem("st.moodle.status") || "null") || {}).weeks; }
    catch (e) { before = null; }
    remember({ site: tw.site, sample: tw.sample, synced: tw.synced, weeks: tw.weeks.length });
    // The shell drew its header before this answer arrived; redraw it once.
    // The second render finds the same count, so this cannot loop.
    if (before !== tw.weeks.length && X.rerender) setTimeout(X.rerender, 0);

    // headline strip
    const fc0 = (tw.forecast || [])[0];
    const strip = el("div", { class: "mstrip" });
    const cell = (lbl, val, sub, cls) => strip.appendChild(el("div", { class: "mchip " + (cls || "") }, [
      el("div", { class: "mchip-l" }, [el("span", { class: "mchip-lbl", text: lbl }),
        el("span", { class: "mchip-val", text: val }), el("span", { class: "mchip-sub", text: sub })])]));
    dims.forEach((d) => {
      const s = last.state[d];
      cell(d[0].toUpperCase() + d.slice(1) + " last week", s.status.replace("your usual", "usual"),
        "compared with your own normal",
        s.deviation <= -0.4 ? "down" : s.deviation >= 0.4 ? "up" : "");
    });
    if (fc0 && fc0.p_on_time) {
      cell("Next deadline on time", pct(fc0.p_on_time.mean),
        "range " + pct(fc0.p_on_time.q05) + "–" + pct(fc0.p_on_time.q95));
    }
    cell("Weeks learned", String(tw.weeks.length), "of your coursework");
    v.appendChild(strip);
    v.appendChild(el("p", { class: "md-headline", text: tw.headline }));

    v.appendChild(el("p", { class: "md-read", text: "Start with the sentence above. The " +
      "charts below show the same thing week by week, always compared with your own normal " +
      "weeks, never with other students. They are the twin's estimates from your Moodle " +
      "activity, not a measure of how clever or motivated you are." }));
    dims.forEach((d) => v.appendChild(explainedChart(tw, d)));

    // why it moved
    const why = el("div", { class: "md-why" });
    tw.weeks.slice(-4).reverse().forEach((w) => {
      const s = w.state[dims[0]];
      const card = el("div", { class: "md-wk " + (s.deviation <= -0.4 ? "lo" : s.deviation >= 0.4 ? "hi" : "") }, [
        el("div", { class: "md-wk-h" }, [el("b", { text: "Week of " + isoShort(w.start) }),
          el("span", { text: labelOf(s.deviation) })])]);
      if (!w.drivers.length) card.appendChild(el("p", { class: "md-sub",
        text: "Nothing unusual; the twin drifted toward your normal." }));
      w.drivers.forEach((d) => card.appendChild(el("div", { class: "md-drv " + d.direction }, [
        el("span", { class: "md-arr", text: d.direction === "up" ? "▲" : "▼" }),
        el("span", { text: d.observed })])));
      const missed = (w.observed.deadlines || []).filter((x) => !x.on_time);
      if (missed.length) card.appendChild(el("p", { class: "md-sub md-missed", text:
        (missed.length === 1 ? "Missed or late: " : "Missed or late: ") +
        missed.map((x) => x.name + (x.course ? " (" + x.course + ")" : "")).join(", ") }));
      why.appendChild(card);
    });
    v.appendChild(panel("Why it moved: your last 4 weeks", "The evidence that pushed your " +
      "engagement each week, largest first. Most recent week on top.", [why]));

    v.appendChild(channelsPanel(tw));
    const as = el("details", { class: "md-assume" }, [el("summary", { text:
      "How this works, and what it assumes" }),
      el("ul", {}, (tw.assumptions || []).map((a) => el("li", { text: a }))),
      el("p", { class: "md-sub", text: "Model: fitted on " + (tw.model ? tw.model.fitted_on :
        "?") + ", run " + String(tw.model_run || "").slice(0, 8) + ", Laplace-approximate " +
        "Bayesian filter." })]);
    v.appendChild(as);
    return v;
  }

  function channelsPanel(tw) {
    const t = el("table", { class: "md-tab" });
    t.appendChild(el("thead", {}, [el("tr", {}, ["Evidence", "From", "Used", "History"]
      .map((h) => el("th", { text: h })))]));
    const tb = el("tbody");
    (tw.channels || []).forEach((c) => tb.appendChild(el("tr", { class: c.available ? "" : "off" }, [
      el("td", { text: c.label + (c.assumed_loading ? " *" : "") }),
      el("td", { text: c.source }),
      el("td", { text: c.available ? "yes" : "not enough yet" }),
      el("td", { class: "num", text: c.evidence })])));
    t.appendChild(tb);
    const kids = [el("div", { class: "md-scroll" }, [t])];
    if ((tw.channels || []).some((c) => c.assumed_loading)) {
      kids.push(el("p", { class: "md-sub", text: "* Study time from your check-ins is " +
        "weighted like Moodle activity. That weight is assumed, not fitted: there is no " +
        "dataset yet to fit it from. Log study minutes on the Today screen for two weeks to " +
        "switch it on." }));
    }
    return panel("What the twin learned from", null, kids);
  }

  /* ================================================================
     MENTOR
     ================================================================ */
  function mountMentor(ctx) {
    X = ctx;
    const host = el("div", { class: "md-mentor-page" });
    let code = "";
    try { code = sessionStorage.getItem("st.mentor.code") || ""; } catch (e) { /* */ }
    async function load() {
      host.innerHTML = "";
      host.appendChild(loading("Loading students"));
      try {
        const r = await api.mentor(code);
        host.innerHTML = "";
        host.appendChild(mentorView(r));
      } catch (err) {
        host.innerHTML = "";
        if (err.status === 403) {
          const inp = el("input", { class: "inp", type: "password", placeholder: "Access code" });
          const b = el("button", { type: "button", class: "btn btn-primary", text: "Open" });
          b.addEventListener("click", () => {
            code = inp.value;
            try { sessionStorage.setItem("st.mentor.code", code); } catch (e) { /* */ }
            load();
          });
          host.appendChild(el("div", { class: "view md" }, [head("Mentor view"),
            el("section", { class: "panel" }, [el("p", { class: "panel-s", text: err.message }),
              el("div", { class: "jn-formacts" }, [inp, b])])]));
        } else {
          host.appendChild(el("div", { class: "view" }, [errBox("Could not load", err)]));
        }
      }
    }
    load();
    return host;
  }

  function mentorView(r) {
    const v = el("div", { class: "view md" });
    const back = el("button", { type: "button", class: "btn btn-ghost", text: "Back to StudyTwin" });
    back.addEventListener("click", () => X.go(""));
    v.appendChild(el("div", { class: "view-head" }, [
      el("div", {}, [el("h1", { class: "view-t", text: "Mentor view" }),
        el("p", { class: "view-s", text: r.students.length + " student" +
          (r.students.length === 1 ? "" : "s") + " sharing with you, most in need of a " +
          "check-in first. Only students who switched on sharing appear here." })]),
      back]));
    if (!r.code_required) {
      v.appendChild(el("div", { class: "note warn" }, [X.icon("alert", 16), el("div", { html:
        "No access code is set, so anyone who can open this server can see this page. Set " +
        "<code>STUDYTWIN_MENTOR_CODE</code> before running it anywhere but your own laptop." })]));
    }
    if (!r.students.length) {
      v.appendChild(el("section", { class: "panel" }, [
        el("p", { class: "empty-title", text: "No one is sharing yet" }),
        el("p", { class: "empty-why", text: "A student turns this on in StudyTwin under " +
          "Moodle → Settings and privacy → Share a summary with my mentor." })]));
      return v;
    }
    const list = el("div", { class: "md-stu" });
    r.students.forEach((s) => {
      const e = s.engagement;
      const lvl = s.attention >= 3 ? "lo" : s.attention >= 1 ? "mid" : "";
      const reasons = [];
      if (s.overdue.length) reasons.push(s.overdue.length + " overdue: " + s.overdue.slice(0, 2).join(", "));
      if (s.falling_courses.length) reasons.push("grades falling in " + s.falling_courses.join(", "));
      if (e && e.deviation <= -0.4) reasons.push("engagement " + e.status +
        (e.drivers.length ? " (" + e.drivers.join("; ") + ")" : ""));
      else if (e && e.below_streak >= 2) reasons.push("engagement a little below usual for " +
        e.below_streak + " weeks" + (e.drivers.length ? " (" + e.drivers.join("; ") + ")" : ""));
      list.appendChild(el("div", { class: "md-stu-r " + lvl }, [
        el("div", { class: "md-stu-n" }, [el("b", { text: s.name }),
          s.sample ? chip("sample", "chip-synthetic") : null,
          el("span", { class: "md-sub", text: "synced " + ago(s.last_sync_at) })]),
        el("div", { class: "md-stu-why", text: reasons.length ? reasons.join(" · ") :
          "Nothing flagged." }),
        el("div", { class: "md-stu-k" }, [
          el("span", { text: "Avg " + pct(s.average_grade) }),
          el("span", { text: s.due_this_week + " due this week" }),
          el("span", { text: e ? "Engagement " + (e.deviation >= 0 ? "+" : "") +
            e.deviation.toFixed(2) + " SD" : "No twin" })])]));
    });
    v.appendChild(panel("Students", "Flags: overdue work, falling grades, and a twin well " +
      "below the student's own normal. A flag is a reason to talk, not a verdict.", [list]));
    return v;
  }

  window.ST_Moodle = {
    moodle: mountMoodle,
    live: mountLive,
    mentor: mountMentor,
    reset: () => { PID = null; data = null; },
  };
})();
