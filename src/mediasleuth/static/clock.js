// Says when the download limit resets by the reader's own clock, because the server's is often on UTC. It counts down while
// the page is open. Without scripts, the page says only how long it takes.
"use strict";

function span(minutes) {
  const parts = [[Math.floor(minutes / 60), "hour"], [minutes % 60, "minute"]];
  return parts.filter(([many]) => many).map(([many, unit]) => `${many} ${unit}${many === 1 ? "" : "s"}`).join(" and ");
}

function words(at, about, now) {
  if (now >= at) return "now";
  const clock = at.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const days = Math.round((new Date(at).setHours(12, 0, 0, 0) - new Date(now).setHours(12, 0, 0, 0)) / 86400000);
  const day = days === 0 ? "" : days === 1 ? " tomorrow" : ` on ${at.toLocaleDateString("en", { weekday: "long" })}`;
  return `after ${about}${clock}${day} (in ${about}${span(Math.ceil((at - now) / 60000))})`;
}

function tell() {
  for (const element of document.querySelectorAll("time[datetime]")) {
    const said = words(new Date(element.dateTime), "about" in element.dataset ? "about " : "", new Date());
    if (element.textContent !== said) element.textContent = said;
  }
}

tell();
setInterval(tell, 15000);
document.addEventListener("visibilitychange", tell);
new MutationObserver(tell).observe(document.getElementById("main"), { childList: true, "characterData": true, subtree: true });
