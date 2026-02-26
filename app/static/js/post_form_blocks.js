function renumberBlocks(editor) {
  const maxBlocks = Number(editor.getAttribute("data-max-blocks") || "10");
  const items = Array.from(editor.querySelectorAll("[data-block-item]"));
  items.forEach((item, index) => {
    const promptLabel = item.querySelector("[data-prompt-label]");
    const responseLabel = item.querySelector("[data-response-label]");
    const promptArea = item.querySelector("textarea[name='prompt']");
    const responseArea = item.querySelector("textarea[name='response']");
    const promptId = `prompt-${index}`;
    const responseId = `response-${index}`;

    if (promptLabel) {
      promptLabel.textContent = `Prompt ${index + 1}`;
      promptLabel.setAttribute("for", promptId);
    }
    if (responseLabel) {
      responseLabel.textContent = `Response ${index + 1}`;
      responseLabel.setAttribute("for", responseId);
    }
    if (promptArea) {
      promptArea.id = promptId;
    }
    if (responseArea) {
      responseArea.id = responseId;
    }
  });

  const removeButtons = editor.querySelectorAll("[data-remove-block]");
  const disableRemove = items.length <= 1;
  removeButtons.forEach((button) => {
    button.disabled = disableRemove;
  });
  const addButton = editor.querySelector("[data-add-block]");
  if (addButton instanceof HTMLButtonElement) {
    addButton.disabled = items.length >= maxBlocks;
  }
}

function setupPostBlockEditor(editor) {
  const maxBlocks = Number(editor.getAttribute("data-max-blocks") || "10");
  const list = editor.querySelector("[data-block-list]");
  const template = editor.querySelector("template[data-block-template]");
  const addButton = editor.querySelector("[data-add-block]");
  if (!list || !template || !addButton) {
    return;
  }

  function addBlock() {
    const currentCount = list.querySelectorAll("[data-block-item]").length;
    if (currentCount >= maxBlocks) {
      return;
    }
    const fragment = template.content.cloneNode(true);
    list.appendChild(fragment);
    renumberBlocks(editor);
  }

  addButton.addEventListener("click", addBlock);
  editor.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLElement)) {
      return;
    }
    if (!target.matches("[data-remove-block]")) {
      return;
    }
    const currentCount = list.querySelectorAll("[data-block-item]").length;
    if (currentCount <= 1) {
      return;
    }
    const item = target.closest("[data-block-item]");
    if (!item) {
      return;
    }
    item.remove();
    renumberBlocks(editor);
  });

  renumberBlocks(editor);
}

document.querySelectorAll("[data-post-block-editor]").forEach((editor) => {
  setupPostBlockEditor(editor);
});
