/* 2027 Planner: moving the old planner file into the site (Jan 2027).
 *
 * The Planner used to be one HTML file Glad uploaded, drawn inside the page.
 * It is now part of the site (static/js/planner.js), and its words (goals,
 * tools, tickets, ideas, Private...) live in the database, never in this
 * public repo. This script moves them once: it runs the stored file out of
 * sight (no styles, nothing shown, nothing saved), reads its words and pages,
 * and sends them to contentUrl. If the year's tasks aren't stored yet it
 * sends those too (tasksUrl), as planner-host.js did.
 *
 * Nothing here is specific to Glad's words: pages are read by drawing the
 * file's own tabs and marking the parts that change (a job switch, the
 * month outcomes, the Private numbers) so planner.js can keep them live.
 * window.PlannerImport.run(cfg) resolves with the content, or rejects.
 */
(function () {
  "use strict";

  // Same patches as planner-host.js, so the file can hand over its tasks.
  var PATCHES = [
    ["const E=doc('edits').e||{},A=doc('edits').a||{};",
     "const E=GC.raw?{}:doc('edits').e||{},A=GC.raw?{}:doc('edits').a||{};"],
    ["const working=s=>{const j=doc('set').job||'plan';",
     "const working=s=>{const j=GC.job||doc('set').job||'plan';"]
  ];
  // GC.get reads any of the file's own names (direct eval sees its scope).
  var TAIL = "\n;GC.get=function(n){return eval(n)};" +
    "GC.base=function(job){GC.raw=1;GC.job=job;memo=null;try{return plan()}finally{GC.raw=0;GC.job=null;memo=null}};";

  function count(text, piece) { return text.split(piece).length - 1; }

  function isCode(script) {
    var type = (script.getAttribute("type") || "").trim().toLowerCase();
    return !type || type === "text/javascript" || type === "application/javascript";
  }

  // Run the file in a hidden shadow root and hand back its names.
  function sandbox(text) {
    var parsed = new DOMParser().parseFromString(text, "text/html");
    var holder = document.createElement("div");
    holder.hidden = true;
    holder.setAttribute("aria-hidden", "true");
    document.body.appendChild(holder);
    var shadow = holder.attachShadow({ mode: "open" });
    var body = document.createElement("div");
    var code = [];
    Array.prototype.forEach.call(parsed.body.childNodes, function (node) {
      if (node.nodeName === "SCRIPT" && isCode(node)) { code.push(node.textContent); return; }
      if (node.nodeName === "STYLE") return;   // no burgundy, ever
      body.appendChild(document.importNode(node, true));
    });
    shadow.appendChild(body);
    var doc = new Proxy(document, {
      get: function (target, prop) {
        if (prop === "querySelector" || prop === "querySelectorAll" || prop === "getElementById" ||
            prop === "addEventListener" || prop === "removeEventListener") {
          return shadow[prop].bind(shadow);
        }
        if (prop === "activeElement") return body;
        if (prop === "body") return body;
        var value = Reflect.get(target, prop);
        return typeof value === "function" ? value.bind(target) : value;
      }
    });
    var main = -1;
    code.forEach(function (src, i) { if (main < 0 && src.indexOf("function plan(){") >= 0) main = i; });
    if (main < 0) throw new Error("no plan()");
    var src = code[main];
    PATCHES.forEach(function (p) { if (count(src, p[0]) === 1) src = src.split(p[0]).join(p[1]); });
    code[main] = src + TAIL;
    // The file must not reach the database or the connector from here.
    var savedClaude = window.claude;
    window.claude = undefined;
    var GC = {};
    try {
      code.forEach(function (s) { new Function("document", "GC", s).call(window, doc, GC); }); // eslint-disable-line no-new-func
    } finally {
      window.claude = savedClaude;
    }
    if (typeof GC.get !== "function") throw new Error("file did not run");
    return { GC: GC, shadow: shadow, holder: holder };
  }

  function clone(x) { return x === undefined ? undefined : JSON.parse(JSON.stringify(x)); }
  function opt(get, name) { try { return clone(get(name)); } catch (e) { return undefined; } }

  function frag(html) {
    var d = document.createElement("div");
    d.innerHTML = html;
    return d;
  }

  function slot(el, name) {
    var box = el && (el.closest(".card") || el);
    if (!box) return;
    var s = document.createElement("div");
    s.setAttribute("data-slot", name);
    box.replaceWith(s);
  }

  function setState(get, docs) {
    var S = get("S");
    Object.keys(S).forEach(function (k) { delete S[k]; });
    Object.keys(docs || {}).forEach(function (k) { S[k] = clone(docs[k]); });
    get("memo=null");
  }

  function read(text) {
    var box = sandbox(text);
    var get = box.GC.get, root = box.shadow;
    try {
      setState(get, {});
      var c = { version: 1 };
      var h1 = root.querySelector("header h1");
      c.title = h1 ? h1.textContent.trim() : "";
      var YEAR = get("YEAR");
      get("dots()");
      var lead = root.getElementById("lead");
      c.lead = lead ? lead.textContent.split(" You've shown up")[0].trim() : "";
      var dots = root.querySelectorAll("#dots i");
      var skip = root.querySelectorAll("#dots i.x").length;
      c.milestones = [];
      Array.prototype.forEach.call(dots, function (d, i) {
        if (d.classList.contains("m") && YEAR[i - skip]) c.milestones.push(YEAR[i - skip]);
      });

      c.areas = opt(get, "AREAS") || {};
      c.months = opt(get, "MONTHS") || [];
      c.days = opt(get, "DAYS") || {};
      c.accts = opt(get, "ACCTS") || [];
      c.main = opt(get, "MAIN") || [];
      c.jobn = opt(get, "JOBN") || [];
      c.tools = opt(get, "TOOLS") || {};
      c.goals = opt(get, "GOALS") || [];
      c.priv = opt(get, "PRIV") || {};
      c.weeks = {};
      var W = get("WEEKS");
      Object.keys(W).forEach(function (w) { c.weeks[w] = { theme: W[w].theme, top: W[w].top }; });
      c.events = {};
      var events = get("events");
      YEAR.forEach(function (s) { var e = events(s); if (e && e.length) c.events[s] = e.slice(); });

      var V = get("V");
      // The goal strip on "This week": label and words; the number is live.
      c.strip = [];
      frag(V.week()).querySelectorAll(".gs span").forEach(function (sp) {
        var b = sp.querySelector("b");
        var label = b ? b.textContent : "";
        var rest = sp.textContent.slice(label.length);
        var m = rest.match(/^0(?=\D)/);
        c.strip.push([label, m ? rest.slice(1) : rest, !!m]);
      });

      c.pages = {};
      var year = frag(V.year());
      slot(year.querySelector('[data-go="calendar"]'), "outcomes");
      year.querySelectorAll("[data-job]").forEach(function (b, i) { if (i === 0) slot(b, "jobbox"); });
      year.querySelectorAll('[data-slot="jobbox"] ~ .card [data-job]').forEach(function (b) { slot(b, "jobbox"); });
      c.pages.year = year.innerHTML;
      if (V.goals) c.pages.goals = goalsPage(V, c);
      ["doors", "ideas", "tools"].forEach(function (v) { if (V[v]) c.pages[v] = V[v](); });
      if (V["private"]) c.pages["private"] = privatePage(V, get);
      return c;
    } finally {
      setState(get, {});
      box.holder.remove();
    }
  }

  // Goals: the goal cards, the hours card and the count of goals stay live,
  // because goals added on the site (planner_goals) join or replace them.
  function goalsPage(V, c) {
    var g = frag(V.goals());
    var cards = Array.prototype.filter.call(g.children, function (el) {
      return el.classList.contains("card") && el.querySelector(":scope > .row > .tag");
    });
    cards.forEach(function (el, i) {
      if (i === 0) { var s = document.createElement("div"); s.setAttribute("data-slot", "goals"); el.replaceWith(s); }
      else el.remove();
    });
    c.hours = [];
    var rows = g.querySelectorAll(".hb");
    if (rows.length) {
      rows.forEach(function (r) {
        var sp = r.querySelectorAll("span");
        c.hours.push([sp[0].textContent, parseFloat(sp[sp.length - 1].textContent) || 0]);
      });
      var box = rows[0].closest(".card");
      var s2 = document.createElement("div");
      s2.setAttribute("data-slot", "hours");
      // Keep the note under the bars.
      box.querySelectorAll(".hb").forEach(function (r) { r.remove(); });
      box.insertBefore(s2, box.firstChild);
    }
    var words = /\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)(\s+goals\b)/i;
    g.querySelectorAll("h2").forEach(function (h) {
      if (words.test(h.innerHTML)) h.innerHTML = h.innerHTML.replace(words, '<span data-live="howmany">$1</span>$2');
    });
    return g.innerHTML;
  }

  // Private: mark the numbers that follow what Glad types (months covered,
  // freedom number) and the days-left countdown, so planner.js keeps them live.
  function privatePage(V, get) {
    var a = frag(V["private"]());
    setState(get, { set: { need: "1000", cash: "1500" } });
    var b = frag(V["private"]());
    setState(get, {});
    var ca = a.querySelectorAll(".card"), cb = b.querySelectorAll(".card");
    if (ca.length === cb.length) {
      Array.prototype.forEach.call(ca, function (card, i) {
        // Boxes Glad types in are filled from her answers by planner.js.
        if (card.innerHTML === cb[i].innerHTML || card.querySelector("input,textarea,select")) return;
        var tpl = cb[i].innerHTML
          .split("300,000").join("{inv}")
          .split("1,000").join("{need}")
          .split("50%").join("{pct}%")
          .split("1.5").join("{cov}");
        card.setAttribute("data-live", "money");
        card.setAttribute("data-empty", card.innerHTML);
        card.setAttribute("data-full", tpl);
      });
    }
    var today = get("now()"), add = get("add");
    a.querySelectorAll(".big").forEach(function (big) {
      var m = big.textContent.trim().match(/^(\d+) days$/);
      if (m && !big.closest("[data-live]")) {
        big.setAttribute("data-live", "until");
        big.setAttribute("data-until", add(today, +m[1]));
      }
    });
    return a.innerHTML;
  }

  function post(url, csrf, name, data) {
    var form = new FormData();
    form.append("csrf_token", csrf);
    form.append("data", new Blob([JSON.stringify(data)], { type: "application/json" }), name);
    return fetch(url, {
      method: "POST", credentials: "same-origin", body: form,
      headers: { "X-Requested-With": "fetch" }
    }).then(function (r) { if (!r.ok) throw new Error("save " + r.status); return r.json(); });
  }

  function run(cfg, needTasks) {
    return fetch(cfg.fileUrl, { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { if (!r.ok) throw new Error("file " + r.status); return r.text(); })
      .then(function (text) {
        var content = read(text);
        var jobs = null;
        if (needTasks) {
          var box = sandbox(text);
          try {
            setState(box.GC.get, {});
            jobs = { working: box.GC.base("working"), search: box.GC.base("search") };
          } finally { box.holder.remove(); }
        }
        var first = jobs ? post(cfg.tasksUrl, cfg.csrf, "tasks.json", jobs) : Promise.resolve();
        return first.then(function () { return post(cfg.contentUrl, cfg.csrf, "content.json", content); })
          .then(function () { return content; });
      });
  }

  window.PlannerImport = { run: run, read: read };
})();
