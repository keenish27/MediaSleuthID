// The page for one's own pattern: buttons that add a keyword, and a result that follows the typing.
"use strict";
const PAUSE_MS = 350, TOUCH = matchMedia("(hover: none)").matches;

function follow(part) {
  const box = part.querySelector("textarea"), result = part.querySelector(".res"), added = part.querySelector(".added");
  let used = false, timer = 0, asked = 0;

  async function show() {
    const mine = ++asked, said = result.querySelector(".said");
    let page;
    try {
      const answer = await fetch("/pattern/example", { method: "POST", body: new URLSearchParams({ kind: part.dataset.kind, text: box.value }) });
      if (!answer.ok || answer.redirected) throw new Error();
      page = new DOMParser().parseFromString(await answer.text(), "text/html");
    } catch {
      if (mine === asked) said.textContent = "The result can’t be updated. Check that the app is running, and that you are still logged in.";
      return;
    }
    if (mine !== asked) return;
    const fresh = page.querySelector(".said");
    if (fresh.innerHTML !== said.innerHTML) said.replaceChildren(...fresh.childNodes);  // a screen reader reads what changes inside it
    fresh.remove();
    while (said.nextSibling) said.nextSibling.remove();
    result.append(...page.body.childNodes);
    if (said.querySelector(".wrong")) box.setAttribute("aria-invalid", "true");
    else box.removeAttribute("aria-invalid");
  }

  const later = () => { clearTimeout(timer); timer = setTimeout(show, PAUSE_MS); };
  box.addEventListener("input", later);
  box.addEventListener("focus", () => { used = true; });
  box.addEventListener("keydown", (event) => { if (event.key === "Enter") event.preventDefault(); });

  for (const button of part.querySelectorAll(".kb")) {
    let typing = false;
    button.addEventListener("pointerdown", () => { typing = document.activeElement === box; });
    button.addEventListener("click", () => {
      const word = button.dataset.word, [from, to] = used ? [box.selectionStart, box.selectionEnd] : [box.value.length, box.value.length];
      box.setRangeText(word, from, to, "end");
      used = true;
      if (!TOUCH || typing) box.focus();  // on a phone, focus would bring up the keyboard over the keywords
      added.textContent = "";
      setTimeout(() => { added.textContent = `${word} added`; }, 50);
      button.classList.add("did");
      setTimeout(() => button.classList.remove("did"), 1000);
      typing = false;
      show();
    });
  }
}

document.querySelectorAll(".own1").forEach(follow);
for (const keywords of document.querySelectorAll(".press")) keywords.hidden = false;
for (const needless of document.querySelectorAll(".noscript")) needless.hidden = true;
