(() => {
  const nav = document.querySelector("[data-nav]");
  if (!nav) {
    return;
  }

  const toggle = nav.querySelector("[data-nav-toggle]");
  const menu = nav.querySelector("[data-nav-menu]");
  if (!toggle || !menu) {
    return;
  }

  const setOpen = (open) => {
    nav.classList.toggle("is-open", open);
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
  };

  const isCollapsedMode = () => nav.getAttribute("data-nav-mode") === "collapsed";

  const evaluateNavMode = () => {
    const wasOpen = nav.classList.contains("is-open");
    nav.setAttribute("data-nav-mode", "expanded");
    nav.classList.remove("is-open");

    const overflowAllowance = 0;
    const needsCollapse = menu.scrollWidth > menu.clientWidth + overflowAllowance;
    nav.setAttribute("data-nav-mode", needsCollapse ? "collapsed" : "expanded");

    if (!needsCollapse) {
      setOpen(false);
      return;
    }
    setOpen(wasOpen);
  };

  nav.setAttribute("data-nav-ready", "true");
  nav.setAttribute("data-nav-mode", "expanded");
  setOpen(false);
  evaluateNavMode();

  toggle.addEventListener("click", () => {
    const nextState = !nav.classList.contains("is-open");
    setOpen(nextState);
  });

  menu.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) {
      return;
    }
    if (isCollapsedMode() && target.closest("a[href]")) {
      setOpen(false);
    }
  });

  window.addEventListener("resize", () => {
    evaluateNavMode();
  });

  if (document.fonts && typeof document.fonts.ready === "object") {
    document.fonts.ready.then(evaluateNavMode).catch(() => {});
  }
})();
