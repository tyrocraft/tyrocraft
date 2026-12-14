"use strict";
// Theme: "system" (the OS setting), "light" or "dark"; set before the first paint, kept in this browser
(function () {
  const KEY = "studio-theme";
  const CHOICES = ["system", "light", "dark"];
  const LABELS = { system: "Theme: system", light: "Theme: light", dark: "Theme: dark" };
  const os = matchMedia("(prefers-color-scheme: dark)");
  const root = document.documentElement;
  let choice = CHOICES.includes(localStorage.getItem(KEY)) ? localStorage.getItem(KEY) : "system";
  const apply = () => {
    root.dataset.theme = choice === "system" ? (os.matches ? "dark" : "light") : choice;
    root.dataset.themeChoice = choice;
    const button = document.getElementById("theme");
    if (button) button.title = button.ariaLabel = `${LABELS[choice]} (click to change)`;
  };
  apply();
  os.addEventListener("change", apply);
  const set = (next) => {
    choice = CHOICES.includes(next) ? next : "system";
    localStorage.setItem(KEY, choice);
    root.classList.add("theme-switching"); // every colour changes at once, not faded one by one
    apply();
    requestAnimationFrame(() => requestAnimationFrame(() => root.classList.remove("theme-switching")));
  };
  window.studioTheme = { set }; // for the Settings page
  document.addEventListener("DOMContentLoaded", () => {
    apply();
    document.getElementById("theme").addEventListener("click", () => {
      set(CHOICES[(CHOICES.indexOf(choice) + 1) % CHOICES.length]);
    });
  });
})();
