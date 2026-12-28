// Copy beside a command. Only the pages in login_pages.WITH_COPY may run it.
"use strict";
for (const button of document.querySelectorAll("[data-copy]")) {
  const text = document.getElementById(button.dataset.copy), said = button.parentElement.nextElementSibling;
  button.hidden = false;
  button.addEventListener("click", async () => {
    said.textContent = "";
    try {
      await navigator.clipboard.writeText(text.textContent);
      said.textContent = "Copied";
    } catch {  // the browser said no, or the page isn't at this computer's own address: try the older way
      getSelection().selectAllChildren(text);
      said.textContent = document.execCommand("copy") ? "Copied"
        : "Your browser didn’t allow it. The command is selected, so you can copy it yourself.";
    }
  });
}
