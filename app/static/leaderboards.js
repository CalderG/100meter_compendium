// Leaderboards: fetches the season's best marks (/api/leaderboards/<year>?wind=) and shows them,
// CHUNK rows at a time as the table is scrolled. The Season menu and the wind menu in the Wind
// Reading heading swap the list without reloading, and put ?year= and ?wind= in the address.
// The Glicko Ratings, Finishing Time Average and Percentage of Sub-10 Runs buttons swap the season
// bests for the season's Glicko ratings (/api/leaderboards/<year>/ratings, ?board=glicko), finishing
// time averages (/api/leaderboards/<year>/averages?mode=, ?board=fta, with ?fta=corrected from the
// menu in the heading), the same over finals only (/api/leaderboards/<year>/averages-finals,
// ?board=ffta, with ?ffta=corrected) or percentages of sub-10 runs (/api/leaderboards/<year>/sub10?mode=,
// ?board=st, with ?st=corrected), or the same over finals only (/api/leaderboards/<year>/sub10-finals,
// ?board=stf, with ?stf=corrected), each with its own columns. The shown list's button reads Season Bests and goes back.
// The From/to dates replace the season with any date range (?from=&to=, "range" in place of the
// year in each list's URL): the Season menu then shows XXXX, picking a year goes back to that whole
// season, and Reset to the season picked last. The search under the Season menu scrolls the table to
// the sprinter whose name matches (Enter again for the next one), and its ✕ clears it.
(() => {
  "use strict";

  const CHUNK = 200;
  const section = document.getElementById("leaderboard");
  const yearSelect = document.getElementById("leaderboard-year");
  const customOption = document.getElementById("leaderboard-year-custom");
  const fromInput = document.getElementById("leaderboard-from");
  const toInput = document.getElementById("leaderboard-to");
  const resetButton = document.getElementById("leaderboard-range-reset");
  const seasons = new Set([...yearSelect.options].map((o) => o.value).filter(Boolean));
  let resetYear = section.dataset.resetYear;
  const windSelect = document.getElementById("leaderboard-wind");
  const windValue = document.getElementById("leaderboard-wind-value");
  const body = document.getElementById("leaderboard-rows");
  const scroller = document.getElementById("leaderboard-scroll");
  const more = document.getElementById("leaderboard-more");
  const message = document.getElementById("leaderboard-message");
  const count = document.getElementById("leaderboard-count");
  const ftaSelect = document.getElementById("leaderboard-fta");
  const ftaValue = document.getElementById("leaderboard-fta-value");
  const fftaSelect = document.getElementById("leaderboard-ffta");
  const fftaValue = document.getElementById("leaderboard-ffta-value");
  const stSelect = document.getElementById("leaderboard-st");
  const stValue = document.getElementById("leaderboard-st-value");
  const stfSelect = document.getElementById("leaderboard-stf");
  const stfValue = document.getElementById("leaderboard-stf-value");
  const boardButtons = section.querySelectorAll("button.leaderboard-board");
  const heads = section.querySelectorAll("thead[data-board]");
  const table = document.getElementById("leaderboard-table");
  const lists = new Map();         // "year|bests|wind", "year|glicko|", "year|fta|mode", "year|st|mode" -> rows, or the request for them
  let board = [...boardButtons].find((b) => b.getAttribute("aria-pressed") === "true")?.dataset.board ?? "bests";
  let rows = [], shown = 0, current = "";

  const athleteUrl = (id) => section.dataset.athleteUrl.replace(/0$/, String(id));
  const flagUrl = (code) => section.dataset.flagUrl.replace("XXX", code);

  function flag(code) {
    const img = document.createElement("img");
    img.className = "flag"; img.src = flagUrl(code); img.alt = ""; img.loading = "lazy";
    return img;
  }

  function cell(tr, text, className) {
    const td = document.createElement("td");
    if (className) td.className = className;
    if (text != null) td.textContent = text;
    tr.append(td);
    return td;
  }

  function row(r) {
    const tr = document.createElement("tr");
    cell(tr, r.rank, "num");
    if (board === "glicko") {
      // The whole number, with the tenth in gray only where another athlete has the same whole number.
      const rating = cell(tr, String(r.whole), "num mark");
      if (r.shared) {
        const tenth = document.createElement("span");
        tenth.className = "rating-tenth";
        tenth.textContent = ` (.${r.tenth})`;
        rating.append(tenth);
      }
    } else if (board === "fta") {
      cell(tr, r.fta.toFixed(2), "num mark").title = `${r.races} ${r.races === 1 ? "race" : "races"}`;
    } else if (board === "ffta") {
      cell(tr, r.fta.toFixed(2), "num mark").title = `${r.races} ${r.races === 1 ? "final" : "finals"}`;
    } else if (board === "st") {
      cell(tr, `${r.pct.toFixed(1)}%`, "num mark").title = `${r.races} races`;
    } else if (board === "stf") {
      cell(tr, `${r.pct.toFixed(1)}%`, "num mark").title = `${r.races} ${r.races === 1 ? "final" : "finals"}`;
    } else {
      cell(tr, r.result.toFixed(2), "num mark");
      cell(tr, r.wind == null ? "" : r.wind.toFixed(1), "num");
    }
    const name = cell(tr);
    const a = document.createElement("a");
    a.href = athleteUrl(r.id);
    a.textContent = r.name ?? `Athlete ${r.id}`;
    if (r.same_name) {
      const id = document.createElement("span");
      id.className = "athlete-id";
      id.textContent = ` (${r.id})`;
      a.append(id);
    }
    name.append(a);
    name.title = a.textContent;           // in full, where a long name ends in "…"
    const country = cell(tr);
    if (r.country) {
      const span = document.createElement("span");
      span.title = r.country_name || r.country;
      if (r.flag) span.append(flag(r.country));
      span.append(r.country);
      country.append(span);
    }
    cell(tr, r.dob ?? "");
    if (board !== "bests") return tr;
    cell(tr, r.place ?? "", "num");
    cell(tr, r.round ?? "");
    // The venue, then its country's flag and code in parentheses.
    const venue = cell(tr, r.venue ?? "");
    if (r.venue_country) {
      venue.append(`${r.venue ? " " : ""}(`);
      if (r.venue_flag) venue.append(flag(r.venue_country));
      venue.append(`${r.venue_country})`);
      venue.title = [r.venue, r.venue_country_name || r.venue_country].filter(Boolean).join(", ");
    }
    cell(tr, r.date ?? "");
    return tr;
  }

  function showMore() {
    if (shown >= rows.length) return;
    const frag = document.createDocumentFragment();
    for (const r of rows.slice(shown, shown + CHUNK)) frag.append(row(r));
    body.append(frag);
    shown = Math.min(rows.length, shown + CHUNK);
  }

  // Adds rows while the end of the table is in (or near) view.
  const observer = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting)) showMore();
  }, { root: scroller, rootMargin: "600px 0px" });
  observer.observe(more);

  // option: the wind menu's value for season bests, the menu in the heading's for averages and sub-10s.
  // period: a year, or "range" with the From and To dates in range.
  function fetchList(period, range, which, option) {
    const key = `${period}|${range}|${which}|${option}`;
    if (!lists.has(key)) {
      const y = encodeURIComponent(period);
      let url = which === "glicko" ? section.dataset.ratingsUrl.replace("YEAR", y)
        : which === "fta" ? section.dataset.averagesUrl.replace("YEAR", y) + `?mode=${option}`
        : which === "ffta" ? section.dataset.averagesFinalsUrl.replace("YEAR", y) + `?mode=${option}`
        : which === "st" ? section.dataset.sub10Url.replace("YEAR", y) + `?mode=${option}`
        : which === "stf" ? section.dataset.sub10FinalsUrl.replace("YEAR", y) + `?mode=${option}`
        : section.dataset.url.replace("YEAR", y) + `?wind=${option}`;
      if (period === "range") url += `${url.includes("?") ? "&" : "?"}${range}`;
      lists.set(key, fetch(url).then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
      }).catch((err) => { lists.delete(key); throw err; }));
    }
    return lists.get(key);
  }

  function showBoard() {
    for (const head of heads) head.hidden = head.dataset.board !== board;
    table.dataset.board = board;          // its minimum width (leaderboards.css)
    for (const b of boardButtons) {
      const on = b.dataset.board === board;
      b.setAttribute("aria-pressed", String(on));
      b.textContent = on ? "Season Bests" : b.dataset.label;
      b.value = on ? "bests" : b.dataset.board;
    }
  }

  const MESSAGES = {
    bests: ["The leaderboard could not be loaded.", "No season bests for this selection."],
    glicko: ["The Glicko ratings could not be loaded. They may not have been built yet.", "No Glicko ratings for this season."],
    fta: ["The finishing time averages could not be loaded.", "No results for this season."],
    ffta: ["The finishing finals time averages could not be loaded.", "No finals for this season."],
    st: ["The percentages of sub-10 runs could not be loaded.", "No results for this season."],
    stf: ["The percentages of sub-10 final runs could not be loaded.", "No finals for this season."],
  };

  async function load() {
    const period = yearSelect.value || "range";
    const range = period === "range" ? `from=${fromInput.value}&to=${toInput.value}` : "";
    const option = { bests: windSelect.value, fta: ftaSelect.value, ffta: fftaSelect.value, st: stSelect.value, stf: stfSelect.value }[board] ?? "";
    const key = current = `${period}|${range}|${board}|${option}`;
    windValue.value = windSelect.value;
    ftaValue.value = ftaSelect.value;
    fftaValue.value = fftaSelect.value;
    stValue.value = stSelect.value;
    stfValue.value = stfSelect.value;
    showBoard();
    body.replaceChildren();
    rows = []; shown = 0; found = -1;
    message.hidden = false; message.textContent = "Loading…";
    count.textContent = "";
    let list;
    try {
      list = await fetchList(period, range, board, option);
    } catch {
      if (key === current) message.textContent = MESSAGES[board][0];
      return;
    }
    if (key !== current) return;      // another season or wind was picked meanwhile
    rows = list;
    message.hidden = rows.length > 0;
    message.textContent = rows.length ? "" : MESSAGES[board][1];
    count.textContent = `${rows.length.toLocaleString()} sprinters`;
    scroller.scrollTop = 0;
    showMore();
    if (findInput.value.trim()) find(false);   // the same sprinter in the new list
  }

  // ---- find a sprinter ---------------------------------------------------------------
  const findInput = document.getElementById("leaderboard-find");
  const findClear = document.getElementById("leaderboard-find-clear");
  const findStatus = document.getElementById("leaderboard-find-status");
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let found = -1, lastQuery = "";     // the row shown as found (index in rows), and what found it

  // Lower case, accents dropped, anything but letters and digits a space (as h2h_network.normalize).
  const normalize = (text) => (text || "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "")
    .toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  // Every word typed starts one of the name's words, in any order: "bolt", "usain b", "bolt usain".
  const matches = (r, words) => {
    const name = normalize(r.name).split(" ");
    return words.every((w) => name.some((n) => n.startsWith(w)));
  };

  function say(text, missing = false) {
    findStatus.textContent = text;
    findStatus.classList.toggle("missing", missing);
  }

  // Smooth over a short way; a long way (thousands of rows) jumps, as smooth scrolling would crawl.
  function scrollTableTo(top) {
    const near = Math.abs(top - scroller.scrollTop) < scroller.clientHeight * 2;
    scroller.scrollTo({ top, behavior: near && !reduceMotion ? "smooth" : "auto" });
  }

  function markFound(i) {
    body.querySelector("tr.found")?.classList.remove("found");
    found = i;
    if (i < 0) return;
    while (shown <= i) showMore();       // the rows are added as the table scrolls; add up to this one
    const tr = body.children[i];
    tr.classList.add("found");
    const top = tr.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
    scrollTableTo(top - (scroller.clientHeight - tr.offsetHeight) / 2);
  }

  // next: go on to the following match of the same search, wrapping round to the first.
  function find(next) {
    const query = findInput.value.trim();
    const words = normalize(query).split(" ").filter(Boolean);
    if (!words.length) { markFound(-1); say(""); return; }
    if (!rows.length) return;            // still loading; load() searches when it is done
    const hits = [];
    rows.forEach((r, i) => { if (matches(r, words)) hits.push(i); });
    if (!hits.length) {
      markFound(-1);
      say(`No sprinter named “${query}” in this list.`, true);
      return;
    }
    let k = next && query === lastQuery ? hits.findIndex((i) => i > found) : 0;
    if (k < 0) k = 0;
    lastQuery = query;
    markFound(hits[k]);
    say(hits.length > 1 ? `${k + 1} of ${hits.length} — Enter for the next` : "");
  }

  function clearFind() {
    findInput.value = "";
    findClear.hidden = true;
    lastQuery = "";
    markFound(-1);
    say("");
    scrollTableTo(0);
    findInput.focus();
  }

  findInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); find(true); }
    else if (e.key === "Escape" && findInput.value) { e.preventDefault(); clearFind(); }
  });
  findInput.addEventListener("input", () => {
    findClear.hidden = !findInput.value;
    if (!findInput.value.trim()) { markFound(-1); say(""); }
  });
  findClear.addEventListener("click", clearFind);

  function setParams() {
    const url = new URL(location.href);
    if (yearSelect.value) {
      url.searchParams.set("year", yearSelect.value);
      url.searchParams.delete("from"); url.searchParams.delete("to");
    } else {
      url.searchParams.delete("year");
      url.searchParams.set("from", fromInput.value); url.searchParams.set("to", toInput.value);
    }
    if (windSelect.value === "legal") url.searchParams.delete("wind"); else url.searchParams.set("wind", windSelect.value);
    if (board === "bests") url.searchParams.delete("board"); else url.searchParams.set("board", board);
    if (ftaSelect.value === "raw") url.searchParams.delete("fta"); else url.searchParams.set("fta", ftaSelect.value);
    if (fftaSelect.value === "raw") url.searchParams.delete("ffta"); else url.searchParams.set("ffta", fftaSelect.value);
    if (stSelect.value === "raw") url.searchParams.delete("st"); else url.searchParams.set("st", stSelect.value);
    if (stfSelect.value === "raw") url.searchParams.delete("stf"); else url.searchParams.set("stf", stfSelect.value);
    history.replaceState(null, "", url);
  }

  for (const b of boardButtons) {
    b.addEventListener("click", (e) => {
      e.preventDefault();
      board = board === b.dataset.board ? "bests" : b.dataset.board;
      setParams();
      load();
    });
  }

  // ---- season or date range ----------------------------------------------------------
  function showSeason(year) {
    yearSelect.value = year;
    customOption.hidden = true;
    fromInput.value = `${year}-01-01`;
    toInput.value = `${year}-12-31`;
    resetYear = year;
  }

  yearSelect.addEventListener("change", () => {
    if (!yearSelect.value) return;          // XXXX stays until a year is picked
    showSeason(yearSelect.value);
    setParams(); load();
  });

  // changed: the box the user changed. A "to" date before "from" moves "from" to January 1st of the
  // "to" date's year; a "from" date after "to" swaps the two.
  function datesChanged(changed) {
    let a = fromInput.value, b = toInput.value;
    if (!a || !b) return;                   // wait for both dates to be complete
    if (a > b && changed === toInput) {
      a = fromInput.value = [fromInput.min, `${b.slice(0, 4)}-01-01`].sort().pop();
    } else if (a > b) {
      [a, b] = [b, a]; fromInput.value = a; toInput.value = b;
    }
    const year = a.slice(0, 4);
    if (a === `${year}-01-01` && b === `${year}-12-31` && seasons.has(year)) {
      showSeason(year);                     // a whole season is that season
    } else {
      customOption.hidden = false;
      yearSelect.value = "";
    }
    setParams(); load();
  }
  fromInput.addEventListener("change", () => datesChanged(fromInput));
  toInput.addEventListener("change", () => datesChanged(toInput));
  resetButton.addEventListener("click", () => { showSeason(resetYear); setParams(); load(); });

  for (const s of [windSelect, ftaSelect, fftaSelect, stSelect, stfSelect]) s.addEventListener("change", () => { setParams(); load(); });
  section.querySelector("form").addEventListener("submit", (e) => e.preventDefault());
  // Back/Forward restoring the menus' last values must show that list too.
  window.addEventListener("pageshow", (e) => { if (e.persisted) load(); });

  load();
})();
