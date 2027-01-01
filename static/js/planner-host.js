/* 2027 Planner host (/gc-admin/planner).
 *
 * The planner is one HTML file Glad uploads (kept in the database, never in
 * this public repo). It was built as a Claude artifact, so it asks
 * window.claude for a database, a user id and the Glad.Codes connector. This
 * script gives it those from this site instead:
 *   - db:   ticks, edits and the Private tab -> /gc-admin/planner/state
 *   - user: one fixed id (only Glad signs in here)
 *   - mcp:  list_applications -> the "applied" counts from the job tracker
 * and draws the planner inside a shadow root, so its styles and the admin's
 * never touch, with static/css/planner-theme.css on top for the site colours.
 *
 * Tasks (Jan 2027): the planner used to work out every day's tasks itself.
 * patchPlanner() changes only that step, so the tasks come from this site's
 * database (tasksUrl) and everything else in the planner works as before.
 * The first time (nothing stored yet) the planner's own year is sent there
 * once, for both sides of its job switch. If the file ever changes so the
 * patch doesn't fit, the planner simply runs as it always did.
 * No admin URL is written here: they come from data-* on #planner-root.
 */
(function () {
  "use strict";
  var host = document.getElementById("planner-root");
  if (!host) return;
  var cfg = host.dataset;

  function say(text) {
    var p = host.querySelector(".planner-loading");
    if (p) p.textContent = text;
  }

  function loadState() {
    return fetch(cfg.stateUrl, { credentials: "same-origin", cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("state " + r.status);
      return r.json();
    });
  }

  function saveDoc(key, data) {
    var body = new URLSearchParams();
    body.set("csrf_token", cfg.csrf);
    body.set("data", JSON.stringify(data));
    return fetch(cfg.saveUrl.replace("KEY", encodeURIComponent(key)), {
      method: "POST", credentials: "same-origin", body: body,
      headers: { "X-Requested-With": "fetch" }
    }).then(function (r) {
      if (!r.ok) throw new Error("save " + r.status);
    });
  }

  // ----- what the planner used to get from the Claude artifact -----
  var listeners = [];
  function publish(state) {
    var docs = state.docs || {};
    var snap = {
      metadata: { fromCache: false },
      docs: Object.keys(docs).map(function (id) {
        return { id: id, data: function () { return docs[id]; } };
      })
    };
    listeners.forEach(function (l) { try { l(snap); } catch (e) { console.error(e); } });
  }
  function refresh() {
    return loadState().then(function (s) { publish(s); return s; });
  }

  var db = {
    collection: function () {
      return {
        onSnapshot: function (onData, onError) {
          listeners.push(onData);
          refresh().catch(function (e) { if (onError) onError(e); });
          return function () { listeners = listeners.filter(function (l) { return l !== onData; }); };
        },
        doc: function (key) {
          return { set: function (data) { return saveDoc(key, data); } };
        }
      };
    }
  };
  var user = { id: function () { return Promise.resolve("glad"); } };
  var mcp = {
    watchTool: function (server, tool, args, onEvent, opts) {
      if (tool !== "list_applications") return function () {};
      function tick() {
        loadState().then(function (s) {
          var applications = [];
          Object.keys(s.applied || {}).forEach(function (day) {
            for (var i = 0; i < s.applied[day]; i++) applications.push({ applied_on: day });
          });
          onEvent({ type: "data", result: { payload: { applications: applications } } });
        }).catch(function () {
          onEvent({ type: "error", error: { retryable: true } });
        });
      }
      tick();
      var every = (opts && opts.refetchInterval) || 120000;
      var timer = setInterval(tick, every);
      return function () { clearInterval(timer); };
    }
  };
  window.claude = {
    use: function (name) {
      return Promise.resolve({ db: db, user: user, mcp: mcp }[name] || null);
    }
  };
  // Coming back to the tab picks up devotions and applications saved meanwhile.
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible" && listeners.length) refresh().catch(function () {});
  });

  // ----- draw the planner inside a shadow root -----
  function scopeCss(css) {
    return css
      .replace(/:root\b/g, ":host")
      .replace(/(^|[{}\s,])html(?=\s*[{,:[.#>\s])/g, "$1:host")
      .replace(/(^|[{}\s,])body(?=\s*[{,:[.#>\s])/g, "$1.pl-body");
  }

  // ----- tasks from the database -----
  // Each piece must be found exactly once in the file, or nothing is changed.
  var PATCHES = [
    ["const E=doc('edits').e||{},A=doc('edits').a||{};",
     "const E=GC.raw?{}:doc('edits').e||{},A=GC.raw?{}:doc('edits').a||{};"],
    ["const working=s=>{const j=doc('set').job||'plan';",
     "const working=s=>{const j=GC.job||doc('set').job||'plan';"],
    ["let si=0,pi=0;",
     "if(GC.tasks){GC.tasks.forEach(b=>{if(!b.v||b.v===(working(b.d)?'W':'S'))push(b.id,b.d,b.t)})}else{let si=0,pi=0;"],
    ["push(id,s,x)})}", "push(id,s,x)})}}"]
  ];
  var BASE = "\n;GC.base=function(job){GC.raw=1;GC.job=job;memo=null;try{return plan()}finally{GC.raw=0;GC.job=null;memo=null}};";

  function count(text, piece) { return text.split(piece).length - 1; }

  function patchPlanner(src) {
    if (count(src, "function plan(){if(memo)return memo;") !== 1) return null;
    for (var i = 0; i < PATCHES.length; i++) if (count(src, PATCHES[i][0]) !== 1) return null;
    PATCHES.forEach(function (p) { src = src.split(p[0]).join(p[1]); });
    return src + BASE;
  }

  function loadTasks() {
    return fetch(cfg.tasksUrl, { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : { tasks: [] }; })
      .then(function (j) { return (j && j.tasks) || []; })
      .catch(function () { return null; });
  }

  function sendTasks(GC) {
    var year = {};
    try {
      ["working", "search"].forEach(function (job) { year[job] = GC.base(job); });
    } catch (e) {
      console.error("Planner tasks could not be read", e);
      return;
    }
    var form = new FormData();
    form.append("csrf_token", cfg.csrf);
    form.append("data", new Blob([JSON.stringify(year)], { type: "application/json" }), "tasks.json");
    fetch(cfg.tasksUrl, {
      method: "POST", credentials: "same-origin", body: form,
      headers: { "X-Requested-With": "fetch" }
    }).catch(function () {});
  }

  function isCode(script) {
    var type = (script.getAttribute("type") || "").trim().toLowerCase();
    return !type || type === "text/javascript" || type === "application/javascript";
  }

  function mount(text, tasks) {
    var parsed = new DOMParser().parseFromString(text, "text/html");
    var shadow = host.attachShadow({ mode: "open" });  // hides the "Opening..." line

    parsed.querySelectorAll("style").forEach(function (s) {
      var style = document.createElement("style");
      style.textContent = scopeCss(s.textContent);
      shadow.appendChild(style);
    });
    var theme = document.createElement("link");
    theme.rel = "stylesheet";
    theme.href = cfg.themeUrl;
    shadow.appendChild(theme);

    var body = document.createElement("div");
    body.className = "pl-body";
    var code = [];
    Array.prototype.forEach.call(parsed.body.childNodes, function (node) {
      if (node.nodeName === "SCRIPT" && isCode(node)) { code.push(node.textContent); return; }
      if (node.nodeName === "STYLE") return;
      body.appendChild(document.importNode(node, true));  // data blocks like #weeks stay inert
    });
    shadow.appendChild(body);

    // The planner talks to `document`; point the parts it uses at the shadow root.
    var doc = new Proxy(document, {
      get: function (target, prop) {
        if (prop === "querySelector" || prop === "querySelectorAll" || prop === "getElementById" ||
            prop === "addEventListener" || prop === "removeEventListener") {
          return shadow[prop].bind(shadow);
        }
        if (prop === "activeElement") return shadow.activeElement || body;
        if (prop === "body") return body;
        var value = Reflect.get(target, prop);
        return typeof value === "function" ? value.bind(target) : value;
      }
    });

    var GC = {};
    if (tasks && tasks.length) GC.tasks = tasks;
    var patched = false;
    code = code.map(function (src) {
      if (patched || src.indexOf("function plan(){") < 0) return src;
      var out = patchPlanner(src);
      if (out) { patched = true; return out; }
      return src;
    });

    function run() {
      code.forEach(function (src) {
        try {
          new Function("document", "GC", src).call(window, doc, GC);  // eslint-disable-line no-new-func
        } catch (e) {
          console.error("Planner script error", e);
        }
      });
      // Nothing stored yet (tasks is [], not null = couldn't ask): send the year once.
      if (patched && tasks && !tasks.length && typeof GC.base === "function") sendTasks(GC);
    }
    // Wait for the colours so the planner never flashes burgundy.
    theme.addEventListener("load", run, { once: true });
    theme.addEventListener("error", run, { once: true });
  }

  Promise.all([
    fetch(cfg.fileUrl, { credentials: "same-origin", cache: "no-store" }).then(function (r) {
      if (!r.ok) throw new Error("file " + r.status);
      return r.text();
    }),
    loadTasks()
  ])
    .then(function (both) { mount(both[0], both[1]); })
    .catch(function () { say("The planner couldn't open. Refresh the page to try again."); });
})();
