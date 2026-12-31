// The page for one's own pattern: keywords that can be pressed, and an example that follows the typing.
"use strict";
const PAUSE_MS = 350, TOUCH = matchMedia("(hover: none)").matches;

function follow(part) {
  const box = part.querySelector("textarea"), result = part.querySelector(".res"), said = part.querySelector(".added");
  let used = false, timer = 0, asked = 0;

  async function show() {
    const mine = ++asked;
    try {
      const answer = await fetch("/pattern/example", { method: "POST", body: new URLSearchParams({ kind: part.dataset.kind, text: box.value }) });
      if (!answer.ok || answer.redirected) return;
      const page = new DOMParser().parseFromString(await answer.text(), "text/html");
      if (mine !== asked) return;
      result.replaceChildren(...page.body.childNodes);
      if (result.querySelector(".wrong")) box.setAttribute("aria-invalid", "true");
      else box.removeAttribute("aria-invalid");
    } catch { /* the app can't be reached: the last result stays, and saving checks again */ }
  }

  const later = () => { clearTimeout(timer); timer = setTimeout(show, PAUSE_MS); };
  box.addEventListener("input", later);
  box.addEventListener("focus", () => { used = true; });
  box.addEventListener("keydown", (event) => { if (event.key === "Enter") event.preventDefault(); });

  for (const row of part.querySelectorAll(".kw")) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "kw";
    button.setAttribute("aria-label", row.dataset.label);
    button.append(...row.childNodes);
    row.replaceWith(button);
    let typing = false;
    button.addEventListener("pointerdown", () => { typing = document.activeElement === box; });
    button.addEventListener("click", () => {
      const word = row.dataset.word, [from, to] = used ? [box.selectionStart, box.selectionEnd] : [box.value.length, box.value.length];
      box.setRangeText(word, from, to, "end");
      used = true;
      if (!TOUCH || typing) box.focus();  // on a phone, focus would bring up the keyboard over the list
      said.textContent = "";
      setTimeout(() => { said.textContent = `${word} added`; }, 50);
      button.classList.add("did");
      setTimeout(() => button.classList.remove("did"), 1000);
      typing = false;
      show();
    });
  }
}

document.querySelectorAll(".own1").forEach(follow);
for (const words of document.querySelectorAll(".orpress")) words.hidden = false;
for (const needless of document.querySelectorAll(".noscript")) needless.hidden = true;
