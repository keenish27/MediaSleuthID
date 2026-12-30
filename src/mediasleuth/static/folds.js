// Groups of files that fold away. The ones closed stay closed when the page comes back, until the tab is closed. In History
// it opens and closes a group in its place. Without scripts, groups still fold, and History loads the page again.
"use strict";
const how = { duration: matchMedia("(prefers-reduced-motion:reduce)").matches ? 0 : 260, easing: "cubic-bezier(.3,0,.2,1)" };
const page = location.pathname + " " + (document.querySelector("h1")?.textContent ?? "");
const name = (group) => `closed ${page} ${group.querySelector("h2").textContent.replace(/ \(\d+\)$/, "")}`;

function reveal() {  // what a link or an address points at may be in a closed group
  const target = document.getElementById(decodeURIComponent(location.hash.slice(1)));
  const group = target?.closest(".grp") ?? target?.querySelector(".grp");
  if (group && !group.open) {
    group.open = true;
    target.scrollIntoView();
  }
}

document.documentElement.classList.add("still");  // no sliding while the page loads
try {
  for (const group of document.querySelectorAll(".grp")) if (sessionStorage.getItem(name(group))) group.open = false;
  document.addEventListener("toggle", ({ target }) => {
    if (!target.matches(".grp")) return;
    if (target.open) sessionStorage.removeItem(name(target));
    else sessionStorage.setItem(name(target), "yes");
  }, true);
} catch {}  // the browser keeps nothing: every group starts open
reveal();
document.body.offsetHeight;
document.documentElement.classList.remove("still");
addEventListener("hashchange", reveal);

async function turn(link) {
  const answer = await fetch(link.href, { cache: "no-store" });
  if (!answer.ok || answer.redirected) throw answer;
  const heading = new URL(link.href).hash.slice(1), old = link.closest(".hg2");
  const there = new DOMParser().parseFromString(await answer.text(), "text/html").getElementById(heading);
  const now = document.importNode(there.closest(".hg2"), true), closing = now.classList.contains("folded");
  const size = (box) => {
    const { height, paddingTop, paddingBottom, marginTop } = getComputedStyle(box);
    return { height, paddingTop, paddingBottom, marginTop, overflow: "clip" };
  };
  const from = size(old);
  old.replaceWith(now);
  const to = size(now);
  if (closing) {  // the files stay in view until they are gone
    now.replaceWith(old);
    await old.animate([from, to], how).finished;
    old.replaceWith(now);
  } else now.animate([from, to], how);
  history.replaceState(null, "", link.href);
  now.querySelector(".oc").focus({ preventScroll: true });
  if (now.getBoundingClientRect().top < 0) now.scrollIntoView();
}

let turning = false;
document.addEventListener("click", async (event) => {
  const link = event.target.closest("a.oc");
  if (!link || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (turning) return;
  turning = true;
  try {
    await turn(link);
  } catch {
    location.assign(link.href);
  }
  turning = false;
});
