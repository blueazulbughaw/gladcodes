/* Today on My dashboard: today's 2027 Planner tasks, one card at a time.
 *
 * Swipe left (or "Done") ticks the card, the same tick the planner shows, and
 * a flower grows in the garden. Swipe right (or "Not now") sends it to the
 * back of the pile, no guilt. Without this script the Done buttons are plain
 * forms, so it still works. No admin URL is written here: the form actions
 * carry them.
 */
(function () {
  "use strict";
  var root = document.getElementById("todayCards");
  if (!root) return;
  var pile = root.querySelector("[data-pile]");
  var end = root.querySelector("[data-end]");
  var counter = root.querySelector("[data-done]");
  var calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var SWIPE = 90;

  function cards() { return Array.prototype.slice.call(pile.querySelectorAll(".tc-card")); }
  function top() { return cards()[0] || null; }

  root.querySelectorAll("[data-act='later']").forEach(function (b) { b.hidden = false; });

  function afterMove(card, cls, then) {
    if (calm) { then(); return; }
    card.classList.add(cls);
    var done = false;
    function finish() { if (done) return; done = true; card.classList.remove(cls); card.style.transform = ""; then(); }
    card.addEventListener("animationend", finish, { once: true });
    setTimeout(finish, 600);
  }

  function burst(card) {
    if (calm) return;
    var box = document.createElement("span");
    box.className = "tc-burst";
    box.setAttribute("aria-hidden", "true");
    for (var i = 0; i < 12; i++) {
      var dot = document.createElement("i");
      dot.style.setProperty("--a", (i * 30) + "deg");
      box.appendChild(dot);
    }
    root.appendChild(box);
    setTimeout(function () { box.remove(); }, 900);
  }

  function grow() {
    var spot = root.querySelector(".tc-spot:not(.is-grown)");
    if (spot) spot.classList.add("is-grown", "is-new");
    var n = root.querySelectorAll(".tc-spot.is-grown").length;
    if (counter) counter.textContent = n;
    var garden = root.querySelector(".tc-garden");
    if (garden) garden.setAttribute("aria-label", n + " of " + root.querySelectorAll(".tc-spot").length + " done today");
  }

  function showEnd() { if (end && !top()) end.hidden = false; }

  function later(card) {
    afterMove(card, "fly-right", function () {
      pile.insertBefore(card, end);  // to the back of the pile
    });
  }

  function done(card) {
    var form = card.querySelector(".tc-form");
    if (!form) {  // the devotion: it ticks itself on the Devotions page
      var link = card.querySelector("a.tc-done");
      if (link) window.location.href = link.href;
      return;
    }
    var body = new FormData(form);
    fetch(form.action, { method: "POST", body: body, credentials: "same-origin",
                         headers: { "X-Requested-With": "fetch" } })
      .then(function (r) { if (!r.ok) throw new Error("tick " + r.status); })
      .catch(function () { form.submit(); });  // plain form as the fallback
    burst(card);
    afterMove(card, "fly-left", function () {
      card.remove();
      grow();
      showEnd();
    });
  }

  root.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-act]");
    if (!btn || !root.contains(btn)) return;
    var card = btn.closest(".tc-card");
    if (!card || card !== top()) return;
    e.preventDefault();
    if (btn.dataset.act === "later") later(card); else done(card);
  });

  // Swipe: left = done, right = not now. Vertical scrolling stays normal.
  var drag = null, justDragged = false;
  pile.addEventListener("pointerdown", function (e) {
    var card = e.target.closest(".tc-card");
    if (!card || card !== top() || e.button > 0) return;
    drag = { card: card, x: e.clientX, y: e.clientY, dx: 0, on: false, id: e.pointerId };
  });
  pile.addEventListener("pointermove", function (e) {
    if (!drag || e.pointerId !== drag.id) return;
    var dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.on) {
      if (Math.abs(dx) < 10 || Math.abs(dx) < Math.abs(dy)) return;
      drag.on = true;
      drag.card.setPointerCapture(e.pointerId);
      drag.card.classList.add("is-dragging");
    }
    drag.dx = dx;
    drag.card.style.transform = "translateX(" + dx + "px) rotate(" + (dx / 20) + "deg)";
    drag.card.classList.toggle("lean-left", dx < -SWIPE);
    drag.card.classList.toggle("lean-right", dx > SWIPE);
  });
  function release() {
    if (!drag) return;
    var d = drag;
    drag = null;
    if (!d.on) return;
    justDragged = true;
    setTimeout(function () { justDragged = false; }, 0);
    d.card.classList.remove("is-dragging", "lean-left", "lean-right");
    if (d.dx < -SWIPE) { done(d.card); return; }
    if (d.dx > SWIPE) { later(d.card); return; }
    d.card.style.transform = "";
  }
  pile.addEventListener("pointerup", release);
  pile.addEventListener("pointercancel", release);
  // A drag that ends over a button shouldn't also press it.
  pile.addEventListener("click", function (e) {
    if (justDragged) { e.preventDefault(); e.stopPropagation(); }
  }, true);
})();
