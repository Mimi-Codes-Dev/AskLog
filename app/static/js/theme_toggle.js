function resolveTheme() {
  const stored = window.localStorage.getItem("asklog_theme");
  if (stored === "dark" || stored === "light") {
    return stored;
  }
  const systemPrefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  return systemPrefersDark ? "dark" : "light";
}

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  const button = document.getElementById("theme-toggle");
  if (!button) {
    return;
  }

  const nextTheme = theme === "dark" ? "light" : "dark";
  button.textContent = theme === "dark" ? "☀️" : "🌙";
  button.setAttribute("aria-label", `Switch to ${nextTheme} theme`);
  button.setAttribute("aria-pressed", String(theme === "dark"));
}

function initThemeToggle() {
  try {
    applyTheme(resolveTheme());
  } catch (_err) {
    applyTheme("light");
  }

  const button = document.getElementById("theme-toggle");
  if (!button) {
    return;
  }

  button.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    const next = current === "dark" ? "light" : "dark";
    applyTheme(next);
    try {
      window.localStorage.setItem("asklog_theme", next);
    } catch (_err) {
      // Ignore storage failures; theme still applies for this page view.
    }
  });
}

initThemeToggle();
