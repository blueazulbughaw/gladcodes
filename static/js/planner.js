/* 2027 Planner (/gc-admin/planner), part of the site since Jan 2027.
 *
 * This used to be one HTML file Glad uploaded and the page drew inside
 * itself. The planner's workings now live here, drawn in the admin with the
 * site's own look; its words (weekly themes, goals, tools, tickets, ideas,
 * Private...) live only in the database (contentUrl), because this repo is
 * public. Its tasks come from planner_tasks (tasksUrl) and every tick, edit
 * and answer goes to planner_state (stateUrl / saveUrl), the same documents
 * and keys the old file used, so nothing was lost in the move and going back
 * (?classic=1) still works. The first open moves the words over once with
 * planner-import.js. No admin URL is written here: they come from data-*.
 *
 * Rules kept exactly as the file had them: weeks (week 1 ends Jan 10),
 * the job switch (from March 1), light weeks, faith first then the id rank,
 * task edits (e = changed / hidden, a = added), the private paperwork steps
 * hidden until asked, the Saturday check-in numbers and their verdicts.
 */
(function () {
  "use strict";
  var host = document.getElementById("planner-app");
  if (!host) return;
  var cfg = host.dataset;

  // ---------- dates ----------
  function pad(n) { return String(n).padStart(2, "0"); }
  function iso(d) { return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
  function D(s) { return new Date(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10)); }
  function add(s, n) { var d = D(s); d.setDate(d.getDate() + n); return iso(d); }
  function fmt(s, o) { return D(s).toLocaleDateString("en-US", o || { weekday: "short", month: "short", day: "numeric" }); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function $(s) { return host.querySelector(s); }
  // The year and its key dates (planner_years): week 2's Monday, the job switch day.
  var Y = cfg.year || "2027", FIRST = Y + "-01-01", LAST = Y + "-12-31", WEEK2 = cfg.week2 || Y + "-01-11", JOB = cfg.jobStart || "";
  var YEAR = [];
  for (var s0 = FIRST; s0 <= LAST; s0 = add(s0, 1)) YEAR.push(s0);
  function now() { return iso(new Date()); }
  function weekOf(s) { return s < WEEK2 ? 1 : Math.min(52, 2 + Math.floor((D(s) - D(WEEK2)) / 864e5 / 7)); }
  function weekDays(w) { return YEAR.filter(function (s) { return weekOf(s) === w; }); }
  function cur() { var t = now(); return t < FIRST ? 1 : t > LAST ? 52 : weekOf(t); }
  function mins(m) { return m < 60 ? m + " min" : (m / 60).toFixed(m % 60 ? 1 : 0) + " h"; }
  function nth(s) { return Math.ceil(D(s).getDate() / 7); }

  // ---------- saved state: every edit is a small patch, so two devices never overwrite each other ----------
  var LS = "life" + Y, S = {}, P = {}, ready = false;
  function at(o, p, v) {
    var k = p.split("/"), x = o;
    k.slice(0, -1).forEach(function (i) { x = (x[i] && typeof x[i] === "object") ? x[i] : (x[i] = {}); });
    var l = k[k.length - 1];
    if (v === null || v === "") delete x[l]; else x[l] = v;
  }
  function doc(k) { return S[k] || (S[k] = {}); }
  function keep() { try { localStorage.setItem(LS, JSON.stringify({ S: S, P: P })); } catch (e) { /* private mode */ } }
  try { var j0 = JSON.parse(localStorage.getItem(LS) || "{}"); Object.assign(S, j0.S); Object.assign(P, j0.P); } catch (e) { /* none */ }
  function status(t) { var el = $("#pl-save"); if (el) el.textContent = t; }
  var timers = {}, busy = {};
  function put(k, path, v) {
    at(doc(k), path, v); (P[k] = P[k] || {})[path] = v; keep(); memo = null;
    if (ready) queue(k); else status("Saved on this device for now.");
  }
  function queue(k) { clearTimeout(timers[k]); timers[k] = setTimeout(function () { send(k); }, 500); }
  function send(k) {
    if (busy[k]) return queue(k);
    var sent = Object.assign({}, P[k]);
    if (!Object.keys(sent).length) return;
    busy[k] = 1; status("Saving...");
    var body = new URLSearchParams();
    body.set("csrf_token", cfg.csrf);
    body.set("data", JSON.stringify(doc(k)));
    fetch(cfg.saveUrl.replace("KEY", encodeURIComponent(k)), {
      method: "POST", credentials: "same-origin", body: body, headers: { "X-Requested-With": "fetch" }
    }).then(function (r) {
      if (!r.ok) throw new Error("save " + r.status);
      for (var p in sent) if (P[k] && P[k][p] === sent[p]) delete P[k][p];
      if (P[k] && !Object.keys(P[k]).length) delete P[k];
      keep(); status("Saved.");
    }).catch(function () {
      status("Couldn't save yet. Your change is kept on this device.");
      setTimeout(function () { queue(k); }, 20000);
    }).then(function () { busy[k] = 0; });
  }
  function typing() {
    var a = document.activeElement;
    return a && /INPUT|TEXTAREA|SELECT/.test(a.tagName) && a.type !== "checkbox";
  }
  var APPS = null, appsWait = true, SUMS = null;
  function load() {
    return fetch(cfg.stateUrl, { credentials: "same-origin", cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("state " + r.status);
      return r.json();
    }).then(function (st) {
      var docs = st.docs || {};
      Object.keys(docs).forEach(function (id) {
        var o = JSON.parse(JSON.stringify(docs[id] || {}));
        for (var p in P[id] || {}) at(o, p, P[id][p]);
        S[id] = o;
      });
      APPS = st.applied || {}; appsWait = false; SUMS = st.summaries || [];
      var first = !ready; ready = true; memo = null; keep();
      if (first) { status("Saved."); Object.keys(P).forEach(queue); }
    });
  }

  // ---------- words from the database ----------
  var C = null, TASKS = [], EXTRA = { add: [], over: {} }, SITE_GOALS = [], SPEAKER = false;
  var NUMBER_WORDS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"];
  // "Heard" became "Speaker" (by request) once that goal is on the site.
  var SPEAKER_WORDS = [["Be heard", "Be a speaker"], ["Known, heard and wealthy come first", "Known, a clear speaker and wealthy come first"],
    ["Known, heard, on the way to free", "Known, a confident speaker, on the way to free"]];
  function speak(text) {
    if (!SPEAKER || typeof text !== "string") return text;
    SPEAKER_WORDS.forEach(function (w) { text = text.split(w[0]).join(w[1]); });
    return text;
  }
  // Goals added on the site (planner_goals) join or replace the file's own.
  function siteSetup(data) {
    EXTRA = data.extra || { add: [], over: {} };
    SITE_GOALS = data.goals || [];
    SPEAKER = SITE_GOALS.some(function (g) { return g.area === "V"; });
    var areas = data.areas || {};
    C.areas = Object.assign({}, C.areas);
    Object.keys(areas).forEach(function (k) { C.areas[k] = areas[k].name; });
    C.goalCards = (C.goals || []).map(function (g) { return { raw: true, g: g }; });
    SITE_GOALS.forEach(function (g) {
      var card = { raw: false, g: [g.area, g.title, g.what, g.success, g.time, g.control, g.not_control, g.rule] };
      var at = C.goalCards.findIndex(function (old) { return old.g[0] === g.area; });
      if (at < 0) C.goalCards.push(card); else C.goalCards[at] = card;
    });
    var css = Object.keys(areas).map(function (k) {
      var c = areas[k].color;
      return /^[A-Z]$/.test(k) && /^#[0-9a-f]{6}$/i.test(c || "") ? ".pl .tag." + k + "{background:" + c + "}" : "";
    }).join("");
    var st = document.getElementById("pl-tags") || document.head.appendChild(Object.assign(document.createElement("style"), { id: "pl-tags" }));
    st.textContent = css;
  }
  function areaName(a) { return (C.areas || {})[a]; }
  function events(s) {
    return ((C.events || {})[s] || []).slice();
  }
  function WEEK(w) { return (C.weeks || {})[w] || { theme: "", top: "" }; }

  // ---------- the plan ----------
  function working(s) { var j = doc("set").job || "plan"; return j === "working" || (j === "plan" && !!JOB && s >= JOB); }
  var RISE = /^[eflijpo]\d/;
  function rk(i) {
    return RISE.test(i) ? 0 : /^[agyx]\d/.test(i) ? 1 : /^[rd]\d/.test(i) ? 2 : /^[tzn]/.test(i) ? 3 : /^[bhw]\d/.test(i) ? 3 : 4;
  }
  var memo = null;
  function plan() {
    if (memo) return memo;
    var o = {};
    YEAR.forEach(function (s) { o[s] = []; });
    var E = doc("edits").e || {}, A = doc("edits").a || {};
    function push(id, d, t) {
      var e = E[id];
      if (e) {
        if (e.h) return;
        t = Object.assign({}, t, { t: e.t || t.t, m: e.m || t.m, ed: 1 });
        if (o[e.d]) d = e.d;
      }
      if (o[d]) o[d].push(Object.assign({}, t, { id: id }));
    }
    TASKS.forEach(function (b) {
      if (!b.v || b.v === (working(b.d) ? "W" : "S")) push(b.id, b.d, Object.assign({}, b.t, EXTRA.over[b.id] || {}, { pd: b.d }));
    });
    (EXTRA.add || []).forEach(function (x) { if (o[x.d]) push(x.id, x.d, x.t); });
    for (var id in A) {
      var x = A[id];
      if (o[x.d]) o[x.d].push(Object.assign({}, x, { m: +x.m || 15, f: x.f || "Done", id: id, mine: 1 }));
    }
    for (var s in o) {
      o[s].sort(function (a, b) { return ((a.faith ? -1 : 0) - (b.faith ? -1 : 0)) || (rk(a.id) - rk(b.id)); });
    }
    return (memo = o);
  }
  function light(w) { return !!doc("w" + w).light; }
  function isDone(t) { return !!(doc("ticks")[t.id]); }
  function dayTasks(s) {
    var l = light(weekOf(s));
    return plan()[s].filter(function (t) { return !l || t.key || t.mine || isDone(t); })
      .map(function (t) { return l && t.faith ? Object.assign({}, t, { m: 5, f: "A short one is enough today" }) : t; });
  }
  function frac(s) { var t = dayTasks(s); return t.length ? t.filter(isDone).length / t.length : 0; }

  // ---------- check-in numbers and rules ----------
  var ACCTS, MAIN, JOBN, NUM, TOTAL;
  function setNumbers() {
    ACCTS = C.accts || []; MAIN = C.main || []; JOBN = C.jobn || [];
    var extraNums = SITE_GOALS.filter(function (g) { return g.weekly_number; }).map(function (g) { return [g.weekly_number.key, g.weekly_number.label, 0]; });
    MAIN = MAIN.concat(extraNums);
    NUM = MAIN.concat(JOBN);
    TOTAL = ACCTS.map(function (a) { return "fol_" + a[0]; }).concat(extraNums.map(function (n) { return n[0]; }));
  }
  function val(w, k) { return +(doc("w" + w)[k] || 0); }
  function sum(k, a, b) { var n = 0; for (var i = a; i <= b; i++) n += val(i, k); return n; }
  function entered(w) { return NUM.some(function (n) { return doc("w" + w)[n[0]] != null; }); }
  function last(k, w) { w = w || 52; for (var i = w; i > 0; i--) if (doc("w" + i)[k] != null) return val(i, k); return null; }
  function num0(v) { return parseFloat(String(v || "").replace(/[^0-9.]/g, "")) || 0; }
  function start(k) { return num0((doc("set").fol0 || {})[k]); }
  function lastOr(k, w, a) { var l = last(k, w); return l == null ? start(a) : l; }
  function followers() { return ACCTS.reduce(function (t, a) { return t + lastOr("fol_" + a[0], 52, a[0]); }, 0); }
  function folWeek(i) {
    var w = doc("w" + i);
    if (!ACCTS.some(function (a) { return w["fol_" + a[0]] != null; })) return null;
    return ACCTS.reduce(function (t, a) { return t + (w["fol_" + a[0]] != null ? val(i, "fol_" + a[0]) : lastOr("fol_" + a[0], i, a[0])); }, 0);
  }
  function verdict(w) {
    var p = sum("post", 1, w), ch = doc("set").changes || 0, F = [];
    for (var i = 1; i <= w; i++) { var t = folWeek(i); if (t != null) F.push(t); }
    if (p < 20 || F.length < 4) return ["Too early to judge", "You have shared " + p + " " + (p === 1 ? "piece" : "pieces") + " and saved " + F.length + " follower " + (F.length === 1 ? "count" : "counts") + ". Wait for 20 pieces and 4 counts. Small numbers now mean nothing about you."];
    var x = F[F.length - 4], y = F[F.length - 1], g = x ? Math.round((y - x) / x * 100) : (y ? 100 : 0);
    if (g >= 10) return ["Keep going", "Followers moved " + g + " percent over your last 4 counts. Same format, same days. Make more of the piece people saved most."];
    if (p >= 60 && ch >= 2) return ["Stop this format", p + " pieces and " + ch + " changes, and growth is " + g + " percent. Stop the weakest format for a month. Put that time into rooms and collaborations."];
    return ["Change one thing", "Followers moved " + g + " percent over your last 4 counts. Change only one: the first line, then the format, then the topic. Give it 2 more weeks."];
  }
  function jobVerdict(w) {
    var m = sum("msg", 1, w), i = sum("intv", 1, w), o = sum("off", 1, w), ch = doc("set").jch || 0;
    if (o) return "You have an offer. Check it with your lawyer before you accept.";
    if (m < 40) return "Too early: " + m + " of 40 messages.";
    if (i >= 2) return "Keep going: " + i + " first interviews.";
    if (m >= 80 && ch >= 2) return "Stop cold applications for two weeks. Use introductions, agencies and events only.";
    return "Change one: your headline, your lane or your message. " + m + " messages, " + i + " first interviews.";
  }
  function nextTargets(w) {
    var e = entered(w), L = MAIN.slice(0, 3).concat(working(weekDays(w)[0]) ? [] : JOBN.slice(0, 2));
    return L.map(function (n) {
      var k = n[0], l = n[1], g = n[2];
      if (!e) return [l, g];
      var a = val(w, k);
      return [l, a >= g ? g : Math.max(1, Math.min(g, Math.ceil(a * 1.25 + 0.5)))];
    });
  }

  // ---------- pieces ----------
  var view = "week", wk = cur(), mon = now() < FIRST || now() > LAST ? 0 : D(now()).getMonth(),
    find = "", edit = null, priv = false, openDay = {}, ciw = cur(), openTool = null, planCat = "gladcodes";
  var TABS = [["week", "This week"], ["summary", "Today's summary"], ["calendar", "Calendar"], ["year", "Year plan"], ["plans", "Plans"], ["goals", "Goals"],
    ["checkin", "Check-in"], ["doors", "Free tickets"], ["ideas", "Ideas"], ["tools", "Tools"], ["private", "Private"]];

  function applied(t) {
    var s = t.d0;
    if (!s || s > now() || !/^Apply to 5 to 10 jobs|apply to 5 to 10 jobs today/.test(t.t)) return "";
    var day = s === now() ? "today" : "that day";
    if (appsWait) return '<span class="where">Checking your job tracker...</span>';
    function say(n) { return n >= 5 ? "<b>" + n + " applied " + day + ".</b> Goal reached" : "<b>" + n + " of 5 applied " + day + "</b>"; }
    return '<span class="where">' + say((APPS || {})[s] || 0) + ', from your <a href="' + esc(cfg.jobsUrl) + '">job tracker</a></span>';
  }
  function tool(k, T, open) {
    return '<details class="card tool" id="tool-' + esc(k) + '" ' + (open ? "open" : "") + '><summary><span>' + esc(T[0]) +
      "</span><small>" + esc(T[1]) + "</small></summary><pre>" + esc(T[2]) + '</pre><button type="button" data-copy="' + esc(k) + '">Copy</button></details>';
  }
  // ---------- "How to film it": the post's shoot plan (services/shoot_plans.py) ----------
  // Keyed by the post's planned day and brand, or by task id; posts without one show nothing.
  var SHOOT = {};
  function shootFor(t) {
    if (t.a !== "N" || !t.pd) return null;
    var brand = /^@GenriLabs/i.test(t.where || "") ? "genri" : "gladcodes";
    return SHOOT["id:" + t.id] || SHOOT[t.pd + "|" + brand] || null;
  }
  // **key word**, `code` and " / " (a new line), on already-escaped text.
  function rich(s) {
    return esc(s).replace(/\*\*(.+?)\*\*/g, '<strong class="kw">$1</strong>')
      .replace(/`([^`]+)`/g, "<code>$1</code>").replace(/ \/ /g, "<br>");
  }
  function ftable(cls, heads, rows, cols) {
    return '<table class="ft ' + cls + '"><thead><tr>' + heads.map(function (x) { return "<th>" + esc(x) + "</th>"; }).join("") +
      "</tr></thead><tbody>" + rows.map(function (r) {
        return "<tr>" + cols.map(function (c, i) {
          var v = typeof c === "function" ? c(r) : rich(r[c] || "");
          return "<td" + (v ? "" : ' class="e"') + ' data-h="' + esc(heads[i]) + '">' + (v || "") + "</td>";
        }).join("") + "</tr>";
      }).join("") + "</tbody></table>";
  }
  function flist(title, items) {
    return items && items.length ? "<h4>" + esc(title) + "</h4><ul>" + items.map(function (x) { return "<li>" + rich(x) + "</li>"; }).join("") + "</ul>" : "";
  }
  function film(t) {
    var p = shootFor(t);
    if (!p) return "";
    var meta = [p.type, p.format, p.length].filter(Boolean).map(esc).join(" · ");
    var h = '<details class="how film"><summary>How to film it</summary>' + (meta ? '<p class="fmeta">' + meta + "</p>" : "");
    h += flist("Set up", p.setup);
    if (p.clips && p.clips.length) h += "<h4>Film these clips</h4>" + ftable("clips", ["Clip", "Film this", "Angle"], p.clips, ["clip", "film", "angle"]);
    if (p.photos && p.photos.length) h += "<h4>Take these photos</h4>" + ftable("clips words", ["Photo", "Shoot this", "Words on it"], p.photos, ["n", "shoot", "words"]);
    if (p.slides && p.slides.length) h += "<h4>Make these slides</h4>" + ftable("clips words", ["Slide", "Picture", "Words on it"], p.slides, ["n", "picture", "words"]);
    if (p.build) h += "<h4>Build it</h4><p>" + rich(p.build) + "</p>";
    if (p.edit && p.edit.length) {
      h += "<h4>Put it together</h4>" + ftable("timed", ["Time", "Clip", "Words on screen", "Voice-over", "Sound"], p.edit, [
        function (r) { return '<span class="tm">' + rich(r.time || "") + "</span>" + (r.section ? '<small>' + esc(r.section) + "</small>" : ""); }, "clip", "words", "voice", "sound"]);
    }
    h += flist("Other endings", p.endings);
    if (p.face) h += "<h4>With your face (optional)</h4><p>" + rich(p.face) + "</p>";
    h += flist("Tips", p.notes);
    if (p.gemini && p.gemini.length) {
      h += "<h4>Gemini prompts</h4>" + p.gemini.map(function (g) {
        return '<div class="gp"><b>' + esc([g.id, g.title].filter(Boolean).join(" · ")) + "</b>" +
          (g.prompt ? "<pre>" + esc(g.prompt) + '</pre><button type="button" class="txt" data-tags="' + esc(g.prompt) + '">Copy prompt</button>' : "") + "</div>";
      }).join("");
    }
    h += flist("Post it", p.post);
    return h + "</details>";
  }
  function task(t, full) {
    var hide = t.a === "G" && !priv && !full, ok = isDone(t), devo = /^c\d{4}$/.test(t.id);
    if (edit === t.id) {
      return '<div class="t"><form class="ed" data-edit="' + esc(t.id) + '"><label>Task<input id="e-t" value="' + esc(t.t) + '"></label>' +
        '<div class="g3"><label>Minutes<input id="e-m" type="number" min="1" value="' + esc(t.m) + '"></label>' +
        '<label>Day<input id="e-d" type="date" min="' + FIRST + '" max="' + LAST + '" value="' + esc(t.d0) + '"></label></div>' +
        '<div class="row"><button class="pri">Save</button><button type="button" data-act="cancel">Cancel</button>' +
        '<button type="button" data-act="remove" data-id="' + esc(t.id) + '">Remove</button>' +
        (t.ed ? '<button type="button" data-act="reset" data-id="' + esc(t.id) + '">Undo my edits</button>' : "") + "</div></form></div>";
    }
    var T = (C.tools || {})[t.tool] || (C.priv || {})[t.tool];
    var h = '<div class="t ' + (ok ? "ok" : "") + '"><input type="checkbox" id="x-' + esc(t.id) + '" data-tick="' + esc(t.id) + '" ' +
      (ok ? "checked" : "") + (devo ? ' disabled title="Ticks itself when your devotion is done"' : "") +
      ' aria-label="' + esc(hide ? "Private paperwork step" : t.t) + '"><div><strong>' + esc(hide ? "One private paperwork step" : t.t) +
      '</strong><span class="tag ' + esc(t.a) + '">' + esc(t.lab || areaName(t.a) || "Mine") + '</span> <span class="fin">' + mins(t.m) + ". " +
      (hide ? "" : "Done when: " + esc(t.f)) + "</span>";
    if (!hide) {
      h += applied(t);
      if (devo) h += '<span class="where"><a href="' + esc(cfg.devotionUrl) + '">Open Devotions</a></span>';
      if (t.where) h += '<span class="where"><b>Post it on:</b> ' + esc(t.where) + "</span>";
      if (t.aim && !t.ed) {
        h += '<span class="where"><b>Why this post:</b> ' + esc(t.aim[0]) + ". " + esc(t.aim[1]) + "." +
          (t.cap ? "<br><b>Topic:</b> " + esc(t.cap.topic) + "<br><b>First line on screen:</b> " + esc(t.cap.hook) + "<br><b>What to show:</b> " + esc(t.cap.show) : "") + "</span>";
      }
      if (t.cap && t.cap.cap && !t.ed) {
        h += '<details class="how" open><summary>Caption</summary><p class="capt">' + esc(t.cap.cap) +
          '</p><button type="button" class="txt" data-tags="' + esc(t.cap.cap + "\n\n" + t.tags) + '">Copy caption and hashtags</button></details>';
      }
      if (t.cap && t.cap.pin && !t.ed) {
        h += '<span class="where"><b>First comment, pin it:</b> ' + esc(t.cap.pin) + ' <button type="button" class="txt" data-tags="' + esc(t.cap.pin) + '">Copy</button></span>';
      }
      if (t.tags && !t.ed) {
        h += '<span class="where"><b>Hashtags:</b> <span class="tg">' + esc(t.tags) + '</span> <button type="button" class="txt" data-tags="' + esc(t.tags) + '">Copy</button></span>';
      }
      h += film(t);
      if (t.how && !t.ed) {
        h += '<details class="how"><summary>Tiny steps</summary><ol>' + t.how.map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ol></details>";
      }
    }
    h += '<div class="row">' + (hide ? '<button type="button" class="txt" data-act="priv">Show private steps</button>' :
      (T ? '<button type="button" class="txt" data-tool="' + esc(t.tool) + '">Open: ' + esc(T[0]) + "</button>" : "") +
      (t.go ? '<button type="button" class="txt" data-go="checkin">Open check-in</button>' : "") +
      '<button type="button" class="txt" data-act="edit" data-id="' + esc(t.id) + '">Edit</button>') + "</div></div></div>";
    return h;
  }
  function dayRow(s, open) {
    var t = dayTasks(s).map(function (x) { return Object.assign({}, x, { d0: s }); }),
      n = t.filter(isDone).length, m = t.reduce(function (a, x) { return a + x.m; }, 0),
      main = t.find(function (x) { return RISE.test(x.id); }) || t.find(function (x) { return /^[tzu]/.test(x.id) && x.key; }) ||
        t.find(function (x) { return /^[tzu]/.test(x.id); }) || t.find(function (x) { return !x.faith; }) || t[0],
      ev = ((C.days || {})[s] ? [C.days[s]] : []).concat(events(s));
    var isOpen = openDay[s] != null ? openDay[s] : open;
    var addForm = edit === "+" + s ?
      '<form class="ed" data-add="' + s + '"><label>New task<input id="a-t" required></label><div class="g3"><label>Minutes<input id="a-m" type="number" min="1" value="20"></label>' +
      '<label>Goal<select id="a-a">' + Object.keys(C.areas || {}).map(function (k) { return '<option value="' + esc(k) + '">' + esc(C.areas[k]) + "</option>"; }).join("") +
      '</select></label></div><label>Done when<input id="a-f"></label><div class="row"><button class="pri">Add task</button><button type="button" data-act="cancel">Cancel</button></div></form>' :
      '<button type="button" class="txt" data-act="add" data-id="' + s + '">Add a task</button>';
    return '<details class="day ' + (s === now() ? "now" : "") + " " + (n === t.length && n ? "done" : "") + '" data-day="' + s + '" id="d-' + s + '" ' + (isOpen ? "open" : "") +
      "><summary><b>" + fmt(s) + "</b><span>" + esc(main ? (main.a === "G" && !priv ? "One private paperwork step" : main.t) : "Free") + "</span><em>" + n + "/" + t.length + ", " + mins(m) +
      '</em></summary><div class="bd">' + ev.map(function (e) { return '<div class="ev">' + esc(e) + "</div>"; }).join("") +
      t.map(function (x) { return task(x); }).join("") + addForm + "</div></details>";
  }
  function hours(all) {
    var h = {};
    all.forEach(function (t) { h[t.a] = (h[t.a] || 0) + t.m; });
    var vals = Object.keys(h).map(function (k) { return h[k]; }), mx = Math.max.apply(null, vals.concat([1]));
    return Object.keys(h).sort(function (a, b) { return h[b] - h[a]; }).map(function (k) {
      return '<div class="hb"><span>' + esc(areaName(k) || "Mine") + '</span><div class="bar"><i style="width:' + (h[k] / mx * 100) + '%"></i></div><span>' + mins(h[k]) + "</span></div>";
    }).join("");
  }
  function jobBox() {
    var j = doc("set").job || "plan";
    return '<div class="card stk"><h3>From March on, plan for</h3><div class="row">' +
      [["plan", "Job starts in March"], ["search", "Still looking"], ["working", "I have the job"]].map(function (x) {
        return '<button type="button" data-job="' + x[0] + '" class="' + (j === x[0] ? "on" : "") + '" aria-pressed="' + (j === x[0]) + '">' + x[1] + "</button>";
      }).join("") + '</div><p class="sm">' + (j === "search" ? "From March 1, work days show job search tasks until you change this." :
      "Work days from March on assume you have the job. If you don't yet, tap \"Still looking\" and those days become search days.") + "</p></div>";
  }
  function outcomes() {
    var M = doc("set").months || {};
    return '<div class="card"><ol class="chain">' + (C.months || []).map(function (m, i) {
      return "<li><b>" + esc(m[0].slice(0, 3)) + "</b><span>" + esc(M[i] || m[1]) + "</span></li>";
    }).join("") + '</ol><button type="button" class="txt" data-go="calendar">Change them in Calendar</button></div>';
  }
  function stripValue(i) {
    var ticks = doc("ticks");
    if (i === 0) return followers().toLocaleString("en-US");
    if (i === 1) return String(sum("room", 1, 52));
    if (i === 2) return String(Object.keys(ticks).filter(function (k) { return /^g\d+_15$/.test(k); }).length);
    if (i === 3) return String(Object.keys(ticks).filter(function (k) { return /^o\d/.test(k); }).length);
    if (i === 4) return String(YEAR.filter(function (s) { return ticks["c" + s.slice(5).replace("-", "")]; }).length);
    return "";
  }

  function strip() {
    var ticks = doc("ticks"), out = (C.strip || []).map(function (x, i) {
      var label = SPEAKER && x[0] === "Heard" ? "Speaker" : x[0];
      return [label, (x[2] ? stripValue(i) : "") + x[1]];
    });
    var progress = SITE_GOALS.filter(function (g) { return g.progress; }).map(function (g) {
      var mine = new RegExp("^" + g.progress.prefix + "\\d{4}$");
      var n = Object.keys(ticks).filter(function (k) { return mine.test(k); }).length;
      return [g.short, n + " of " + g.progress.total + " " + g.progress.unit];
    });
    var love = out.findIndex(function (x) { return x[0] === "Love"; });
    if (love < 0) love = out.length;
    out.splice.apply(out, [love, 0].concat(progress));
    return out.map(function (x) { return "<span><b>" + esc(x[0]) + "</b>" + esc(x[1]) + "</span>"; }).join("");
  }
  function goalCards() {
    return (C.goalCards || []).map(function (c) {
      var g = c.g, e = c.raw ? function (x) { return speak(x == null ? "" : String(x)); } : esc;
      return '<div class="card stk"><div class="row"><span class="tag ' + esc(g[0]) + '">' + esc(areaName(g[0])) + "</span><h3>" + e(g[1]) + "</h3><small>" + e(g[4]) +
        "</small></div><p><b>Success:</b> " + e(g[3]) + "</p><p><b>What you do:</b> " + e(g[2]) + '</p><div class="two"><p><b>Yours to control:</b> ' + e(g[5]) +
        "</p><p><b>Not yours to control:</b> " + e(g[6]) + '</p></div><p class="sm"><b>When to keep, change or stop:</b> ' + e(g[7]) + "</p></div>";
    }).join("");
  }
  function hourBars() {
    var h = [];
    (C.hours || []).forEach(function (x) {
      h.push(x);
      if (x[0] === "Speaking") SITE_GOALS.forEach(function (g) { if (g.hours) h.push([g.area_name, g.hours]); });
    });
    return h.map(function (x) {
      return '<div class="hb"><span>' + esc(x[0]) + '</span><div class="bar"><i style="width:' + Math.min(100, x[1] * 5) + '%"></i></div><span>' + esc(x[1]) + " h</span></div>";
    }).join("");
  }

  // Stored pages (the file's own words) with Glad's answers filled back in.
  function getPath(o, p) { return p.split("/").reduce(function (x, k) { return x == null ? x : x[k]; }, o); }
  function page(name) {
    var box = document.createElement("div");
    box.innerHTML = speak((C.pages || {})[name] || "");
    box.querySelectorAll("script,iframe,object,embed").forEach(function (x) { x.remove(); });
    box.querySelectorAll("*").forEach(function (x) {
      Array.prototype.slice.call(x.attributes).forEach(function (a) { if (/^on/i.test(a.name)) x.removeAttribute(a.name); });
    });
    var set = doc("set");
    box.querySelectorAll("[data-set]").forEach(function (el) {
      var v = getPath(set, el.dataset.set);
      if (v == null || v === "") return;
      if (el.tagName === "TEXTAREA") el.textContent = v;
      else if (el.tagName === "SELECT") {
        Array.prototype.forEach.call(el.options, function (o) { o.selected = (o.value || o.textContent) === v; });
      } else el.setAttribute("value", v);
    });
    box.querySelectorAll('[data-slot="outcomes"]').forEach(function (x) { x.outerHTML = outcomes(); });
    box.querySelectorAll('[data-slot="jobbox"]').forEach(function (x) { x.outerHTML = jobBox(); });
    box.querySelectorAll('[data-slot="goals"]').forEach(function (x) { x.outerHTML = goalCards(); });
    box.querySelectorAll('[data-slot="hours"]').forEach(function (x) { x.outerHTML = hourBars(); });
    box.querySelectorAll('[data-live="howmany"]').forEach(function (x) {
      var n = (C.goalCards || []).length;
      x.textContent = NUMBER_WORDS[n] || String(n);
    });
    box.querySelectorAll("details.tool").forEach(function (d) { d.open = d.id === "tool-" + openTool; });
    live(box);
    return box.innerHTML;
  }
  // Private: the days left and the numbers that follow what Glad types.
  function live(root) {
    var set = doc("set");
    function n(k) { return parseFloat(String(set[k] == null ? "" : set[k]).replace(/[^0-9.]/g, "")) || 0; }
    var need = n("need"), cash = n("cash"), cov = need ? cash / need : 0;
    root.querySelectorAll('[data-live="until"]').forEach(function (el) {
      var days = Math.ceil((D(el.dataset.until) - D(now())) / 864e5);
      el.textContent = days > 0 ? days + " days" : "Date passed";
    });
    root.querySelectorAll('[data-live="money"]').forEach(function (el) {
      if (!need) { el.innerHTML = el.dataset.empty; return; }
      el.innerHTML = el.dataset.full
        .split("{inv}").join(Math.round(need * 300).toLocaleString("en-US"))
        .split("{need}").join(Math.round(need).toLocaleString("en-US"))
        .split("{pct}").join(String(Math.min(100, cov / 3 * 100)))
        .split("{cov}").join(cov.toFixed(1));
    });
  }

  // ---------- Plans (by request Jan 2027): one whole-year page per category ----------
  // Posts split by where they go (@GenriLabs or GladCodes); every other area
  // is its own page. Each shows where it's going (its goal) and every task of
  // the year by month, with the same ticks as the days.
  function planCats() {
    var genri = function (t) { return /^@GenriLabs/i.test(t.where || ""); };
    var cats = [];
    if ((C.areas || {}).N != null) {
      cats.push({ k: "gladcodes", label: "GladCodes posts", area: "N", test: function (t) { return t.a === "N" && !genri(t); } });
      cats.push({ k: "genri", label: "Genri Labs posts", area: "N", test: function (t) { return t.a === "N" && genri(t); } });
    }
    Object.keys(C.areas || {}).forEach(function (a) {
      if (a !== "N") cats.push({ k: a, label: areaName(a), area: a, test: function (t) { return t.a === a; } });
    });
    // A category with no task all year (an empty goal area) gets no page.
    var all = [];
    YEAR.forEach(function (s) { all = all.concat(dayTasks(s)); });
    return cats.filter(function (c) { return c.area === "G" || all.some(c.test); });
  }
  function planPage() {
    var cats = planCats(), cat = cats.find(function (c) { return c.k === planCat; }) || cats[0];
    if (!cat) return "<h2>Plans</h2><p>No categories yet.</p>";
    var rows = [];
    YEAR.forEach(function (s) { dayTasks(s).forEach(function (t) { if (cat.test(t)) rows.push(Object.assign({}, t, { d0: s })); }); });
    var done = rows.filter(isDone).length, total = rows.length, mm = rows.reduce(function (a, t) { return a + t.m; }, 0);
    var goal = (C.goalCards || []).filter(function (c) { return c.g[0] === cat.area; });
    var hidden = cat.area === "G" && !priv;
    var h = '<h2>Plans</h2><p>Each category for the whole year: where it\'s going, then every task, month by month.</p>' +
      '<div class="row pl-cats" role="tablist">' + cats.map(function (c) {
        return '<button type="button" role="tab" data-plan="' + esc(c.k) + '" class="' + (c.k === cat.k ? "on" : "") + '" aria-selected="' + (c.k === cat.k) + '">' + esc(c.label) + "</button>";
      }).join("") + "</div>";
    h += '<div class="card stk"><div class="row sp"><h3>' + esc(cat.label) + '</h3><span class="tag ' + esc(cat.area) + '">' + esc(areaName(cat.area)) + "</span></div>" +
      '<p class="sm">' + done + " of " + total + " done. " + mins(mm) + ' across the year.</p><div class="bar"><i style="width:' + (total ? done / total * 100 : 0) + '%"></i></div></div>';
    if (goal.length && !hidden) {
      var save = C.goalCards; C.goalCards = goal;
      h += '<h3 class="pl-sub">Where it\'s going</h3>' + goalCards();
      C.goalCards = save;
    }
    if (hidden) return h + '<div class="card"><p>These are your private paperwork steps.</p><button type="button" class="txt" data-act="priv">Show private steps</button></div>';
    var months = {};
    rows.forEach(function (t) { var m = +t.d0.slice(5, 7) - 1; (months[m] = months[m] || []).push(t); });
    Object.keys(months).forEach(function (m) {
      var list = months[m], n = list.filter(isDone).length, name = ((C.months || [])[m] || [])[0] || fmt(list[0].d0, { month: "long" });
      h += '<div class="card pl-month"><div class="row sp"><h3>' + esc(name) + '</h3><small>' + n + " of " + list.length + " done</small></div>" +
        list.map(function (t) {
          var ok = isDone(t), devo = /^c\d{4}$/.test(t.id);
          return '<div class="pl-row ' + (ok ? "ok" : "") + " " + (t.d0 === now() ? "now" : "") + '"><input type="checkbox" data-tick="' + esc(t.id) + '" ' + (ok ? "checked" : "") + (devo ? " disabled" : "") +
            ' aria-label="' + esc(t.t) + '"><span class="pl-date">' + fmt(t.d0, { month: "short", day: "numeric" }) + "</span><span class=\"pl-text\">" + esc(t.t) +
            ' <small>' + mins(t.m) + '</small></span><button type="button" class="txt" data-openday="' + t.d0 + '">Open day</button></div>';
        }).join("") + "</div>";
    });
    if (!total) h += "<p>No tasks in this category yet.</p>";
    return h;
  }

  var V = {
    plans: planPage,
    week: function () {
      var ds = weekDays(wk), W = WEEK(wk), all = [].concat.apply([], ds.map(dayTasks)), dn = all.filter(isDone).length,
        tot = all.reduce(function (a, t) { return a + t.m; }, 0), t = now(), o = ds.indexOf(t) >= 0 ? t : ds[0],
        v = verdict(Math.max(1, Math.min(wk, cur()))), w = doc("w" + wk);
      var prev = wk > 1 && wk === cur() && !weekDays(wk - 1).map(dayTasks).some(function (l) { return l.some(isDone); });
      return (prev ? '<div class="bignote"><h3>Last week got away. That\'s allowed.</h3><p>Nothing carries over. Do today\'s devotion and one task, then stop.</p><button type="button" data-act="restart">Restart with a light week</button></div>' : "") +
        '<div class="row sp"><div><h2>' + (wk === 1 ? "Your first seven days" : "Week " + wk + ": " + esc(W.theme)) + '</h2><p class="sm">' +
        fmt(ds[0], { month: "long", day: "numeric" }) + " to " + fmt(ds[ds.length - 1], { month: "long", day: "numeric" }) + ". " + mins(tot) + " planned, " + dn + " of " + all.length + ' done.</p></div>' +
        '<div class="row"><button type="button" data-wk="-1" ' + (wk < 2 ? "disabled" : "") + ' aria-label="Previous week">Back</button>' +
        (wk !== cur() ? '<button type="button" data-wk="0">Now</button>' : "") +
        '<button type="button" data-wk="1" ' + (wk > 51 ? "disabled" : "") + ' aria-label="Next week">Next</button></div></div>' +
        '<div class="gs">' + strip() + "</div>" +
        '<div class="wk"><div class="stk"><div class="bignote"><small>The one thing this week</small><h3>' + esc(w.top || W.top) + "</h3></div>" +
        ds.map(function (s, i) {
          var then = wk === 1 && i === 7 ? '<h3 class="pl-then">Then, ' + fmt(s, { month: "long", day: "numeric" }) + " to " + fmt(ds[ds.length - 1], { day: "numeric" }) + "</h3>" : "";
          return then + dayRow(s, s === o);
        }).join("") + "</div>" +
        '<aside class="stk"><div class="card stk"><h3>Weekly decision</h3><div><div class="big">' + esc(v[0]) + "</div><p>" + esc(v[1]) + '</p></div><div class="row">' +
        ["Keep", "Change", "Stop"].map(function (x) { return '<button type="button" data-dec="' + x + '" class="' + (w.dec === x ? "on" : "") + '">' + x + "</button>"; }).join("") +
        '</div><button type="button" class="txt" data-go="checkin">Open the Saturday check-in</button></div>' +
        '<div class="card stk"><h3>Busy week?</h3><p>The light version keeps your devotion, the day\'s post, the main job step, church and check-in.</p>' +
        '<button type="button" data-act="light" class="' + (light(wk) ? "on" : "") + '" aria-pressed="' + light(wk) + '">' + (light(wk) ? "Light week is on" : "Make this a light week") + "</button></div>" +
        '<div class="card"><h3>Time this week</h3>' + hours(all) + "</div></aside></div>";
    },
    calendar: function () {
      var q = find.trim().toLowerCase(), ds = YEAR.filter(function (s) { return D(s).getMonth() === mon; }),
        M = doc("set").months || {}, lead = (D(ds[0]).getDay() + 6) % 7, MONTHS = C.months || [];
      var hit = q ? YEAR.filter(function (s) {
        return plan()[s].some(function (t) { return (t.a !== "G" || priv) && (t.t + " " + areaName(t.a)).toLowerCase().indexOf(q) >= 0; }) ||
          events(s).concat((C.days || {})[s] || []).some(function (e) { return e.toLowerCase().indexOf(q) >= 0; });
      }) : null;
      var h = '<h2>All 365 days</h2><label>Search the year<input id="find" type="search" value="' + esc(find) + '" placeholder="tax, coffee, ticket"></label>' + jobBox();
      if (hit) {
        return h + '<p class="sm">' + hit.length + " days match" + (hit.length > 40 ? ", first 40 shown" : "") + '.</p><div class="stk">' + hit.slice(0, 40).map(function (s) { return dayRow(s); }).join("") + "</div>";
      }
      var m = MONTHS[mon] || ["", "", ""];
      return h + '<div class="row">' + MONTHS.map(function (x, i) { return '<button type="button" data-mon="' + i + '" class="' + (i === mon ? "on" : "") + '">' + esc(x[0].slice(0, 3)) + "</button>"; }).join("") + "</div>" +
        '<div class="card stk"><h3>' + esc(m[0]) + ": " + esc(m[2]) + '</h3><label>By the end of this month (change it any time)<textarea id="month-' + mon + '" data-set="months/' + mon + '">' + esc(M[mon] || m[1]) + "</textarea></label></div>" +
        '<div class="mg">' + ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"].map(function (x) { return "<span>" + x + "</span>"; }).join("") + "<span></span>".repeat(lead) +
        ds.map(function (s) { var f = frac(s); return '<a href="#d" data-jump="' + s + '" class="' + (f === 1 ? "f" : f ? "p" : "") + " " + (s === now() ? "t" : "") + '">' + (+s.slice(8)) + "</a>"; }).join("") + "</div>" +
        '<div class="stk">' + ds.map(function (s, i) {
          var w = weekOf(s);
          return (i === 0 || D(s).getDay() === 1 ? '<div class="row sp pl-weekhead"><h3>Week ' + w + ": " + esc(WEEK(w).theme) + "</h3><small>" + esc(doc("w" + w).top || WEEK(w).top) + "</small></div>" : "") + dayRow(s);
        }).join("") + "</div>";
    },
    year: function () { return page("year"); },
    goals: function () { return page("goals"); },
    checkin: function () {
      var w = doc("w" + ciw), v = verdict(ciw), rows = [];
      for (var i = 1; i <= Math.max(ciw, cur()); i++) if (entered(i)) rows.push(i);
      var job = working(weekDays(ciw)[0]);
      return '<div class="row sp"><h2>Week ' + ciw + ' check-in</h2><div class="row"><button type="button" data-ci="-1" ' + (ciw < 2 ? "disabled" : "") + '>Back</button><button type="button" data-ci="1" ' + (ciw > 51 ? "disabled" : "") + ">Next</button></div></div>" +
        "<p>Fifteen minutes, every Saturday. Count what you did. Don't grade yourself.</p>" +
        '<div class="wk"><div class="card stk"><div class="g3">' + (job ? MAIN : NUM).map(function (n) {
          return "<label>" + esc(n[1]) + (n[2] ? " (aim " + n[2] + ")" : "") + '<input type="number" min="0" id="ci-' + esc(n[0]) + '" data-ci-f="' + esc(n[0]) + '" value="' + esc(w[n[0]] == null ? "" : w[n[0]]) + '"></label>';
        }).join("") + "</div>" +
        [["did", "What did I do that I'm glad about?"], ["chg", "What changed this week?"], ["way", "What got in the way?"], ["god", "Where did I see God?"]].map(function (x) {
          return "<label>" + x[1] + '<textarea id="ci-' + x[0] + '" data-ci-f="' + x[0] + '">' + esc(w[x[0]]) + "</textarea></label>";
        }).join("") +
        (ciw < 52 ? "<label>Next week's one thing<input id=\"ci-next\" data-next value=\"" + esc(doc("w" + (ciw + 1)).top || WEEK(ciw + 1).top) + '"></label>' : "") + "</div>" +
        '<aside class="stk"><div class="bignote"><small>What your numbers say</small><h3>' + esc(v[0]) + "</h3><p>" + esc(v[1]) + "</p>" +
        (v[0] === "Change one thing" ? '<button type="button" data-act="changed">I changed one thing</button>' : "") + "<small>Changes made so far: " + (doc("set").changes || 0) + "</small></div>" +
        '<div class="card"><h3>Next week, adjusted to you</h3><ul>' + nextTargets(ciw).map(function (x) { return "<li>" + x[1] + " " + esc(x[0].toLowerCase()) + "</li>"; }).join("") +
        '</ul><p class="sm">Under the aim? The next number is a little above what you did, not the full aim.</p></div>' +
        (job ? "" : '<div class="card stk"><h3>Tech job</h3><p>' + esc(jobVerdict(ciw)) + "</p>" + (jobVerdict(ciw).indexOf("Change") === 0 ? '<button type="button" data-act="jchanged">I changed one thing</button>' : "") + "</div>") +
        '<div class="card stk"><h3>Missed a week?</h3><ol><li>Don\'t catch up. Old tasks stay old.</li><li>Do your devotion and one step toward your name today.</li><li>Turn on a light week.</li></ol><button type="button" data-act="restart">Restart with a light week</button></div></aside></div>' +
        '<h2>Progress so far</h2><div class="card">' + (rows.length ? '<div class="scroll"><table><thead><tr><th>Week</th>' + NUM.map(function (n) { return "<th>" + esc(n[1]) + "</th>"; }).join("") + "</tr></thead><tbody>" +
          rows.map(function (r) { return '<tr><td><button type="button" class="txt" data-cw="' + r + '">' + r + "</button></td>" + NUM.map(function (n) { return "<td>" + val(r, n[0]) + "</td>"; }).join("") + "</tr>"; }).join("") +
          "<tr><td><b>All</b></td>" + NUM.map(function (n) { var l = last(n[0]); return "<td><b>" + (TOTAL.indexOf(n[0]) >= 0 ? (l == null ? 0 : l) : sum(n[0], 1, 52)) + "</b></td>"; }).join("") + "</tr></tbody></table></div>" :
          "<p>Your first numbers will show here after the January 9 check-in. Tap a week number to fix it later.</p>") + "</div>";
    },
    // Today's summary: what Duet saved after Glad's nightly note (services/day_summaries.py).
    // Read only, newest first; nothing to fill in here.
    summary: function () {
      if (SUMS === null) return '<h2>Today\'s summary</h2><p class="sm">Loading...</p>';
      if (!SUMS.length) return '<h2>Today\'s summary</h2><div class="card"><p>Nothing here yet. At night, tell Duet how your day went. Its short summary shows up here.</p></div>';
      var parts = [["did", "What I did"], ["in_the_way", "What got in the way"], ["tomorrow", "What changes tomorrow"]];
      return '<h2>Today\'s summary</h2>' + SUMS.map(function (x) {
        var when = x.date === now() ? "Today" : x.date === add(now(), -1) ? "Yesterday" : fmt(x.date, { weekday: "long", month: "long", day: "numeric" });
        return '<article class="card sum"><h3>' + esc(when) + "</h3>" + parts.filter(function (p) { return x[p[0]]; }).map(function (p) {
          return "<h4>" + p[1] + "</h4><p>" + esc(x[p[0]]) + "</p>";
        }).join("") + "</article>";
      }).join("");
    },
    doors: function () { return page("doors"); },
    ideas: function () { return page("ideas"); },
    tools: function () { return page("tools"); },
    "private": function () { return page("private"); }
  };

  function dots() {
    var lead = (D(YEAR[0]).getDay() + 6) % 7, ms = {};
    (C.milestones || []).forEach(function (m) { ms[m] = 1; });
    $("#pl-dots").innerHTML = '<i class="x"></i>'.repeat(lead) + YEAR.map(function (s) {
      var f = frac(s);
      return '<i class="' + (s === now() ? "t " : "") + (f === 1 ? "f" : f ? "p" : "") + " " + (ms[s] ? "m" : "") + '"></i>';
    }).join("");
    var n = YEAR.filter(function (s) { return frac(s) > 0; }).length;
    $("#pl-lead").textContent = (C.lead ? C.lead + " " : "") + "You've shown up on " + n + " " + (n === 1 ? "day" : "days") + ".";
  }
  function draw() {
    var y = window.scrollY, a = document.activeElement, f = a && host.contains(a) && a.id;
    $("#pl-nav").innerHTML = TABS.map(function (t) {
      return '<a href="#' + t[0] + '" ' + (t[0] === view ? 'aria-current="page"' : "") + ">" + t[1] + "</a>";
    }).join("");
    $("#pl-view").innerHTML = V[view]();
    dots();
    window.scrollTo(0, y);
    if (f) { var e = document.getElementById(f); if (e) e.focus({ preventScroll: true }); }
  }
  function go(v, top) {
    view = TABS.some(function (t) { return t[0] === v; }) ? v : "week";
    edit = null; draw();
    var nav = $("#pl-nav");
    if (top !== false) window.scrollTo(0, Math.min(window.scrollY, nav.getBoundingClientRect().top + window.scrollY - 70));
    var cur2 = nav.querySelector("[aria-current]");
    if (cur2) nav.scrollLeft = cur2.offsetLeft - 60;
  }
  function flip(k) { if (location.hash !== "#" + k) location.hash = k; if (view !== k) go(k); }
  function copy(text, b) {
    navigator.clipboard.writeText(text).then(function () { b.textContent = "Copied"; }, function () { b.textContent = "Select the text to copy it"; });
  }

  function wire() {
    window.addEventListener("hashchange", function () {
      var h = location.hash.slice(1);
      if (h !== view && TABS.some(function (t) { return t[0] === h; })) go(h);
    });
    host.addEventListener("click", function (e) {
      var b = e.target.closest("button,a[data-jump]");
      if (!b || !host.contains(b)) return;
      var d = b.dataset;
      if (d.wk != null) { wk = d.wk === "0" ? cur() : Math.max(1, Math.min(52, wk + +d.wk)); edit = null; draw(); }
      else if (d.mon != null) { mon = +d.mon; draw(); }
      else if (d.plan) { planCat = d.plan; draw(); }
      else if (d.openday) {
        mon = D(d.openday).getMonth(); find = ""; openDay[d.openday] = true; flip("calendar");
        var od = document.getElementById("d-" + d.openday);
        if (od) { od.open = true; od.scrollIntoView({ block: "start" }); }
      }
      else if (d.jump) {
        e.preventDefault(); openDay[d.jump] = true;
        var x = document.getElementById("d-" + d.jump); x.open = true; x.scrollIntoView({ block: "start" });
      }
      else if (d.go) { if (d.go === "checkin") ciw = wk; flip(d.go); }
      else if (d.tool) {
        openTool = d.tool; flip((C.tools || {})[d.tool] ? "tools" : "private");
        var tl = document.getElementById("tool-" + d.tool);
        if (tl) { tl.open = true; tl.scrollIntoView({ block: "start" }); }
      }
      else if (d.tags) copy(d.tags, b);
      else if (d.copy) { var T = (C.tools || {})[d.copy] || (C.priv || {})[d.copy]; if (T) copy(T[2], b); }
      else if (d.dec) { put("w" + wk, "dec", doc("w" + wk).dec === d.dec ? null : d.dec); draw(); }
      else if (d.job) { put("set", "job", d.job); draw(); }
      else if (d.ci) { ciw = Math.max(1, Math.min(52, ciw + +d.ci)); draw(); }
      else if (d.cw) { ciw = +d.cw; draw(); }
      else if (d.act) {
        var a = d.act, i = d.id;
        if (a === "priv") priv = true;
        else if (a === "edit") edit = i;
        else if (a === "add") edit = "+" + i;
        else if (a === "cancel") edit = null;
        else if (a === "remove") { if ((doc("edits").a || {})[i]) put("edits", "a/" + i, null); else put("edits", "e/" + i + "/h", 1); edit = null; }
        else if (a === "reset") { put("edits", "e/" + i, null); edit = null; }
        else if (a === "light") put("w" + wk, "light", light(wk) ? null : 1);
        else if (a === "restart") { wk = cur(); put("w" + wk, "light", 1); if (view !== "week") return flip("week"); }
        else if (a === "jchanged") put("set", "jch", (doc("set").jch || 0) + 1);
        else if (a === "changed") put("set", "changes", (doc("set").changes || 0) + 1);
        draw();
        var inp = $("#e-t") || $("#a-t");
        if (inp && (a === "edit" || a === "add")) inp.focus();
      }
    });
    host.addEventListener("toggle", function (e) {
      var s = e.target.dataset && e.target.dataset.day;
      if (s) openDay[s] = e.target.open;
    }, true);
    host.addEventListener("submit", function (e) {
      e.preventDefault();
      var f = e.target;
      function v(i) { var el = $(i); return el ? el.value.trim() : ""; }
      if (f.dataset.edit) {
        var i = f.dataset.edit, own = (doc("edits").a || {})[i], p = (own ? "a/" : "e/") + i + "/";
        if (v("#e-t")) put("edits", p + "t", v("#e-t"));
        put("edits", p + "m", +v("#e-m") || 15);
        if (v("#e-d")) put("edits", p + "d", v("#e-d"));
      } else if (f.dataset.add) {
        if (!v("#a-t")) return;
        put("edits", "a/u" + Date.now().toString(36), { d: f.dataset.add, t: v("#a-t"), m: +v("#a-m") || 15, a: v("#a-a"), f: v("#a-f") });
      }
      edit = null; draw();
    });
    host.addEventListener("change", function (e) {
      var d = e.target.dataset;
      if (d.tick) { put("ticks", d.tick, e.target.checked ? 1 : null); draw(); }
      else if (d.ciF) draw();
    });
    var ft;
    host.addEventListener("input", function (e) {
      var x = e.target, d = x.dataset;
      if (d.set) { put("set", d.set, x.value); live($("#pl-view")); }
      else if (d.ciF) put("w" + ciw, d.ciF, x.type === "number" ? (x.value === "" ? null : +x.value) : x.value);
      else if (d.next != null) put("w" + (ciw + 1), "top", x.value);
      else if (x.id === "find") {
        find = x.value; clearTimeout(ft);
        ft = setTimeout(function () {
          var p = x.selectionStart; draw();
          var y = $("#find"); y.focus();
          try { y.setSelectionRange(p, p); } catch (err) { /* search inputs */ }
        }, 250);
      }
    });
    // Coming back to the tab picks up devotions, applications and other devices' ticks.
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible" && ready) load().then(function () { if (!typing()) draw(); }).catch(function () {});
    });
    setInterval(function () { if (ready && !typing() && document.visibilityState === "visible") load().then(function () { if (!typing()) draw(); }).catch(function () {}); }, 120000);
  }

  function getJSON(url) {
    return fetch(url, { credentials: "same-origin", cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error(url + " " + r.status);
      return r.json();
    });
  }
  function fail(text) { var p = $("#pl-loading"); if (p) { p.hidden = false; p.textContent = text; } }

  function open() {
    return Promise.all([getJSON(cfg.contentUrl), getJSON(cfg.tasksUrl)]).then(function (both) {
      var content = both[0].content, tasks = both[1].tasks || [];
      if (content && tasks.length) return [content, both[1]];
      if (!both[0].has_file || !window.PlannerImport) {
        throw new Error("nothing to move");
      }
      fail("Moving your planner into the site. This happens once...");
      return window.PlannerImport.run(cfg, !tasks.length).then(function (c) {
        return getJSON(cfg.tasksUrl).then(function (t) { return [content || c, t]; });
      });
    });
  }

  var h0 = location.hash.slice(1);
  if (TABS.some(function (t) { return t[0] === h0; })) view = h0;
  open().then(function (got) {
    C = got[0]; TASKS = got[1].tasks || []; SHOOT = got[1].shoot || {}; siteSetup(got[1]); setNumbers();
    $("#pl-title").textContent = C.title || Y + " Planner";
    var p = $("#pl-loading"); if (p) p.hidden = true;
    host.classList.add("is-ready");
    wire();
    draw();
    return load().then(function () { if (!typing()) draw(); }, function () { status("Saved on this device only."); appsWait = false; draw(); });
  }).catch(function (e) {
    console.error(e);
    fail(cfg.emptyText || "The planner couldn't open. Refresh the page to try again.");
  });
})();
