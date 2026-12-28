// Checks real pages in a frame: sideways scrolling, pale or small text, small targets, text wider than its box,
// cards that are narrower than the header.
// Only for a practice copy that allows frames. A page is a path, or [path, button to press first].
// Example: await audit(["/review", ["/review", ".bar button"]], [390, 800, 1200])
const colour = text => {
  const n = text.match(/[\d.]+/g).map(Number);
  return text.startsWith("color(srgb") ? [n[0] * 255, n[1] * 255, n[2] * 255, n[3] ?? 1] : [n[0], n[1], n[2], n[3] ?? 1];
};
const light = c => {
  const part = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
  return 0.2126 * part(c[0]) + 0.7152 * part(c[1]) + 0.0722 * part(c[2]);
};
const contrast = (a, b) => { const x = light(a), y = light(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
const loaded = frame => new Promise(done => { frame.onload = done; });

function look(d, w, name, out) {
  d.querySelectorAll("details").forEach(x => { x.open = true; });
  const root = d.documentElement;
  if (root.scrollWidth > root.clientWidth) out.push(`${name}: scrolls sideways, ${root.scrollWidth}`);
  // Every row of cards starts at the logo and ends at the last tab.
  const head = d.querySelector(".top .w"), pad = head && w.getComputedStyle(head), at = head?.getBoundingClientRect(), rows = new Map();
  for (const c of d.querySelectorAll("main .sheet,main .band>.w,main .showbar>.w,main .job,main .also>.w,main .side>*")) {
    const box = c.getBoundingClientRect();
    if (!box.height || d.body.matches(".nomenu.door") || c.parentElement.closest(".sheet,.job,.band,.alone")) continue;
    // Home has two columns in a wide window; the first one may hold only text.
    const list = c.closest(".desk")?.querySelector(".w>div")?.getBoundingClientRect(), side = c.closest(".desk")?.querySelector(".side")?.getBoundingClientRect();
    const two = list && side && side.left > list.right, row = two ? "beside" : Math.round(box.top);
    const [left, right, first] = rows.get(row) ?? [two ? list.left : 1e6, two ? side.right : 0, c];
    rows.set(row, [Math.min(left, box.left), Math.max(right, box.right), first]);
  }
  for (const [left, right, c] of rows.values()) {
    const from = Math.round(left - at.left - parseFloat(pad.paddingLeft)), to = Math.round(at.right - parseFloat(pad.paddingRight) - right);
    if (Math.abs(from) > 2 || Math.abs(to) > 2) out.push(`${name}: card isn't as wide as the header, ${from} left and ${to} right "${c.textContent.trim().slice(0, 24)}"`);
  }
  const seen = new Set(), walker = d.createTreeWalker(d.body, 4);
  while (walker.nextNode()) {
    const text = walker.currentNode.textContent.trim(), e = walker.currentNode.parentElement;
    if (!text || e.closest(".vh,svg,[popover],.skip") || !e.getClientRects().length) continue;
    const style = w.getComputedStyle(e), box = e.getBoundingClientRect();
    if (style.visibility === "collapse" || box.width < 3) continue;
    let back = null;
    for (let a = e; a; a = a.parentElement) {
      const under = w.getComputedStyle(a, "::before"), own = w.getComputedStyle(a);
      if (under.content !== "none" && under.position === "absolute" && under.zIndex === "-1" && colour(under.backgroundColor)[3] > 0.9) { back = colour(under.backgroundColor); break; }
      if (colour(own.backgroundColor)[3] > 0.9) { back = colour(own.backgroundColor); break; }
      if (own.backgroundImage.includes("linear-gradient(rgb")) break;
    }
    const size = parseFloat(style.fontSize), big = size >= 24 || (size >= 18.7 && +style.fontWeight >= 700);
    if (size < 14) out.push(`${name}: ${size}px "${text.slice(0, 30)}"`);
    if (!back || e.closest("[disabled],label:has([disabled])")) continue;
    const found = contrast(colour(style.color), back), key = style.color + back + big;
    if (found < (big ? 3 : 4.5) && !seen.has(key)) { seen.add(key); out.push(`${name}: ${found.toFixed(2)} "${text.slice(0, 34)}" ${style.color} on ${back.map(Math.round)}`); }
  }
  for (const t of d.querySelectorAll("button,.btn,input:not([type=radio]):not([type=checkbox]):not([type=hidden]),nav a,summary,.acts a")) {
    const box = t.getBoundingClientRect();
    if (!t.closest("[popover],.vh") && box.height && (box.height < 43.5 || box.width < 43.5)) out.push(`${name}: small target ${Math.round(box.width)}x${Math.round(box.height)} "${t.textContent.trim().slice(0, 24)}"`);
  }
  for (const e of d.querySelectorAll("main p,main h1,main h2,main h3,main td,main .btn")) {
    if (e.scrollWidth > e.clientWidth + 2 && e.clientWidth > 4 && !e.closest(".vh") && w.getComputedStyle(e).display !== "inline") out.push(`${name}: wider than its box "${e.textContent.trim().slice(0, 30)}"`);
  }
  const ids = [...d.querySelectorAll("[id]")].map(e => e.id), twice = ids.filter((id, i) => ids.indexOf(id) !== i);
  if (twice.length) out.push(`${name}: used twice, id ${twice.slice(0, 3)}`);
}

async function audit(pages, widths) {
  const out = [];
  await Promise.all(widths.map(async width => {
    const frame = document.createElement("iframe");
    frame.style.cssText = `width:${width}px;height:900px;position:absolute;left:0;top:0;visibility:hidden`;
    document.body.append(frame);
    for (const page of pages) {
      const [path, press] = [].concat(page);
      frame.src = "about:blank"; await loaded(frame);
      frame.src = path; await loaded(frame);
      if (press) { const next = loaded(frame); frame.contentDocument.querySelector(press).click(); await next; }
      look(frame.contentDocument, frame.contentWindow, `${width} ${path}${press ? " then " + press : ""}`, out);
    }
    frame.remove();
  }));
  return out;
}
