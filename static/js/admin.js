/* Sidebar toggle for the admin panel. .nav-toggled means "flipped away
   from the breakpoint's default" — desktop defaults to expanded (toggled
   = collapsed), mobile defaults to collapsed (toggled = the drawer is open)
   — so aria-expanded has to be computed per breakpoint rather than read
   straight off the class. */
(function () {
  "use strict";
  var toggle = document.querySelector(".admin-nav-toggle");
  var sidebar = document.querySelector(".admin-sidebar");
  if (!toggle || !sidebar) return;

  var nav = sidebar.querySelector("nav");
  var closeButton = sidebar.querySelector(".admin-nav-close");
  var desktop = window.matchMedia("(min-width: 861px)");

  var setToggled = function (toggled) {
    var drawerOpen = toggled && !desktop.matches;
    sidebar.classList.toggle("nav-toggled", toggled);
    document.body.classList.toggle("admin-drawer-open", drawerOpen);
    toggle.setAttribute("aria-expanded", (desktop.matches ? !toggled : toggled) ? "true" : "false");
    if (drawerOpen) {
      var active = nav.querySelector("a.active");
      if (active) nav.scrollTop = active.offsetTop - nav.clientHeight / 2;
      closeButton.focus({ preventScroll: true });
    }
  };

  var closeDrawer = function () {
    if (!document.body.classList.contains("admin-drawer-open")) return;
    setToggled(false);
    toggle.focus({ preventScroll: true });
  };

  toggle.addEventListener("click", function () {
    setToggled(!sidebar.classList.contains("nav-toggled"));
  });
  closeButton.addEventListener("click", closeDrawer);
  document.querySelector(".admin-nav-overlay").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") closeDrawer();
  });
  nav.querySelectorAll("a").forEach(function (link) {
    link.addEventListener("click", function () { setToggled(false); });
  });
  // Turning a tablet sideways can cross the breakpoint, where the class means
  // the opposite: go back to that layout's default.
  desktop.addEventListener("change", function () { setToggled(false); });

  setToggled(false);
})();

/* Icon picker (Projects/Toolbox/Community "icon" field): clicking a button
   sets the hidden input the form actually submits and highlights the
   choice. A separate IIFE from the sidebar toggle above since it has
   nothing to do with it and shouldn't bail out just because a page (there
   isn't one, but in principle) lacks a sidebar. */
(function () {
  "use strict";
  document.querySelectorAll(".icon-picker").forEach(function (picker) {
    var hidden = picker.querySelector("input[type=hidden]");
    var options = picker.querySelectorAll(".icon-picker-option");
    options.forEach(function (btn) {
      btn.addEventListener("click", function () {
        hidden.value = btn.getAttribute("data-icon");
        options.forEach(function (b) { b.classList.remove("active"); });
        btn.classList.add("active");
      });
    });
  });
})();
