function updatePasswordToggleButton(button, isShown) {
  button.textContent = isShown ? "Hide" : "Show";
  button.setAttribute("aria-pressed", isShown ? "true" : "false");
}

document.querySelectorAll("[data-password-toggle]").forEach((button) => {
  const targetId = button.getAttribute("aria-controls");
  if (!targetId) {
    return;
  }
  const input = document.getElementById(targetId);
  if (!input || input.tagName !== "INPUT") {
    return;
  }

  updatePasswordToggleButton(button, input.type === "text");

  button.addEventListener("click", () => {
    const shouldShow = input.type === "password";
    input.type = shouldShow ? "text" : "password";
    updatePasswordToggleButton(button, shouldShow);
  });
});
