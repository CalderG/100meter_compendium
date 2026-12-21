// Calendar for the date ranges on the athlete page's Progression view and on Leaderboards, in place
// of the browser's own: every <input type="date" data-picker> gets a calendar button, and its month
// and year arrows (▲ later, ▼ earlier) keep stepping while held down, faster and faster, instead of
// one step per click. Keys held on an arrow speed up the same way. Typing in the box still works.
// Picking a day sets the input and fires its input and change events, so the page's own handlers
// (athlete_chart.js, leaderboards.js) see it as typed; the input's min, max and disabled are kept.
// The browser's own calendar icon is hidden (Chrome, Edge, Safari) or, in Firefox, which has no way
// to hide it, covered by this calendar's button.
(() => {
  "use strict";

  const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December"];
  const WEEKDAYS = ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"];
  const HOLD_DELAY = 400;        // ms before a held arrow starts repeating
  const FIRST_INTERVAL = 160;    // ms between the first repeats
  const MIN_INTERVAL = 25;       // ms between repeats at full speed
  const SPEED_UP = 0.88;         // each repeat comes this much sooner than the last
  // Whether CSS can hide the browser's calendar icon; if not (Firefox), the button covers it.
  const ICON_HIDDEN = CSS.supports?.("selector(::-webkit-calendar-picker-indicator)") ?? false;

  let current = null;            // the open calendar: { input, button, popup, view, focusDay }

  // ---- dates as { y, m (0-11), d } and months as y * 12 + m -------------------------------------
  function parse(value) {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || "");
    return match ? { y: +match[1], m: +match[2] - 1, d: +match[3] } : null;
  }
  const iso = (y, m, d) => `${String(y).padStart(4, "0")}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
  const daysIn = (y, m) => new Date(Date.UTC(y, m + 1, 0)).getUTCDate();
  const monthOf = (date) => date.y * 12 + date.m;

  function bounds(input) {
    const min = parse(input.min), max = parse(input.max);
    return { min, max, first: min ? monthOf(min) : -Infinity, last: max ? monthOf(max) : Infinity };
  }

  // ---- one input ---------------------------------------------------------------------------
  function enhance(input) {
    const field = document.createElement("span");
    field.className = ICON_HIDDEN ? "date-field" : "date-field cover";
    input.replaceWith(field);
    field.append(input);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "date-field-open";
    button.setAttribute("aria-haspopup", "dialog");
    button.setAttribute("aria-label", `Choose ${input.labels?.[0]?.textContent.trim().toLowerCase() || "a"} date`);
    button.innerHTML = '<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="2" y="3" width="12" height="11" rx="1.5"/><path d="M2 6.5h12M5 1.5v3M11 1.5v3"/></svg>';
    field.append(button);
    button.disabled = input.disabled;
    // athlete_chart.js turns the inputs off while it loads; the button follows.
    new MutationObserver(() => { button.disabled = input.disabled; if (input.disabled && current?.input === input) close(); })
      .observe(input, { attributes: true, attributeFilter: ["disabled"] });

    button.addEventListener("click", () => (current?.input === input ? close(true) : open(input, button)));
    // Alt+Down and F4 open this calendar rather than the browser's.
    input.addEventListener("keydown", (e) => {
      if ((e.altKey && e.key === "ArrowDown") || e.key === "F4") {
        e.preventDefault();
        open(input, button);
      }
    });
  }

  // ---- the calendar ------------------------------------------------------------------------
  function open(input, button) {
    if (input.disabled) return;
    close();
    const { first, last, max } = bounds(input);
    const now = new Date();
    const start = parse(input.value) || max || { y: now.getFullYear(), m: now.getMonth(), d: now.getDate() };
    const popup = document.createElement("div");
    popup.className = "date-picker";
    popup.setAttribute("role", "dialog");
    popup.setAttribute("aria-label", button.getAttribute("aria-label"));
    popup.innerHTML = `
      <div class="dp-head">
        <div class="dp-spin" data-unit="1">
          <span class="dp-label dp-month" aria-live="polite"></span>
          <button type="button" class="dp-step" data-step="1" aria-label="Later month">▲</button>
          <button type="button" class="dp-step" data-step="-1" aria-label="Earlier month">▼</button>
        </div>
        <div class="dp-spin" data-unit="12">
          <span class="dp-label dp-year" aria-live="polite"></span>
          <button type="button" class="dp-step" data-step="1" aria-label="Later year">▲</button>
          <button type="button" class="dp-step" data-step="-1" aria-label="Earlier year">▼</button>
        </div>
      </div>
      <table class="dp-grid" role="grid">
        <thead><tr>${WEEKDAYS.map((d) => `<th scope="col">${d}</th>`).join("")}</tr></thead>
        <tbody></tbody>
      </table>
      <p class="dp-hint">Hold an arrow to move faster</p>`;
    document.body.append(popup);
    current = { input, button, popup, view: Math.min(last, Math.max(first, monthOf(start))), focusDay: start.d };
    for (const spin of popup.querySelectorAll(".dp-spin")) {
      for (const step of spin.querySelectorAll(".dp-step")) {
        holdable(step, () => move(+step.dataset.step * +spin.dataset.unit));
      }
    }
    popup.addEventListener("keydown", onKey);
    button.setAttribute("aria-expanded", "true");
    render();
    place();
    popup.querySelector(".dp-day[tabindex='0']")?.focus();
  }

  function close(refocus = false) {
    if (!current) return;
    const { popup, button } = current;
    current = null;
    popup.remove();
    button.setAttribute("aria-expanded", "false");
    if (refocus) button.focus();
  }

  // Shows the month the view moved to; false when it is already at the earliest or latest allowed.
  function move(months) {
    if (!current) return false;
    const { first, last } = bounds(current.input);
    const next = Math.min(last, Math.max(first, current.view + months));
    if (next === current.view) return false;
    current.view = next;
    render();
    return true;
  }

  function render() {
    const { input, popup, view } = current;
    const { min, max, first, last } = bounds(input);
    const y = Math.floor(view / 12), m = view % 12;
    popup.querySelector(".dp-month").textContent = MONTHS[m];
    popup.querySelector(".dp-year").textContent = y;
    const steps = popup.querySelectorAll(".dp-spin");
    const [monthUp, monthDown] = steps[0].querySelectorAll(".dp-step");
    const [yearUp, yearDown] = steps[1].querySelectorAll(".dp-step");
    monthUp.disabled = view >= last; monthDown.disabled = view <= first;
    yearUp.disabled = view >= last; yearDown.disabled = view <= first;

    const selected = parse(input.value);
    const lo = min ? iso(min.y, min.m, min.d) : "", hi = max ? iso(max.y, max.m, max.d) : "9999-12-31";
    const days = daysIn(y, m);
    current.focusDay = Math.min(Math.max(1, current.focusDay), days);
    const lead = new Date(Date.UTC(y, m, 1)).getUTCDay();
    const rows = [];
    let cells = Array.from({ length: lead }, () => "<td></td>");
    for (let d = 1; d <= days; d++) {
      const value = iso(y, m, d);
      const off = value < lo || value > hi;
      const isSelected = selected && selected.y === y && selected.m === m && selected.d === d;
      cells.push(`<td><button type="button" class="dp-day${isSelected ? " selected" : ""}" data-day="${d}"
        tabindex="${d === current.focusDay ? 0 : -1}" aria-label="${MONTHS[m]} ${d}, ${y}"
        ${isSelected ? 'aria-selected="true"' : ""}${off ? " disabled" : ""}>${d}</button></td>`);
      if (cells.length === 7) { rows.push(`<tr>${cells.join("")}</tr>`); cells = []; }
    }
    if (cells.length) rows.push(`<tr>${cells.join("")}${"<td></td>".repeat(7 - cells.length)}</tr>`);
    const body = popup.querySelector("tbody");
    const hadFocus = body.contains(document.activeElement);   // a day, about to be replaced
    body.innerHTML = rows.join("");
    for (const day of body.querySelectorAll(".dp-day")) day.addEventListener("click", () => pick(+day.dataset.day));
    if (hadFocus) body.querySelector(".dp-day[tabindex='0']")?.focus();
  }

  function pick(d) {
    const { input, view } = current;
    input.value = iso(Math.floor(view / 12), view % 12, d);
    close(true);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  // Below the box, or above it when there is no room underneath; inside the window either way.
  function place() {
    const { popup, input } = current;
    const field = input.parentElement.getBoundingClientRect();
    const box = popup.getBoundingClientRect();
    const left = Math.max(8, Math.min(field.left, innerWidth - box.width - 8));
    const below = field.bottom + 6 + box.height <= innerHeight || field.top - 6 - box.height < 0;
    popup.style.left = `${left + scrollX}px`;
    popup.style.top = `${(below ? field.bottom + 6 : field.top - 6 - box.height) + scrollY}px`;
  }

  // ---- held arrows -------------------------------------------------------------------------
  // step() moves once and says whether it could; a held pointer repeats it after HOLD_DELAY, sooner
  // each time down to MIN_INTERVAL. Held Enter or Space (the keyboard's own repeat) takes bigger
  // steps the longer it is held.
  function holdable(button, step) {
    let timer = 0, interval = FIRST_INTERVAL, repeats = 0;
    const stop = () => { clearTimeout(timer); timer = 0; };
    const tick = () => {
      if (!step()) return stop();
      interval = Math.max(MIN_INTERVAL, interval * SPEED_UP);
      timer = setTimeout(tick, interval);
    };
    button.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 || button.disabled) return;
      e.preventDefault();                 // no focus change or text selection while held
      button.setPointerCapture(e.pointerId);
      stop();
      if (!step()) return;
      interval = FIRST_INTERVAL;
      timer = setTimeout(tick, HOLD_DELAY);
    });
    for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) button.addEventListener(type, stop);
    button.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" && e.key !== " ") return;
      e.preventDefault();
      repeats = e.repeat ? repeats + 1 : 0;
      for (let i = repeats < 8 ? 1 : repeats < 20 ? 2 : 4; i > 0 && step(); i--);
    });
    button.addEventListener("keyup", () => { repeats = 0; });
  }

  // ---- keys in the calendar ------------------------------------------------------------------
  function onKey(e) {
    if (e.key === "Escape") {
      e.preventDefault();
      close(true);
      return;
    }
    if (e.key === "Tab") {                // keep Tab inside the calendar
      const items = [...current.popup.querySelectorAll("button:not([disabled])")]
        .filter((b) => !b.classList.contains("dp-day") || b.tabIndex === 0);
      const i = items.indexOf(document.activeElement);
      if (i === -1) return;
      e.preventDefault();
      items[(i + (e.shiftKey ? -1 : 1) + items.length) % items.length].focus();
      return;
    }
    const day = e.target.closest?.(".dp-day");
    if (!day) return;
    const moves = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
    if (e.key in moves) {
      e.preventDefault();
      const { view } = current;
      const date = new Date(Date.UTC(Math.floor(view / 12), view % 12, +day.dataset.day + moves[e.key]));
      const target = date.getUTCFullYear() * 12 + date.getUTCMonth();
      if (target !== view && !move(target - view)) return;
      current.focusDay = date.getUTCDate();
      render();
      current.popup.querySelector(".dp-day[tabindex='0']")?.focus();
    } else if (e.key === "PageUp" || e.key === "PageDown") {
      // As the arrows: Page Up a month (Shift, a year) later, Page Down earlier.
      e.preventDefault();
      if (move((e.key === "PageUp" ? 1 : -1) * (e.shiftKey ? 12 : 1))) {
        current.popup.querySelector(".dp-day[tabindex='0']")?.focus();
      }
    }
  }

  // Esc closes the calendar wherever the focus is.
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && current && !current.popup.contains(e.target)) {
      e.preventDefault();
      close(true);
    }
  });

  // Clicks elsewhere, or the window changing size, close the calendar; scrolling keeps it by its box.
  document.addEventListener("pointerdown", (e) => {
    if (current && !current.popup.contains(e.target) && !current.button.contains(e.target)) close();
  });
  window.addEventListener("resize", () => close());
  window.addEventListener("scroll", () => current && place(), true);

  for (const input of document.querySelectorAll('input[type="date"][data-picker]')) enhance(input);
})();
