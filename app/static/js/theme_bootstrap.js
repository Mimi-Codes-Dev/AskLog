(() => {
  if (document.documentElement.hasAttribute("data-theme")) {
    return;
  }
  try {
    const stored = window.localStorage.getItem("asklog_theme");
    const systemPrefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    const theme = stored === "dark" || stored === "light" ? stored : (systemPrefersDark ? "dark" : "light");
    document.documentElement.setAttribute("data-theme", theme);
  } catch (_err) {
    document.documentElement.setAttribute("data-theme", "light");
  }
})();
