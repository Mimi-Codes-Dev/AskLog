function fallbackCopyText(text) {
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "absolute";
  textarea.style.left = "-9999px";
  document.body.appendChild(textarea);
  textarea.select();
  document.execCommand("copy");
  document.body.removeChild(textarea);
}

function codeLanguageFromClassName(className) {
  const names = (className || "").split(/\s+/).filter(Boolean);
  for (const name of names) {
    if (name.startsWith("language-") && name.length > "language-".length) {
      return name.slice("language-".length);
    }
  }
  return "text";
}

async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  fallbackCopyText(text);
}

function showCopyDone(button, originalText) {
  button.textContent = "Copied";
  button.classList.add("copy-btn--done");
  window.setTimeout(() => {
    button.textContent = originalText;
    button.classList.remove("copy-btn--done");
  }, 1200);
}

document.querySelectorAll(".copy-btn[data-copy-source]").forEach((button) => {
  const originalText = button.textContent;
  button.addEventListener("click", async () => {
    const sourceId = button.getAttribute("data-copy-source");
    if (!sourceId) {
      return;
    }

    const sourceEl = document.getElementById(sourceId);
    if (!sourceEl) {
      return;
    }

    const text = sourceEl.value || sourceEl.textContent || "";
    try {
      await copyText(text);
      showCopyDone(button, originalText);
    } catch (_err) {
      button.textContent = "Copy failed";
      window.setTimeout(() => {
        button.textContent = originalText;
      }, 1200);
    }
  });
});

function renderMathInMarkdownBlocks() {
  if (typeof window.renderMathInElement !== "function") {
    return;
  }
  document.querySelectorAll(".rendered-markdown").forEach((container) => {
    window.renderMathInElement(container, {
      delimiters: [
        { left: "$$", right: "$$", display: true },
        { left: "\\[", right: "\\]", display: true },
        { left: "$", right: "$", display: false },
        { left: "\\(", right: "\\)", display: false },
      ],
      throwOnError: false,
      ignoredTags: ["script", "noscript", "style", "textarea", "pre", "code"],
    });
  });
}

renderMathInMarkdownBlocks();

function initPostSectionNav() {
  const toc = document.querySelector(".post-toc");
  if (!toc) {
    return;
  }

  const links = Array.from(toc.querySelectorAll(".post-toc-link[href^='#']"));
  if (!links.length) {
    return;
  }

  const sectionMap = new Map();
  links.forEach((link) => {
    const href = link.getAttribute("href") || "";
    const id = decodeURIComponent(href.replace(/^#/, ""));
    if (!id) {
      return;
    }
    const section = document.getElementById(id);
    if (!section) {
      return;
    }
    sectionMap.set(id, { section, link });
  });

  const sectionEntries = Array.from(sectionMap.entries()).map(([, value]) => value);
  if (!sectionEntries.length) {
    return;
  }

  const mainContent = document.querySelector(".site-main");
  const minGap = 24;
  const updateFloatingTocVisibility = () => {
    if (!mainContent) {
      return;
    }
    if (window.innerWidth < 1360) {
      toc.classList.remove("post-toc--hidden");
      return;
    }
    toc.classList.remove("post-toc--hidden");
    if (window.getComputedStyle(toc).display === "none") {
      return;
    }
    const mainRect = mainContent.getBoundingClientRect();
    const tocRect = toc.getBoundingClientRect();
    const isOverlapping = tocRect.left < (mainRect.right + minGap);
    toc.classList.toggle("post-toc--hidden", isOverlapping);
  };

  let resizeRafId = 0;
  const onViewportChange = () => {
    if (resizeRafId) {
      window.cancelAnimationFrame(resizeRafId);
    }
    resizeRafId = window.requestAnimationFrame(() => {
      updateFloatingTocVisibility();
      resizeRafId = 0;
    });
  };

  window.addEventListener("resize", onViewportChange);
  window.addEventListener("orientationchange", onViewportChange);
  updateFloatingTocVisibility();

  let activeId = "";
  const setActive = (id) => {
    if (!id || id === activeId || !sectionMap.has(id)) {
      return;
    }
    sectionEntries.forEach(({ link }) => {
      link.classList.remove("is-active");
      link.removeAttribute("aria-current");
    });
    const entry = sectionMap.get(id);
    if (entry) {
      entry.link.classList.add("is-active");
      entry.link.setAttribute("aria-current", "location");
    }
    activeId = id;
  };

  const reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  sectionEntries.forEach(({ section, link }) => {
    link.addEventListener("click", (event) => {
      event.preventDefault();
      section.scrollIntoView({
        behavior: reducedMotion ? "auto" : "smooth",
        block: "start",
      });
      window.history.replaceState(null, "", `#${section.id}`);
      setActive(section.id);
    });
  });

  const titleLink = toc.querySelector(".post-toc-title-link[href^='#']");
  if (titleLink) {
    const titleHref = titleLink.getAttribute("href") || "";
    const titleId = decodeURIComponent(titleHref.replace(/^#/, ""));
    const titleTarget = titleId ? document.getElementById(titleId) : null;
    if (titleTarget) {
      titleLink.addEventListener("click", (event) => {
        event.preventDefault();
        titleTarget.scrollIntoView({
          behavior: reducedMotion ? "auto" : "smooth",
          block: "start",
        });
        window.history.replaceState(null, "", `#${titleTarget.id}`);
      });
    }
  }

  const visibleSectionIds = new Set();
  const updateActiveFromViewport = () => {
    if (visibleSectionIds.size) {
      const candidates = sectionEntries.filter(({ section }) => visibleSectionIds.has(section.id));
      if (candidates.length) {
        candidates.sort(
          (a, b) => Math.abs(a.section.getBoundingClientRect().top - 120) - Math.abs(b.section.getBoundingClientRect().top - 120),
        );
        setActive(candidates[0].section.id);
        return;
      }
    }
    const passed = sectionEntries.filter(({ section }) => section.getBoundingClientRect().top <= 140);
    setActive((passed[passed.length - 1] || sectionEntries[0]).section.id);
  };

  const observer = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          visibleSectionIds.add(entry.target.id);
        } else {
          visibleSectionIds.delete(entry.target.id);
        }
      });
      updateActiveFromViewport();
    },
    {
      root: null,
      rootMargin: "-18% 0px -60% 0px",
      threshold: [0, 0.1, 0.35, 0.6, 1],
    },
  );

  sectionEntries.forEach(({ section }) => observer.observe(section));

  const initialHash = decodeURIComponent((window.location.hash || "").replace(/^#/, ""));
  if (initialHash && sectionMap.has(initialHash)) {
    setActive(initialHash);
  } else {
    setActive(sectionEntries[0].section.id);
  }
}

initPostSectionNav();

const commentSortForm = document.querySelector(".comment-sort-form");
const commentSortSelect = commentSortForm ? commentSortForm.querySelector("select[name='comment_sort']") : null;
if (commentSortForm && commentSortSelect) {
  commentSortSelect.addEventListener("change", () => {
    const sortValue = (commentSortSelect.value || "hot").trim().toLowerCase();
    const nextUrl = new URL(commentSortForm.action, window.location.origin);
    if (sortValue !== "hot") {
      nextUrl.searchParams.set("comment_sort", sortValue);
    }
    nextUrl.hash = "comments";
    window.location.assign(nextUrl.toString());
  });
}

document.querySelectorAll(".rendered-markdown pre > code").forEach((codeEl) => {
  const preEl = codeEl.parentElement;
  if (!preEl || !preEl.parentElement) {
    return;
  }

  const wrapper = document.createElement("div");
  wrapper.className = "code-block";

  const toolbar = document.createElement("div");
  toolbar.className = "code-toolbar";

  const lang = document.createElement("span");
  lang.className = "code-lang-badge";
  lang.textContent = codeLanguageFromClassName(codeEl.className);

  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "code-copy-btn";
  copyBtn.textContent = "⧉ Copy";
  const copyBtnDefault = copyBtn.textContent;
  copyBtn.addEventListener("click", async () => {
    try {
      await copyText(codeEl.textContent || "");
      copyBtn.textContent = "Copied";
      copyBtn.classList.add("code-copy-btn--done");
      window.setTimeout(() => {
        copyBtn.textContent = copyBtnDefault;
        copyBtn.classList.remove("code-copy-btn--done");
      }, 1200);
    } catch (_err) {
      copyBtn.textContent = "Copy failed";
      window.setTimeout(() => {
        copyBtn.textContent = copyBtnDefault;
      }, 1200);
    }
  });

  toolbar.appendChild(lang);
  toolbar.appendChild(copyBtn);
  wrapper.appendChild(toolbar);
  preEl.replaceWith(wrapper);
  wrapper.appendChild(preEl);
});

document.querySelectorAll(".comment-reply-toggle").forEach((button) => {
  button.addEventListener("click", () => {
    const targetId = button.getAttribute("data-reply-target");
    if (!targetId) {
      return;
    }
    const target = document.getElementById(targetId);
    if (!target) {
      return;
    }
    target.hidden = !target.hidden;
  });
});

document.querySelectorAll(".comment-collapse-toggle").forEach((button) => {
  button.addEventListener("click", () => {
    const targetId = button.getAttribute("data-collapse-target");
    if (!targetId) {
      return;
    }
    const target = document.getElementById(targetId);
    if (!target) {
      return;
    }
    const willHide = !target.hidden;
    target.hidden = willHide;
    button.textContent = willHide ? "Expand Replies" : "Collapse Replies";
  });
});
