// "Select all" in a group of files. It stays hidden without scripts, since each file has a checkbox of its own.
"use strict";
function follow(all) {
  const files = [...all.closest(".grp").querySelectorAll("input[name=tick]:enabled")];
  const show = () => {
    const many = files.filter((file) => file.checked).length;
    all.checked = many > 0 && many === files.length;
    all.indeterminate = many > 0 && many < files.length;
  };
  if (files.length < 2) return;
  all.addEventListener("change", () => {
    for (const file of files) file.checked = all.checked;
  });
  for (const file of files) file.addEventListener("change", show);
  addEventListener("pageshow", show);  // the Back button brings the page's old ticks back
  all.closest(".every").hidden = false;
  show();
}
document.querySelectorAll(".every input").forEach(follow);
