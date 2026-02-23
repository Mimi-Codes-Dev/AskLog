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
