/* /about: one trip over a world map. The map stays on screen (CSS sticky, no
   pinning) while scrolling flies the plane from stop to stop and stacks the
   small story cards, newest at the bottom. Without GSAP or with reduced motion nothing here runs
   and the page is a plain map with the cards listed under it. */
(function () {
  "use strict";
  var track = document.querySelector(".trip-track");
  var cards = Array.prototype.slice.call(document.querySelectorAll(".trip-card"));
  if (!track || !cards.length || !window.gsap || !window.ScrollTrigger) return;
  gsap.registerPlugin(ScrollTrigger);

  var MAP_W = 2450, MAP_H = 920;
  var PLANE_Y = 0.3;           // how far down the screen the plane stays
  var FLIGHT = 60;             // scrolling a flight takes, in % of the screen height
  var stage = track.querySelector(".trip-stage");
  var map = track.querySelector(".trip-map");
  var plane = track.querySelector(".trip-plane");
  var legs = Array.prototype.slice.call(track.querySelectorAll(".trip-leg--flown"));
  var dots = track.querySelectorAll(".trip-dots span");
  var finale = track.querySelector(".trip-finale");  // the last moment: a big title, no card stack

  // The trip as steps in scroll order: fly a leg, or read a card.
  var steps = [], total = 0, legCount = 0;
  function add(step, size) { step.from = total; step.size = size; total += size; steps.push(step); }
  cards.forEach(function (card, i) {
    if (card.hasAttribute("data-leg")) add({ leg: legCount++, chapter: +card.dataset.chapter }, FLIGHT);
    add({ card: i, chapter: +card.dataset.chapter, x: +card.dataset.x, y: +card.dataset.y, marked: card.hasAttribute("data-marked") },
      card === finale ? 70 : 30 + card.textContent.trim().length / 10);  // longer stories stay longer
  });
  legs = legs.map(function (el) { return { el: el, length: el.getTotalLength() }; });

  gsap.matchMedia().add("(prefers-reduced-motion: no-preference)", function () {
    var root = document.documentElement;
    var view = {}, shown = null, reading = 0, angle = 45;
    var trip = { at: 0 };
    root.classList.add("trip-live");
    track.style.setProperty("--trip-length", total);

    // Where the map sits when the plane is at (x, y): the plane stays in the
    // middle, above the cards. The map may run out at the bottom (its edge
    // melts into the sea) but never at the sides or top.
    function camera(x, y) {
      return {
        x: Math.min(0, Math.max(view.w - MAP_W * view.scale, view.w * 0.5 - x * view.scale)),
        y: Math.min(0, view.h * PLANE_Y - y * view.scale)
      };
    }

    function measure() {
      view.w = stage.clientWidth;
      view.h = stage.clientHeight;
      view.scale = Math.max(view.h / MAP_H, view.w / MAP_W) * 1.15;
    }

    // Reads like a scrolling list: the card being read in the middle, the one
    // before it above and the next one peeking below, both faded and shrunk
    // to their titles. Each step slides the whole list up by one card.
    // The finale clears the list and fades in on its own, a touch larger.
    function stack(current) {
      var ending = cards[current] === finale;
      var next = !ending && cards[current + 1] && cards[current + 1] !== finale ? current + 1 : current;
      var up = 0;
      for (var n = cards.length - 1; n >= 0; n--) {
        var card = cards[n], age = current - n, opacity = 0, y = 48;
        if (card === finale) {
          card.style.opacity = ending ? 1 : 0;
          card.style.transform = ending ? "none" : "translateY(24px) scale(0.96)";
          continue;
        }
        card.classList.toggle("is-past", age !== 0);  // before measuring: it changes the height
        if (n <= next && !ending) {  // from the next card up, each sits on the one below
          y = -up;
          up += card.offsetHeight + 12;
          var clear = view.h - 64 - up > view.h * PLANE_Y + 30;  // never cover the plane
          opacity = age === 0 ? 1 : ((age === 1 && clear) || n === next ? 0.5 : 0);
        }
        card.style.opacity = opacity;
        card.style.transform = "translateY(" + y + "px)";
        card.classList.toggle("is-current", age === 0 && !ending);  // the one being read glows
      }
    }

    function draw() {
      var i = 0;
      while (i < steps.length - 1 && trip.at >= steps[i].from + steps[i].size) i++;
      var step = steps[i], x = step.x, y = step.y, flown = 0;

      if (step.leg !== undefined) {
        var t = Math.min(1, Math.max(0, (trip.at - step.from) / step.size));
        t = t * t * (3 - 2 * t);  // gentle take-off and landing
        flown = t;
        var leg = legs[step.leg], d = t * leg.length;
        var here = leg.el.getPointAtLength(d);
        var a = leg.el.getPointAtLength(Math.max(0, d - 2)), b = leg.el.getPointAtLength(Math.min(leg.length, d + 2));
        x = here.x; y = here.y;
        angle = Math.atan2(b.y - a.y, b.x - a.x) * 180 / Math.PI + 90;
      }
      var landed = 0;  // legs finished before this step
      for (var k = 0; k < i; k++) if (steps[k].leg !== undefined) landed++;
      legs.forEach(function (l, n) {
        var part = n < landed ? 1 : (n === step.leg ? flown : 0);
        if (l.part === part) return;
        l.part = part;
        l.el.style.visibility = part ? "visible" : "hidden";  // a round cap would leave a dot
        l.el.style.strokeDasharray = part * l.length + " " + (l.length + 10);
      });

      var cam = camera(x, y);
      map.style.transform = "translate3d(" + cam.x + "px," + cam.y + "px,0) scale(" + view.scale + ")";
      plane.style.transform = "translate3d(" + x + "px," + y + "px,0) rotate(" + angle + "deg)";

      if (shown !== i) {
        shown = i;
        plane.style.opacity = step.marked ? 0 : 1;  // parked at the home or pin icon: show just that
        if (step.card !== undefined) reading = step.card;
        else reading = steps[i - 1].card;  // in the air: the last card stays
        stack(reading);
        dots.forEach(function (dot, n) { dot.classList.toggle("is-on", n === step.chapter); });
      }
    }

    function refresh() { measure(); draw(); stack(reading); }
    refresh();
    ScrollTrigger.addEventListener("refresh", refresh);
    gsap.to(trip, {
      at: total, ease: "none", onUpdate: draw,
      scrollTrigger: { trigger: track, start: "top top", end: "bottom bottom", scrub: 0.5 }
    });

    return function () {  // reduced motion switched on: back to the plain page
      ScrollTrigger.removeEventListener("refresh", refresh);
      root.classList.remove("trip-live");
      map.style.transform = plane.style.transform = plane.style.opacity = "";
      cards.forEach(function (card) { card.style.opacity = card.style.transform = ""; card.classList.remove("is-current", "is-past"); });
      legs.forEach(function (l) { l.part = null; l.el.style.visibility = l.el.style.strokeDasharray = ""; });
    };
  });
})();
