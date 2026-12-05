/* Scroll animation for /resume: hero entrance, page-wide scroll progress
   bar, skills stagger, and role rows (.resume-layer) that fade and slide up
   one by one. (/about has its own about-story.js.)
   Needs GSAP + ScrollTrigger (loaded via CDN in the page): everything here
   no-ops if either is missing.

   prefers-reduced-motion skips every scroll-linked/animated effect below
   and just shows the final state, same policy as animations.js. */
(function () {
  "use strict";
  if (!window.gsap || !window.ScrollTrigger) return;

  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var heroEls = document.querySelectorAll(".hero-fade");

  var skillGroups = document.querySelectorAll("[data-skills-group]");
  var layers = document.querySelectorAll(".resume-layer");

  if (reduceMotion) {
    heroEls.forEach(function (el) { el.style.opacity = 1; });
    skillGroups.forEach(function (group) { group.style.opacity = 1; });
    layers.forEach(function (layer) { layer.style.opacity = 1; });
    return;
  }

  gsap.registerPlugin(ScrollTrigger);

  if (heroEls.length) {
    gsap.from(heroEls, { opacity: 0, y: 24, duration: 0.7, stagger: 0.12, ease: "power3.out" });
  }

  var progressBar = document.getElementById("scrollProgress");
  if (progressBar) {
    gsap.to(progressBar, {
      width: "100%",
      ease: "none",
      scrollTrigger: { start: 0, end: "max", scrub: true },
    });
  }

  // Skills: each category card pops in, then its tags cascade in one after
  // another.
  skillGroups.forEach(function (group) {
    var tags = group.querySelectorAll(".skills-tags span");
    gsap.from(group, {
      opacity: 0,
      y: 30,
      scale: 0.92,
      duration: 0.5,
      ease: "power2.out",
      scrollTrigger: { trigger: group, start: "top 88%", toggleActions: "play none none none" },
    });
    if (tags.length) {
      gsap.from(tags, {
        opacity: 0,
        scale: 0.6,
        duration: 0.35,
        stagger: 0.04,
        delay: 0.15,
        ease: "back.out(1.7)",
        scrollTrigger: { trigger: group, start: "top 88%", toggleActions: "play none none none" },
      });
    }
  });

  // Role rows: each one fades and slides up in turn as you scroll past it.
  layers.forEach(function (layer) {
    gsap.from(layer, {
      opacity: 0,
      y: 40,
      duration: 0.6,
      ease: "power2.out",
      scrollTrigger: { trigger: layer, start: "top 88%", toggleActions: "play none none none" },
    });
  });
})();
