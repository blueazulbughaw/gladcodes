/* His Promises (the Faithfulness Journal): the heart's desires as bubbles
   floating around a beating red heart, answered life desires as small red
   hearts in the "Answered" row, closed doors (God answered differently) as
   silvered hearts with a door badge, and a thin silver-to-gold thread to
   whatever a closed door led to. (The small hearts keep the faith-star class names.)

   Data comes from the page (#faithData JSON; admin URLs in data-* on #faith),
   so this public file names no private URL. D3 (d3-force only) lays the
   bubbles out; GSAP does the heartbeat, orbit, bobbing, twinkle and the
   fly-up. Without D3 the page keeps its server-rendered list view; with
   prefers-reduced-motion the layout is computed once and drawn still. */
(function () {
  "use strict";

  const root = document.getElementById("faith");
  const dataEl = document.getElementById("faithData");
  if (!root || !dataEl) return;

  let data = JSON.parse(dataEl.textContent);
  const desireUrl = root.dataset.desireUrl;
  const csrf = root.dataset.csrf;
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const phoneQuery = window.matchMedia("(max-width: 860px)");
  const d3 = window.d3;
  const gsap = reduce ? null : window.gsap;  // no motion at all when reduced
  const SVGNS = "http://www.w3.org/2000/svg";
  const SEEN_KEY = "gc-faith-seen";
  const ORBIT_SECONDS = 90;
  // Lucide "door-open", inline because Lucide only draws icons present at load.
  const DOOR_PATHS = ["M11 20H2", "M11 4.562v16.157a1 1 0 0 0 1.242.97L19 20V5.562a2 2 0 0 0-1.515-1.94l-4-1A2 2 0 0 0 11 4.561z",
                      "M11 4H8a2 2 0 0 0-2 2v14", "M14 12h.01", "M22 20h-3"];

  const $ = (id) => document.getElementById(id);
  const stage = $("faithStage");
  const nodesEl = $("faithNodes");
  const linesEl = $("faithLines");
  const heartEl = $("faithHeart");
  const heartSvg = heartEl.querySelector(".faith-heart-svg");
  const ring = heartEl.querySelector(".faith-heart-ring");
  const listSection = $("faithList");
  const listToggle = $("faithListToggle");
  const moreBtn = $("faithMore");
  const panel = $("faithPanel");
  const panelBody = $("faithPanelBody");
  const scrim = $("faithScrim");

  // ---------- small helpers ----------

  function h(tag, attrs, children) {
    const el = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === null || v === undefined || v === false) return;
      if (k === "text") el.textContent = v;
      else if (k === "class") el.className = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    });
    (children || []).forEach((c) => c && el.appendChild(typeof c === "string" ? document.createTextNode(c) : c));
    return el;
  }
  const svg = (tag, attrs) => {
    const el = document.createElementNS(SVGNS, tag);
    Object.entries(attrs || {}).forEach(([k, v]) => el.setAttribute(k, v));
    return el;
  };
  const day = (iso) => new Date(iso + "T00:00:00");
  const fmtDay = (iso) => day(iso).toLocaleDateString([], { weekday: "short", month: "short", day: "numeric", year: "numeric" });
  const fmtMonth = (iso) => day(iso).toLocaleDateString([], { month: "long", year: "numeric" });
  const fmtLong = (iso) => day(iso).toLocaleDateString([], { month: "long", day: "numeric", year: "numeric" });
  const todayIso = () => data.today || new Date().toISOString().slice(0, 10);
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const rand = (a, b) => a + Math.random() * (b - a);
  const byId = () => new Map(data.desires.map((d) => [d.id, d]));

  function label(d) {
    if (d.status === "closed") {
      return [d.title, "closed door", "God answered differently", d.closed_at ? fmtMonth(d.closed_at) : null]
        .filter(Boolean).join(", ");
    }
    const parts = [d.title, d.kind === "daily" ? "daily ask" : "life desire", `prayed ${plural(d.times_prayed, "time")}`,
                   `want level ${d.want}`];
    if (d.status === "answered") parts.push("answered");
    else if (d.status === "paused") parts.push("paused");
    if (d.kind === "daily" && d.times_answered) parts.push(`answered ${plural(d.times_answered, "time")}`);
    return parts.join(", ");
  }

  function wantHearts(n) {
    const wrap = h("span", { class: "faith-hearts", "aria-label": `want level ${n} of 5` });
    for (let i = 1; i <= 5; i++) wrap.appendChild(h("span", { class: i <= n ? "is-on" : "", "aria-hidden": "true", text: "♥" }));
    return wrap;
  }

  // ---------- fly-up memory ----------

  function seenIds() {
    try {
      const raw = localStorage.getItem(SEEN_KEY);
      return raw === null ? null : new Set(JSON.parse(raw));
    } catch (_) { return null; }
  }
  function markSeen(ids) {
    const seen = seenIds() || new Set();
    ids.forEach((id) => seen.add(id));
    try { localStorage.setItem(SEEN_KEY, JSON.stringify([...seen])); } catch (_) {}
  }

  // ---------- list view (also the screen-reader and no-D3 fallback) ----------

  function renderList() {
    listSection.textContent = "";
    if (!data.desires.length) {
      listSection.appendChild(h("p", { class: "faith-list-empty",
        text: "Your heart's desires will gather here as you pray. Claude Duet adds them when it saves a prayer." }));
      return;
    }
    const ol = h("ol", { class: "faith-list-items" });
    let closedHead = false;
    data.desires.forEach((d) => {  // server order: praying, answered, then closed doors
      const closed = d.status === "closed";
      if (closed && !closedHead) {
        closedHead = true;
        ol.appendChild(h("li", { class: "faith-list-group", text: "Closed doors" }));
      }
      const meta = closed ? `Closed door${d.closed_at ? ` · ${fmtLong(d.closed_at)}` : ""} · prayed ${d.times_prayed}`
        : `${d.kind === "daily" ? "Daily ask" : "Life desire"} · prayed ${d.times_prayed} · answered ${d.times_answered}` +
          (d.status === "paused" ? " · paused" : "");
      ol.appendChild(h("li", {}, [h("button", { type: "button", class: `faith-list-row${closed ? " is-closed" : ""}`, "data-id": d.id }, [
        wantHearts(d.want),
        h("span", { class: "faith-list-title", text: (d.status === "answered" ? "❤️ " : closed ? "🚪 " : "") + d.title }),
        h("span", { class: "faith-list-meta", text: meta }),
      ])]));
    });
    listSection.appendChild(ol);
  }

  listSection.addEventListener("click", (e) => {
    const row = e.target.closest(".faith-list-row");
    if (row) openPanel(Number(row.dataset.id), row);
  });

  function setListView(on) {
    listToggle.setAttribute("aria-pressed", on ? "true" : "false");
    listSection.hidden = !on;
    stage.hidden = on;
    if (!on) build();
  }

  // ---------- the scene ----------

  const scene = { nodes: [], byId: new Map(), sim: null, tweens: [], orbit: 0, geo: null, positions: new Map() };
  let flying = false;

  const starsPerRow = (W, phone) => Math.max(3, Math.floor((W - 40) / (phone ? 74 : 110)));

  function geometry(starCount) {
    const W = stage.clientWidth, H = stage.clientHeight;
    const phone = phoneQuery.matches;
    const rows = Math.max(1, Math.ceil(starCount / starsPerRow(W, phone)));
    const skyH = Math.max(phone ? 96 : 104, phone ? H * 0.21 : 0, 44 + rows * (phone ? 46 : 54));
    const cx = W / 2, cy = skyH + (H - skyH) / 2;
    const heart = Math.max(64, Math.min(150, Math.min(W, H - skyH) * 0.2));
    const dailyR = phone ? 20 : 30;
    // Desktop: wide enough that the two-line caption under the heart sits
    // inside the ring. Phones: the caption moves to the bottom of the stage.
    // The ring is an ellipse: the caption is wider than it is tall.
    const ringR = phone ? heart * 0.5 + dailyR + 16 : heart * 0.45 + dailyR + 72;
    const ringRx = phone ? ringR : ringR * 1.18, ringRy = phone ? ringR : ringR * 0.94;
    return { W, H, phone, skyH, cx, cy, heart, dailyR, ringRx, ringRy,
             cap: phone ? 18 : 40, bubble: (want) => (phone ? 16 : 26) + want * (phone ? 4 : 6.5) };
  }

  function killMotion() {
    if (scene.sim) scene.sim.stop();
    scene.tweens.forEach((t) => t.kill());
    scene.tweens = [];
  }

  function remember() {
    scene.nodes.forEach((n) => { if (n.type === "life") scene.positions.set(n.id, { x: n.x, y: n.y }); });
  }

  // Big enough to read, small enough that the title fits on two lines
  // (Space Grotesk letters average a little over half an em wide).
  function labelSize(title, r, phone) {
    const inner = 2 * r * 0.78;
    const fits = (2 * 0.8 * inner) / (0.58 * Math.max(4, title.length));
    const word = inner / (0.62 * Math.max(...title.split(/\s+/).map((w) => w.length), 1));  // no word split
    return Math.round(Math.max(phone ? 9 : 10, Math.min(r * (phone ? 0.4 : 0.36), fits, word)));
  }

  function makeBubble(d, r, type, g) {
    const el = h("button", {
      type: "button", class: `faith-node faith-bubble faith-bubble--${type}${d.status === "paused" ? " is-paused" : ""}`,
      "data-id": d.id, "data-kind": d.kind, "aria-label": label(d),
      style: `width:${2 * r}px;height:${2 * r}px;font-size:${labelSize(d.title, r, g.phone)}px`,
    });
    const face = h("span", { class: "faith-bubble-face" }, [h("span", { class: "faith-bubble-label", text: d.title })]);
    if (type === "daily" && d.times_answered) {
      const sparks = h("span", { class: "faith-sparks", "aria-hidden": "true" });
      if (d.times_answered <= 7) for (let i = 0; i < d.times_answered; i++) sparks.appendChild(h("i"));
      else sparks.textContent = `✦ ${d.times_answered}`;
      face.appendChild(sparks);
      el.appendChild(h("span", { class: "faith-tip", "aria-hidden": "true", text: `Answered ${plural(d.times_answered, "time")}` }));
    }
    if (d.particular_answers && d.status !== "answered") {
      face.appendChild(h("span", { class: "faith-praise-dot", "aria-hidden": "true", text: "✦" }));
    }
    el.appendChild(h("span", { class: "faith-bob" }, [face]));
    return el;
  }

  function makeStar(d) {
    const icon = h("span", { class: "faith-shell", "aria-hidden": "true", text: "❤️" });
    const closed = d.status === "closed";
    const el = h("button", { type: "button", class: `faith-node faith-star${closed ? " faith-star--closed" : ""}`,
                             "data-id": d.id, "aria-label": label(d) }, [
      h("span", { class: "faith-twinkle" }), h("span", { class: "faith-star-label", text: d.title }),
    ]);
    el.firstChild.appendChild(icon);
    if (closed) {
      const door = svg("svg", { viewBox: "0 0 24 24", class: "faith-door", "aria-hidden": "true" });
      DOOR_PATHS.forEach((path) => door.appendChild(svg("path", { d: path })));
      el.firstChild.appendChild(door);
    }
    if (d.particular_answers) el.firstChild.appendChild(h("span", { class: "faith-praise-dot", "aria-hidden": "true", text: "✦" }));
    return el;
  }

  const place = (n) => { n.el.style.transform = `translate(${n.x - n.r}px, ${n.y - n.r}px)`; };

  const starOf = (id) => (scene.stars || []).find((s) => s.id === id);

  function drawThreads() {
    const lines = linesEl.querySelectorAll(".faith-thread");
    lines.forEach((line) => {
      const a = scene.byId.get(Number(line.dataset.a)), b = scene.byId.get(Number(line.dataset.b));
      if (!a || !b) return;
      line.setAttribute("x1", a.x); line.setAttribute("y1", a.y);
      line.setAttribute("x2", b.x); line.setAttribute("y2", b.y);
    });
    // Closed door (its silver star) -> where it led (a star, a bubble or a daily ask).
    linesEl.querySelectorAll(".faith-redirect").forEach((line) => {
      const a = starOf(Number(line.dataset.from)), to = Number(line.dataset.to);
      const b = scene.byId.get(to) || starOf(to);
      if (!a || !b) return;
      [["x1", a.x], ["y1", a.y], ["x2", b.x], ["y2", b.y]].forEach(([k, v]) => {
        line.setAttribute(k, v);
        line.gradient.setAttribute(k, v);
      });
    });
  }

  function lightRedirects(id, on) {
    linesEl.querySelectorAll(".faith-redirect").forEach((line) => {
      if (Number(line.dataset.from) === id || Number(line.dataset.to) === id) line.classList.toggle("is-lit", on);
    });
  }

  function placeDaily() {
    const g = scene.geo, daily = scene.nodes.filter((n) => n.type === "daily");
    daily.forEach((n, i) => {
      const a = scene.orbit + (i / daily.length) * Math.PI * 2 - Math.PI / 2;
      n.x = g.cx + g.ringRx * Math.cos(a);
      n.y = g.cy + g.ringRy * Math.sin(a);
      place(n);
    });
  }

  function tick() {
    const g = scene.geo;
    scene.nodes.forEach((n) => {
      if (n.type !== "life") return;
      n.x = Math.max(n.r + 4, Math.min(g.W - n.r - 4, n.x));
      n.y = Math.max(g.skyH + n.r, Math.min(g.H - n.r - (g.phone ? 40 : 4), n.y));
      place(n);
    });
    drawThreads();
  }

  function build() {
    if (stage.hidden) return;
    remember();
    killMotion();
    nodesEl.textContent = "";
    linesEl.textContent = "";
    const closedDoors = data.desires.filter((d) => d.status === "closed");
    const g = scene.geo = geometry(data.answered.length + closedDoors.length);
    linesEl.setAttribute("viewBox", `0 0 ${g.W} ${g.H}`);
    heartEl.style.cssText = `width:${g.heart}px;height:${g.heart * 0.9}px;left:${g.cx - g.heart / 2}px;top:${g.cy - g.heart * 0.45}px`;
    $("faithCaption").style.top = g.phone ? "" : `${g.cy + g.heart * 0.45 + 6}px`;
    $("faithEmpty").hidden = data.desires.length > 0;

    // Answered life desires. New ones (not seen on this device yet) start in
    // the orbit and fly up once the layout settles.
    const seen = seenIds();
    const answered = data.answered.slice().sort((a, b) => (a.answered_at || "").localeCompare(b.answered_at || ""));
    const closedSorted = closedDoors.slice().sort((a, b) => (a.closed_at || "").localeCompare(b.closed_at || ""));
    const skyAll = [...answered, ...closedSorted];
    let fresh = [];
    if (seen === null || !gsap) markSeen(skyAll.map((d) => d.id));
    else fresh = skyAll.filter((d) => !seen.has(d.id));
    const freshIds = new Set(fresh.map((d) => d.id));

    const life = data.desires.filter((d) => d.kind === "life" && d.status !== "answered" && d.status !== "closed");
    const shownLife = life.slice(0, g.cap);
    const daily = data.desires.filter((d) => d.kind === "daily").slice(0, g.phone ? 8 : 14);
    const hidden = life.length - shownLife.length + data.desires.filter((d) => d.kind === "daily").length - daily.length;
    moreBtn.hidden = hidden <= 0;
    moreBtn.textContent = `+ ${hidden} more`;

    // Distance from the heart comes from the score: the more fervent, the
    // closer. Targets lie on ellipses so the bubbles use the stage's width.
    const gap = g.dailyR + 10;
    const outerX = g.W / 2 - 8, outerY = (g.H - g.skyH) / 2 - (g.phone ? 24 : 8);
    scene.nodes = [];
    [...shownLife, ...fresh].forEach((d) => {
      const r = d.status === "paused" ? g.bubble(1) * 0.8 : g.bubble(d.want);
      const t = d.status === "paused" ? 1 : 1 - d.raw;
      // Just outside the daily ring (where the stage allows) out to the edge.
      const inX = g.ringRx + gap + r, inY = Math.min(g.ringRy + gap + r, Math.max(g.ringRy, outerY - r));
      const ax = inX + t * Math.max(0, outerX - r - inX), ay = inY + t * Math.max(0, outerY - r - inY);
      const prev = scene.positions.get(d.id);
      const a = rand(0, Math.PI * 2);
      scene.nodes.push({ id: d.id, d, r, ax, ay, inX, inY, type: "life", fresh: freshIds.has(d.id),
                         x: prev ? prev.x : g.cx + ax * Math.cos(a), y: prev ? prev.y : g.cy + ay * Math.sin(a) });
    });
    daily.forEach((d) => scene.nodes.push({ id: d.id, d, r: g.dailyR + (g.phone ? 0 : d.want), type: "daily", x: g.cx, y: g.cy }));
    scene.byId = new Map(scene.nodes.map((n) => [n.id, n]));
    scene.nodes.forEach((n) => { n.el = makeBubble(n.d, n.r, n.type, g); nodesEl.appendChild(n.el); place(n); });

    // Stars in the Answered sky, in rows.
    const stars = skyAll;  // gold stars, then the silver closed doors
    $("faithSkyEmpty").hidden = stars.length > 0;
    const perRow = starsPerRow(g.W, g.phone);
    scene.stars = stars.map((d, i) => {
      const row = Math.floor(i / perRow), inRow = Math.min(perRow, stars.length - row * perRow);
      const col = i % perRow, step = (g.W - 40) / inRow;
      const s = { id: d.id, d, r: g.phone ? 13 : 16, x: 20 + step * (col + 0.5), y: 52 + row * (g.phone ? 46 : 54) };
      s.el = makeStar(d);
      if (freshIds.has(d.id)) s.el.style.opacity = "0";
      nodesEl.appendChild(s.el);
      place(s);
      return s;
    });

    // Faint threads between desires often prayed together.
    data.connections.forEach((c) => {
      if (scene.byId.has(c.a) && scene.byId.has(c.b)) {
        linesEl.appendChild(svg("line", { class: "faith-thread", "data-a": c.a, "data-b": c.b }));
      }
    });

    // Silver-to-gold threads: where a closed door led.
    const defs = svg("defs");
    linesEl.appendChild(defs);
    (data.redirects || []).forEach((r, i) => {
      if (!starOf(r.from) || !(scene.byId.has(r.to) || starOf(r.to))) return;
      const grad = svg("linearGradient", { id: `faithRedirect${i}`, gradientUnits: "userSpaceOnUse" });
      grad.appendChild(svg("stop", { offset: "0", class: "faith-redirect-from" }));
      grad.appendChild(svg("stop", { offset: "1", class: "faith-redirect-to" }));
      defs.appendChild(grad);
      const line = svg("line", { class: `faith-redirect${freshIds.has(r.from) ? " is-waiting" : ""}`,
                                 "data-from": r.from, "data-to": r.to, stroke: `url(#faithRedirect${i})` });
      line.gradient = grad;
      linesEl.appendChild(line);
    });

    placeDaily();
    drawThreads();
    const lifeNodes = scene.nodes.filter((n) => n.type === "life");
    scene.sim = d3.forceSimulation(lifeNodes)
      .force("radial", (alpha) => lifeNodes.forEach((n) => {  // forceRadial, on an ellipse
        const a = Math.atan2(n.y - g.cy, n.x - g.cx);
        n.vx += (g.cx + n.ax * Math.cos(a) - n.x) * 0.9 * alpha;
        n.vy += (g.cy + n.ay * Math.sin(a) - n.y) * 0.9 * alpha;
      }))
      .force("collide", d3.forceCollide((n) => n.r + 6).iterations(2))
      .force("center", d3.forceCenter(g.cx, g.cy).strength(0.05))
      .alphaDecay(0.035)
      .stop();
    // Daily asks sit on their ring; keep the floaters off it.
    scene.sim.force("ring", () => lifeNodes.forEach((n) => {
      const dx = n.x - g.cx, dy = n.y - g.cy;
      const k = Math.hypot(dx / n.inX, dy / n.inY);
      if (k < 1) { const a = Math.atan2(dy / n.inY, dx / n.inX); n.x = g.cx + n.inX * Math.cos(a); n.y = g.cy + n.inY * Math.sin(a); }
    }));

    if (!gsap) {
      scene.sim.tick(300);  // a still picture, computed at once
      tick();
    } else {
      scene.sim.on("tick", tick).on("end", () => scene.sim.stop()).alpha(scene.positions.size ? 0.4 : 1).restart();
      scene.nodes.forEach((n) => scene.tweens.push(gsap.to(n.el.querySelector(".faith-bob"), {
        x: rand(-3, 3), y: rand(-6, 6), duration: rand(3, 6), yoyo: true, repeat: -1, ease: "sine.inOut", delay: rand(0, 2),
      })));
      scene.stars.forEach((s) => {
        const silver = s.d.status === "closed";
        scene.tweens.push(gsap.to(s.el.querySelector(".faith-twinkle"), {
          opacity: silver ? 0.8 : 0.6, scale: silver ? 0.95 : 0.88, duration: silver ? rand(3.2, 5) : rand(1.4, 2.8),
          yoyo: true, repeat: -1, ease: "sine.inOut", delay: rand(0, 2),
        }));
      });
      if (fresh.length && !flying) setTimeout(() => flyUp(fresh.map((d) => d.id)), 1400);
    }
    applyFilter();
  }

  // ---------- motion ----------

  function startHeart() {
    if (!gsap) return;
    gsap.set([heartSvg, ring], { transformOrigin: "50% 50%" });
    // Lub-dub every ~1.4 s, with a faint ring that spreads and fades.
    gsap.timeline({ repeat: -1, repeatDelay: 0.6 })
      .to(heartSvg, { scale: 1.06, duration: 0.12, ease: "power2.out" })
      .to(heartSvg, { scale: 1, duration: 0.14, ease: "power2.in" })
      .to(heartSvg, { scale: 1.035, duration: 0.1, ease: "power2.out" })
      .to(heartSvg, { scale: 1, duration: 0.2, ease: "power2.inOut" })
      .fromTo(ring, { scale: 0.85, opacity: 0.5 }, { scale: 1.7, opacity: 0, duration: 0.8, ease: "power1.out" }, 0);
    // Daily asks orbit once every ORBIT_SECONDS.
    gsap.ticker.add((_time, deltaMs) => {
      if (stage.hidden || !scene.geo) return;
      scene.orbit += (Math.min(deltaMs, 100) / 1000) * (Math.PI * 2 / ORBIT_SECONDS);
      placeDaily();
      drawThreads();
    });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) { gsap.globalTimeline.pause(); gsap.ticker.sleep(); }
      else { gsap.ticker.wake(); gsap.globalTimeline.resume(); }
    });
  }

  function strongBeat() {
    gsap.timeline().to(heartEl, { scale: 1.16, duration: 0.16, ease: "power2.out" })
      .to(heartEl, { scale: 1, duration: 0.7, ease: "elastic.out(1, 0.45)" });
  }

  function burst(x, y) {
    for (let i = 0; i < 12; i++) {
      const spark = h("span", { class: "faith-spark", "aria-hidden": "true" });
      spark.style.transform = `translate(${x}px, ${y}px)`;
      nodesEl.appendChild(spark);
      const a = (i / 12) * Math.PI * 2, dist = rand(22, 48);
      gsap.to(spark, { x: x + Math.cos(a) * dist, y: y + Math.sin(a) * dist, opacity: 0, scale: 0.4,
                       duration: rand(0.7, 1.1), ease: "power2.out", onComplete: () => spark.remove() });
    }
  }

  function normalBeat() {
    gsap.timeline().to(heartEl, { scale: 1.06, duration: 0.14, ease: "power2.out" })
      .to(heartEl, { scale: 1, duration: 0.3, ease: "power2.inOut" });
  }

  // A newly answered desire glows in its old place, flies up on a curve,
  // becomes a star with a burst of gold, and the heart beats once, harder.
  // A closed door goes gentler: a soft silver glow, a slower, lower curve,
  // a quiet shimmer instead of a burst, and one ordinary heartbeat.
  function flyUp(ids) {
    const id = ids.shift();
    const node = scene.byId.get(id), star = starOf(id);
    if (!node || !star) { markSeen([id]); if (ids.length) flyUp(ids); return; }
    flying = true;
    if (scene.sim) scene.sim.stop();
    const silver = node.d.status === "closed";
    const from = { x: node.x, y: node.y }, to = { x: star.x, y: star.y };
    const bend = silver ? 60 : 120, lift = silver ? 24 : 60;
    const ctrl = { x: (from.x + to.x) / 2 + (from.x < to.x ? -1 : 1) * bend, y: Math.min(from.y, to.y) - lift };
    const face = node.el.querySelector(".faith-bubble-face");
    const p = { t: 0 };
    gsap.timeline({ onComplete: () => {
      node.el.remove();
      scene.nodes = scene.nodes.filter((n) => n !== node);
      scene.byId.delete(id);
      linesEl.querySelectorAll(`[data-a="${id}"], [data-b="${id}"]`).forEach((l) => l.remove());
      if (silver) {
        gsap.fromTo(star.el, { opacity: 0, scale: 0.85 }, { opacity: 1, scale: 1, duration: 1.2, ease: "sine.out" });
        star.el.classList.add("is-shimmer");
        setTimeout(() => star.el.classList.remove("is-shimmer"), 2200);
        linesEl.querySelectorAll(`.faith-redirect[data-from="${id}"]`).forEach((l) => l.classList.remove("is-waiting"));
        normalBeat();
      } else {
        gsap.fromTo(star.el, { opacity: 0, scale: 0.4 }, { opacity: 1, scale: 1, duration: 0.6, ease: "back.out(2.2)" });
        burst(to.x, to.y);
        strongBeat();
      }
      markSeen([id]);
      flying = false;
      if (ids.length) setTimeout(() => flyUp(ids), 900);
    } })
      .to(face, silver ? { boxShadow: "0 0 0 5px rgba(197, 208, 218, .35), 0 0 26px 6px rgba(197, 208, 218, .6)",
                           borderColor: "#C5D0DA", duration: 1.1, ease: "sine.inOut" }
                       : { boxShadow: "0 0 0 6px rgba(233, 185, 73, .35), 0 0 34px 8px rgba(233, 185, 73, .55)",
                           borderColor: "#E9B949", duration: 0.7, ease: "sine.inOut" })
      .to(p, { t: 1, duration: silver ? 2.6 : 1.6, ease: silver ? "sine.inOut" : "power2.inOut", onUpdate: () => {
        const t = p.t, u = 1 - t;
        node.x = u * u * from.x + 2 * u * t * ctrl.x + t * t * to.x;
        node.y = u * u * from.y + 2 * u * t * ctrl.y + t * t * to.y;
        place(node);
        drawThreads();
      } })
      .to(node.el.querySelector(".faith-bob"), { scale: 0.35, opacity: 0.2, duration: silver ? 2.6 : 1.6, ease: "power2.in" }, "<");
  }

  // ---------- filters ----------

  function matches(el, filter, desires) {
    if (filter === "all") return true;
    const d = desires.get(Number(el.dataset.id));
    if (!d) return false;
    if (filter === "closed") return d.status === "closed";
    if (filter === "life") return d.kind === "life";
    if (filter === "daily") return d.kind === "daily";
    return d.status !== "closed" && (d.status === "answered" || d.times_answered > 0);  // answered
  }

  function applyFilter() {
    const filter = stage.dataset.filter, desires = byId();
    nodesEl.querySelectorAll(".faith-node").forEach((el) => {
      const on = matches(el, filter, desires);
      el.classList.toggle("is-dimmed", !on);
      el.tabIndex = on ? 0 : -1;
      el.setAttribute("aria-hidden", on ? "false" : "true");
    });
    linesEl.classList.toggle("is-dimmed", filter !== "all");
  }

  root.querySelectorAll(".faith-chips .faith-chip").forEach((chip) => chip.addEventListener("click", () => {
    root.querySelectorAll(".faith-chips .faith-chip").forEach((c) => c.setAttribute("aria-pressed", c === chip ? "true" : "false"));
    stage.dataset.filter = chip.dataset.filter;
    applyFilter();
  }));

  // A redirect thread brightens while either end is hovered, focused or tapped.
  ["mouseover", "focusin", "pointerdown"].forEach((type) => nodesEl.addEventListener(type, (e) => {
    const node = e.target.closest(".faith-node");
    if (node) lightRedirects(Number(node.dataset.id), true);
  }));
  ["mouseout", "focusout"].forEach((type) => nodesEl.addEventListener(type, (e) => {
    const node = e.target.closest(".faith-node");
    if (node && !node.contains(e.relatedTarget)) lightRedirects(Number(node.dataset.id), false);
  }));

  nodesEl.addEventListener("click", (e) => {
    const node = e.target.closest(".faith-node");
    if (node && !flying) openPanel(Number(node.dataset.id), node);
  });

  // ---------- detail panel ----------

  let panelId = null, opener = null;

  function focusables() {
    return [...panel.querySelectorAll("button, a[href], input, select, textarea, summary")]
      .filter((el) => !el.disabled && el.offsetParent !== null);
  }

  function openPanel(id, from) {
    panelId = id;
    opener = from;
    panelBody.textContent = "";
    panelBody.appendChild(h("p", { class: "admin-meta", text: "Loading…" }));
    panel.hidden = false;
    scrim.hidden = false;
    document.body.classList.add("faith-panel-open");
    $("faithPanelClose").focus();
    fetch(`${desireUrl}${id}.json`, { credentials: "same-origin" })
      .then((r) => { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then((story) => { if (panelId === id) renderPanel(story); })
      .catch(() => { panelBody.textContent = ""; panelBody.appendChild(h("p", { class: "admin-error", text: "Couldn't load this one. Try again." })); });
  }

  function closePanel() {
    panel.hidden = true;
    scrim.hidden = true;
    document.body.classList.remove("faith-panel-open");
    panelId = null;
    const back = opener && document.contains(opener) ? opener
      : root.querySelector(`[data-id="${opener && opener.dataset.id}"]`);
    if (back) back.focus();
  }

  $("faithPanelClose").addEventListener("click", closePanel);
  scrim.addEventListener("click", closePanel);
  panel.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); closePanel(); return; }
    if (e.key !== "Tab") return;
    const els = focusables();
    if (!els.length) return;
    const first = els[0], last = els[els.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  });

  function send(id, fields) {
    const body = new FormData();
    body.set("csrf_token", csrf);
    Object.entries(fields).forEach(([k, v]) => body.set(k, v));
    const error = panel.querySelector(".faith-panel-error");
    if (error) error.textContent = "";
    return fetch(`${desireUrl}${id}`, { method: "POST", body, credentials: "same-origin",
                                        headers: { "X-Requested-With": "fetch" } })
      .then((r) => r.json().catch(() => ({ ok: false })).then((res) => {
        if (!res.ok) throw new Error(res.error || "Not saved: check your connection.");
        data = res.data;
        refresh();
        panelId = res.desire.desire.id;
        renderPanel(res.desire);
      }))
      .catch((err) => { const el = panel.querySelector(".faith-panel-error"); if (el) el.textContent = err.message; });
  }

  function renderPanel(story) {
    const d = story.desire, id = d.id;
    panelBody.textContent = "";
    // A textarea so a long title wraps instead of being cut off; it grows to fit.
    const title = h("textarea", { class: "faith-panel-title", rows: 1, maxlength: 120, "aria-label": "Title" });
    title.value = d.title;
    const fit = () => { title.style.height = "auto"; title.style.height = `${title.scrollHeight}px`; };
    title.addEventListener("input", () => { title.value = title.value.replace(/[\r\n]+/g, " "); fit(); });
    title.addEventListener("change", () => { if (title.value.trim() && title.value.trim() !== d.title) send(id, { action: "update", title: title.value.trim() }); });
    title.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); title.blur(); } });
    requestAnimationFrame(fit);

    const kinds = h("div", { class: "faith-seg", role: "group", "aria-label": "Kind" }, [["life", "Life desire"], ["daily", "Daily ask"]].map(([k, text]) =>
      h("button", { type: "button", "aria-pressed": d.kind === k ? "true" : "false", text,
                    onclick: () => { if (d.kind !== k) send(id, { action: "update", kind: k }); } })));

    const hearts = h("div", { class: "faith-want-hearts", role: "group", "aria-label": "How much I want it" });
    for (let i = 1; i <= 5; i++) {
      hearts.appendChild(h("button", { type: "button", class: i <= d.want ? "is-on" : "", "aria-label": `Want level ${i}`,
                                       "aria-pressed": i === d.want ? "true" : "false", text: "♥",
                                       onclick: () => send(id, { action: "update", want: String(i) }) }));
    }
    const wantRow = h("div", { class: "faith-want" }, [h("span", { class: "faith-panel-label", text: "How much I want it" }), hearts,
      d.want_override ? h("button", { type: "button", class: "faith-linkbtn", text: "Reset to automatic",
                                       onclick: () => send(id, { action: "update", want: "auto" }) })
                      : h("span", { class: "faith-auto-tag", text: "automatic" })]);

    const closed = d.status === "closed";
    const statuses = d.kind === "daily" ? [["praying", "Praying"], ["paused", "Paused"]]
                                        : [["praying", "Praying"], ["paused", "Paused"], ["answered", "Answered"]];
    const status = h("select", { "aria-label": "Status" }, statuses.map(([v, text]) =>
      h("option", { value: v, selected: d.status === v, text })));
    status.addEventListener("change", () => send(id, { action: "update", status: status.value }));

    const since = d.first_prayed ? ` since ${fmtMonth(d.first_prayed)}` : "";
    const summary = `Prayed ${plural(d.times_prayed, "time")}${since} · Answered ${plural(d.times_answered, "time")}`;

    const timeline = h("ol", { class: "faith-timeline" });
    story.events.forEach((ev) => {
      if (ev.type === "prayer") {
        timeline.appendChild(h("li", { class: "faith-ev" }, [
          h("span", { class: "faith-ev-icon", "aria-hidden": "true", text: ev.icon }),
          h("a", { href: ev.url, text: fmtDay(ev.date) }),
          h("span", { class: "faith-ev-dots", "aria-label": `intensity ${ev.intensity} of 3`,
                      text: "●".repeat(ev.intensity) + "○".repeat(3 - ev.intensity) }),
        ]));
      } else if (ev.type === "closed") {
        timeline.appendChild(h("li", { class: "faith-ev faith-ev--closed" }, [
          h("span", { class: "faith-ev-icon", "aria-hidden": "true", text: ev.icon }),
          h("div", { class: "faith-silver-card" }, [
            h("p", { class: "faith-gold-head" }, [h("strong", { text: "Closed door" }), ` · ${fmtDay(ev.date)}`]),
          ]),
        ]));
      } else {
        timeline.appendChild(h("li", { class: "faith-ev faith-ev--answer" }, [
          h("span", { class: "faith-ev-icon", "aria-hidden": "true", text: ev.particular ? "❤️" : "✦" }),
          h("div", { class: "faith-gold-card" }, [
            h("p", { class: "faith-gold-head" }, [h("strong", { text: ev.particular ? "Answered, very particularly" : "Answered" }),
              " · ", h("a", { href: ev.url, text: fmtDay(ev.date) })]),
            ev.text ? h("p", { class: "faith-gold-text", text: ev.text }) : null,
            ev.note ? h("p", { class: "faith-gold-note", text: ev.note }) : null,
            h("button", { type: "button", class: "faith-linkbtn", text: "Unlink",
                          onclick: () => send(id, { action: "unlink", answer_id: String(ev.id) }) }),
          ]),
        ]));
      }
    });
    if (!story.events.length) timeline.appendChild(h("li", { class: "faith-ev admin-meta", text: "No prayers tagged yet." }));

    const others = data.desires.filter((o) => o.id !== id);
    const mergeSelect = h("select", { "aria-label": "Merge into" }, others.map((o) => h("option", { value: o.id, text: o.title })));
    const merge = others.length ? h("details", { class: "faith-merge" }, [
      h("summary", { text: "Same as another desire?" }),
      h("p", { class: "admin-meta", text: "Its prayers and answers move to the one you pick, and this name goes away." }),
      mergeSelect,
      h("button", { type: "button", class: "btn-secondary-admin", text: "Merge into it",
                    onclick: () => send(id, { action: "merge", merge_into_id: mergeSelect.value }) }),
    ]) : null;

    const goTo = (o) => h("button", { type: "button", class: "faith-linkbtn", text: o.title,
                                      onclick: () => openPanel(o.id, opener) });

    // Closed door: the date, her words, where it led, and Reopen.
    let closedCard = null;
    if (closed) {
      const pickList = h("datalist", { id: "faithLeadOptions" }, others.filter((o) => o.status !== "closed")
        .map((o) => h("option", { value: o.title })));
      const pick = h("input", { type: "search", list: "faithLeadOptions", placeholder: "Search your desires…",
                                "aria-label": "Where this door led" });
      const choose = () => {
        const match = others.find((o) => o.title.toLowerCase() === pick.value.trim().toLowerCase());
        if (match) send(id, { action: "redirect", redirected_to_id: String(match.id) });
        else if (pick.value.trim()) panel.querySelector(".faith-panel-error").textContent = "Pick one of your desires from the list.";
      };
      pick.addEventListener("change", choose);
      pick.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); choose(); } });
      closedCard = h("section", { class: "faith-closed", "aria-label": "Closed door" }, [
        h("p", { class: "faith-closed-head", text: `Closed door${d.closed_at ? ` · ${fmtLong(d.closed_at)}` : ""}` }),
        d.closed_words ? h("blockquote", { class: "faith-closed-words", text: d.closed_words }) : null,
        h("p", { class: "faith-closed-note", text: "God answered differently" }),
        d.led_to ? h("p", { class: "faith-closed-led" }, ["This door led to → ", goTo(d.led_to)]) : null,
        h("details", { class: "faith-merge faith-lead" }, [
          h("summary", { text: d.led_to ? "Change where it led" : "Set where it led" }),
          pickList, pick,
          d.led_to ? h("button", { type: "button", class: "faith-linkbtn", text: "Clear",
                                   onclick: () => send(id, { action: "redirect", redirected_to_id: "" }) }) : null,
        ]),
        h("button", { type: "button", class: "btn-secondary-admin", text: "Reopen (I'm praying for it again)",
                      onclick: () => send(id, { action: "update", status: "praying" }) }),
      ]);
    }

    // A praying life desire can be marked as a closed door, in her own words.
    let closeForm = null;
    if (!closed && d.kind === "life" && d.status !== "answered") {
      const date = h("input", { type: "date", value: todayIso(), max: todayIso(), required: true, "aria-label": "When" });
      const words = h("textarea", { rows: 3, required: true, maxlength: 20000 });
      const form = h("form", { class: "faith-close-form" }, [
        h("label", {}, [h("span", { class: "faith-panel-label", text: "When" }), date]),
        h("label", {}, [h("span", { class: "faith-panel-label", text: "In your words, what happened?" }), words]),
        h("button", { type: "submit", class: "btn-secondary-admin", text: "Mark as a closed door" }),
      ]);
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        if (!words.value.trim()) { words.focus(); return; }
        send(id, { action: "close", date: date.value, words: words.value });
      });
      closeForm = h("details", { class: "faith-merge faith-close" }, [h("summary", { text: "Mark as a closed door…" }), form]);
    }

    const cameAfter = (d.came_after || []).length
      ? h("p", { class: "faith-came-after" }, ["Came after a closed door: ",
          ...d.came_after.flatMap((o, i) => (i ? [", ", goTo(o)] : [goTo(o)]))])
      : null;

    [h("h2", { id: "faithPanelTitle", class: "visually-hidden", text: d.title }), title, closed ? null : kinds, wantRow,
     closed ? closedCard : h("label", { class: "faith-status" }, [h("span", { class: "faith-panel-label", text: "Status" }), status]),
     cameAfter,
     h("p", { class: "faith-summary", text: summary }),
     h("p", { class: "faith-panel-error", role: "alert" }),
     timeline, closeForm, merge].forEach((el) => el && panelBody.appendChild(el));
  }

  // ---------- start ----------

  function refresh() {
    const w = $("faithWaiting");
    w.hidden = !data.waiting;
    w.textContent = `${data.waiting} new ${data.waiting === 1 ? "entry is" : "entries are"} waiting. Tell Duet: “Update His Promises.”`;
    renderList();
    build();
  }

  if (!d3) return;  // CDN didn't load: the server-rendered list view stays

  stage.hidden = false;
  listSection.hidden = true;
  listToggle.hidden = false;
  listToggle.addEventListener("click", () => setListView(listToggle.getAttribute("aria-pressed") !== "true"));
  moreBtn.addEventListener("click", () => setListView(true));
  renderList();
  startHeart();
  build();
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { scene.positions.clear(); build(); }, 250);
  });
})();
