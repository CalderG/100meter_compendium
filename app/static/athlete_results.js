// Athlete page: the Year menu shows that year's summary and results, which are all in the page,
// and puts the year in the address (?year=) without reloading. "View time-corrected results"
// asks first, in a popup (only until its OK has been clicked once), then shows the time-corrected results, ST%, STF%, FTA, FFTA, PB and SB (also in
// the page) until "Return to raw results". The Results / Progression menu swaps the results for
// the Glicko rating graph (athlete_chart.js) and best marks by year, and puts ?view= in the address.
(() => {
  "use strict";

  const section = document.getElementById("athlete-results");
  const select = document.getElementById("results-year");
  const scroller = section.querySelector(".results-scroll");

  function show(year) {
    for (const el of section.querySelectorAll("[data-year]")) el.hidden = el.dataset.year !== year;
    scroller.scrollTop = 0;
  }

  function setParam(name, value) {
    const url = new URL(location.href);
    if (value == null) url.searchParams.delete(name); else url.searchParams.set(name, value);
    history.replaceState(null, "", url);
  }

  select.addEventListener("change", () => {
    show(select.value);
    setParam("year", select.value);
  });

  // ---- Results or Progression ----------------------------------------------------
  const viewSelect = document.getElementById("results-view");
  const chart = window.AthleteChart.create(document.getElementById("rating-chart"), {
    url: section.dataset.ratingsUrl,
    fromInput: document.getElementById("range-from"),
    toInput: document.getElementById("range-to"),
    resetButton: document.getElementById("range-reset"),
  });

  function showView(view) {
    const progression = view === "progression";
    section.classList.toggle("progression", progression);
    if (progression) chart.show();
  }

  viewSelect.addEventListener("change", () => {
    showView(viewSelect.value);
    setParam("view", viewSelect.value === "progression" ? "progression" : null);
  });
  // The form behind the menus works without scripts; with them, nothing is submitted.
  for (const form of section.querySelectorAll("form")) form.addEventListener("submit", (e) => e.preventDefault());

  // Back/Forward restoring the menus' last values must show that year and view too.
  window.addEventListener("pageshow", () => {
    show(select.value);
    showView(viewSelect.value);
  });

  // ---- Peaks (and the head-to-head card under it) beside the results ---------------
  // The column of Peaks and the head-to-head card (.athlete-side) goes to the left of the centred
  // results (.peaks-beside, athlete.css) when it fits between the page's left margin and them with
  // a gap to spare, narrowed to that space (its lines wrapping) down to MIN_REM wide; otherwise it
  // stays above them. The results do not move either way, so their place says where it fits;
  // checked again when they change width.
  const main = section.parentElement, peaks = main.querySelector(".athlete-side");
  const MARGIN = 16, GAP = 16;          // the details window's left margin; the space before the results
  const MIN_REM = 14;
  function placePeaks() {
    peaks.style.maxWidth = "";
    main.classList.add("peaks-beside");
    const room = section.getBoundingClientRect().left - main.getBoundingClientRect().left - MARGIN - GAP;
    const least = MIN_REM * parseFloat(getComputedStyle(document.documentElement).fontSize);
    const beside = !section.classList.contains("progression") && room >= Math.min(peaks.offsetWidth, least);
    main.classList.toggle("peaks-beside", beside);
    if (beside && peaks.offsetWidth > room) peaks.style.maxWidth = `${room}px`;
  }
  if (peaks) {
    new ResizeObserver(placePeaks).observe(section);
    window.addEventListener("resize", placePeaks);
    placePeaks();
  }

  // ---- tapped stat names --------------------------------------------------------
  // Hovering shows a name's title; a tap (touch or pen) shows it too, until the next tap.
  // The same for the names in Peaks, beside the results.
  const NAMES = ".results-stat abbr, .athlete-peaks abbr";
  document.addEventListener("pointerup", (e) => {
    if (e.pointerType === "mouse") return;
    const abbr = e.target.closest(NAMES);
    for (const el of document.querySelectorAll(".results-stat abbr.tip, .athlete-peaks abbr.tip")) if (el !== abbr) el.classList.remove("tip");
    if (abbr) abbr.classList.toggle("tip");
  });

  // ---- raw or time-corrected ---------------------------------------------------
  const modeButton = document.getElementById("results-mode");
  const dialog = document.getElementById("tc-dialog");
  const ok = document.getElementById("tc-ok"), cancel = document.getElementById("tc-cancel");
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const FADE_MS = 250;     // the fade in athlete.css
  let closing = 0;

  // Once OK has been clicked, the popup is not shown again until the page is loaded again.
  let explained = false;

  function setCorrected(on) {
    section.classList.toggle("corrected", on);
    modeButton.setAttribute("aria-pressed", String(on));
    modeButton.textContent = on ? "Return to raw results" : "View time-corrected results";
  }

  function openDialog() {
    clearTimeout(closing);
    dialog.classList.remove("leaving");
    dialog.hidden = false;
    ok.focus();
  }

  function closeDialog() {
    if (dialog.hidden || dialog.classList.contains("leaving")) return;
    modeButton.focus();
    if (reduceMotion) {
      dialog.hidden = true;
      return;
    }
    dialog.classList.add("leaving");
    closing = setTimeout(() => {
      dialog.hidden = true;
      dialog.classList.remove("leaving");
    }, FADE_MS);
  }

  modeButton.addEventListener("click", () => {
    if (section.classList.contains("corrected")) setCorrected(false);
    else if (explained) setCorrected(true);
    else openDialog();
  });
  ok.addEventListener("click", () => {
    explained = true;
    setCorrected(true);
    closeDialog();
  });
  cancel.addEventListener("click", closeDialog);
  // A click on the dimmed page around the box, or Esc, cancels too.
  dialog.addEventListener("mousedown", (e) => { if (e.target === dialog) closeDialog(); });
  dialog.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      closeDialog();
    } else if (e.key === "Tab") {
      // Keep the focus on the two buttons while the popup is open.
      e.preventDefault();
      (document.activeElement === ok ? cancel : ok).focus();
    }
  });
})();
