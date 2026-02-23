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

function formatLocalDateTimeToMinute(date) {
  const parts = new Intl.DateTimeFormat(undefined, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(date);

  const partMap = {};
  for (const part of parts) {
    if (part.type !== "literal") {
      partMap[part.type] = part.value;
    }
  }

  return `${partMap.year}-${partMap.month}-${partMap.day} ${partMap.hour}:${partMap.minute}`;
}

function localizeDateTimes() {
  document.querySelectorAll('time[data-localize="datetime"][datetime]').forEach((timeEl) => {
    const datetime = timeEl.getAttribute("datetime");
    if (!datetime) {
      return;
    }

    const date = new Date(datetime);
    if (Number.isNaN(date.getTime())) {
      return;
    }

    const localText = formatLocalDateTimeToMinute(date);
    timeEl.textContent = localText;
    timeEl.setAttribute("title", date.toLocaleString());
  });
}

localizeDateTimes();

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
