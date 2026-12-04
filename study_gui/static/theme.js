// Light/dark theme. Loaded (not deferred) in <head> so the theme applies before first paint.
// Uses the saved choice if there is one, otherwise the system setting.
(() => {
  const KEY = "study-theme";
  const root = document.documentElement;
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  let chosen = null;
  try { chosen = localStorage.getItem(KEY); } catch { /* storage blocked */ }
  const current = () => chosen || (system.matches ? "dark" : "light");

  function apply() {
    const theme = current();
    root.dataset.theme = theme;
    const button = document.getElementById("theme-toggle");
    if (button) {
      const next = theme === "dark" ? "light" : "dark";
      button.textContent = theme === "dark" ? "☀" : "☾";
      button.title = `Switch to ${next === "dark" ? "dark" : "default"} mode`;
      button.setAttribute("aria-label", button.title);
    }
  }

  apply();
  system.addEventListener("change", () => { if (!chosen) apply(); });
  document.addEventListener("DOMContentLoaded", () => {
    const button = document.getElementById("theme-toggle");
    button?.addEventListener("click", () => {
      chosen = current() === "dark" ? "light" : "dark";
      try { localStorage.setItem(KEY, chosen); } catch { /* storage blocked */ }
      apply();
    });
    apply();
  });
})();
