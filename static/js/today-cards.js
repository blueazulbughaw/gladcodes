/* Today on My dashboard: today's Planner tasks as a plain list,
 * and the one tick under today's declarations.
 *
 * Tap any task, in any order, to tick it (the same tick the planner shows);
 * tap again to untick. A flower grows in the garden for each one done. The
 * rows are plain forms, so without this script they still work (the page
 * reloads). No admin URL is written here: the form actions carry them.
 */
(function () {
  "use strict";
  var root = document.getElementById("todayTasks");
  var declarations = document.getElementById("declarations");
  var counter = root && root.querySelector("[data-done]");
  var garden = root && root.querySelector(".tc-garden");
  var spots = root ? Array.prototype.slice.call(root.querySelectorAll(".tc-spot")) : [];

  function doneCount() { return root.querySelectorAll(".tl-item.is-done").length; }

  function drawGarden(grew) {
    if (!root) return;
    var n = doneCount();
    spots.forEach(function (spot, i) {
      var grown = i < n;
      spot.classList.toggle("is-grown", grown);
      spot.classList.toggle("is-new", grown && grew && i === n - 1);
    });
    if (counter) counter.textContent = n;
    if (garden) garden.setAttribute("aria-label", n + " of " + spots.length + " done today");
  }

  function onTick(e) {
    var form = e.target.closest(".tl-form");
    if (!form) return;
    e.preventDefault();
    var item = form.closest(".tl-item");
    var field = form.querySelector("input[name='done']");
    var button = form.querySelector("button");
    var done = field.value === "1";
    var body = new FormData(form);

    // Show it at once; put it back if the save fails.
    function show(on) {
      item.classList.toggle("is-done", on);
      field.value = on ? "0" : "1";
      button.setAttribute("aria-pressed", on ? "true" : "false");
    }
    show(done);
    drawGarden(done && root && root.contains(form));
    fetch(form.action, { method: "POST", body: body, credentials: "same-origin",
                         headers: { "X-Requested-With": "fetch" } })
      .then(function (r) { if (!r.ok) throw new Error("tick " + r.status); })
      .catch(function () { show(!done); drawGarden(false); });
  }

  [root, declarations].forEach(function (part) {
    if (part) part.addEventListener("submit", onTick);
  });
})();
