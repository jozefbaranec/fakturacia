// The text for AI takes a while, so it cannot be sent twice.
(() => {
  const form = document.querySelector("form[data-prompt]");
  if (!form) return;
  const button = form.querySelector("button");
  const label = button.textContent;
  const { current } = form.elements;
  form.addEventListener("submit", () => {
    // a further text changes what is on the screen, also what the user has changed by hand
    if (current) current.value = new URLSearchParams(new FormData(document.querySelector("form[data-current]"))).toString();
    button.disabled = true;
    button.textContent = "Čítam zadanie…";
  });
  window.addEventListener("pageshow", () => { // also after going back
    button.disabled = false;
    button.textContent = label;
  });
})();
