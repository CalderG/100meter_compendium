// Athlete page, Championships: when the medals or rosettes of any part (Olympic Games, World
// Championships, National Championships) run onto a second row, only each part's first row shows,
// and the expand button under them shows the rest; pressed again, it folds them away. Whether
// anything runs over is measured with everything shown, again whenever the window is resized.
// Without this script, everything shows.
(() => {
  "use strict";

  const section = document.getElementById("athlete-medals");
  const button = document.getElementById("medals-expand");
  if (!section || !button) return;
  const label = button.querySelector(".visually-hidden");
  let expanded = false;

  function layout() {
    section.classList.remove("folded");
    section.style.minWidth = "";
    let more = false;
    for (const list of section.querySelectorAll(".medal-list")) {
      const items = [...list.children];
      const first = items[0].getBoundingClientRect().top;
      for (const li of items) {
        const extra = li.getBoundingClientRect().top > first + 1;
        li.classList.toggle("extra", extra);
        more ||= extra;
      }
    }
    button.hidden = !more;
    // Folded, the window keeps its unfolded width, so the button stays put.
    if (more && !expanded) section.style.minWidth = `${section.getBoundingClientRect().width}px`;
    section.classList.toggle("folded", more && !expanded);
    button.setAttribute("aria-expanded", String(expanded));
    label.textContent = expanded ? "Show only the first row of medals and ribbons" : "Show all medals and ribbons";
    button.title = expanded ? "Show fewer" : "Show all";
  }

  button.addEventListener("click", () => {
    expanded = !expanded;
    layout();
  });

  let pending = 0;
  addEventListener("resize", () => {
    cancelAnimationFrame(pending);
    pending = requestAnimationFrame(layout);
  });
  layout();
  // Widths can change once the fonts are in.
  document.fonts?.ready.then(layout);
})();
