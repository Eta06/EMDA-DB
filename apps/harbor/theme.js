// Applies the saved theme before first paint. The theme is the only value
// Harbor stores; project data stays in memory.
(function () {
  "use strict";

  var KEY = "emda.harbor.theme";
  var CHOICES = ["system", "light", "dark"];
  var dark = window.matchMedia("(prefers-color-scheme: dark)");
  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  var root = document.documentElement;
  var choice = "system";

  try {
    var saved = localStorage.getItem(KEY);
    if (CHOICES.indexOf(saved) !== -1) choice = saved;
  } catch (err) {
    // Storage can be blocked; the system theme still works.
  }

  function apply() {
    root.dataset.theme = choice === "system" ? (dark.matches ? "dark" : "light") : choice;
  }

  function applyAnimated() {
    if (reduced.matches || !document.startViewTransition) {
      apply();
      return;
    }
    root.classList.add("theme-changing");
    var done = function () { root.classList.remove("theme-changing"); };
    document.startViewTransition(apply).finished.then(done, done);
  }

  dark.addEventListener("change", function () {
    if (choice === "system") applyAnimated();
  });
  apply();

  window.HarborTheme = Object.freeze({
    get: function () { return choice; },
    set: function (next) {
      if (CHOICES.indexOf(next) === -1 || next === choice) return;
      choice = next;
      applyAnimated();
      try {
        localStorage.setItem(KEY, next);
      } catch (err) {
        // The choice still applies to this tab.
      }
    },
  });
})();
