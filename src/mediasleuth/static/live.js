// Brings a page up to date while the app works, without loading it again. What the user opened, scrolled to, selected or
// typed stays as it is. Only pages with kit.live() run it. Without scripts, those pages load again by themselves.
"use strict";
const wait = Number(document.currentScript.dataset.seconds) * 1000;
let timer;

function match(here, there) {
  if (here.nodeType !== there.nodeType || here.nodeName !== there.nodeName || here.id !== there.id) {
    here.replaceWith(document.importNode(there, true));
  } else if (here.nodeType !== Node.ELEMENT_NODE) {
    if (here.data !== there.data) here.data = there.data;
  } else {
    for (const { name } of [...here.attributes]) {
      if (!there.hasAttribute(name) && !(name === "open" && here.nodeName === "DETAILS")) here.removeAttribute(name);
    }
    for (const { name, value } of there.attributes) {
      if (here.getAttribute(name) !== value && !(name === "open" && here.nodeName === "DETAILS")) here.setAttribute(name, value);
    }
    const old = [...here.childNodes], now = [...there.childNodes];
    now.forEach((child, i) => old[i] ? match(old[i], child) : here.append(document.importNode(child, true)));
    old.slice(now.length).forEach((child) => child.remove());
  }
}

async function update() {
  clearTimeout(timer);
  try {
    const answer = await fetch(location.href, { cache: "no-store" });
    if (answer.redirected) return location.replace(answer.url);  // finished, or signed out
    if (answer.ok) {
      const page = new DOMParser().parseFromString(await answer.text(), "text/html");
      if (!page.querySelector("script[data-seconds]")) return location.reload();  // the work is done
      document.title = page.title;
      match(document.getElementById("main"), page.getElementById("main"));
    }
  } catch {}  // the app or the network is away for a moment: try again
  next();
}

function next() {  // a tab in the background still says how far it is, but asks only once a minute
  clearTimeout(timer);
  timer = setTimeout(update, document.hidden ? Math.max(wait, 60000) : wait);
}

document.addEventListener("visibilitychange", () => document.hidden ? next() : update());
next();
