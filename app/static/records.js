// Records: the world record's progression (/api/records, oldest first). The graph on the left is
// athlete_chart.js's, with the same zooming, drawn as steps (each record stands until the next) with
// 10 seconds in the middle of its time axis; clicking a circle shows the record and scrolls the
// table on the right, newest first, to its row, which flashes gold. The slider moves the date the
// records end on, from the first record's date to today, and puts it in the address (?date=).
// The Age Records menu swaps the world record for the Under 20, 18 or 16 record (?age=u20, u18 or
// u16; /api/records?age=), and Senior swaps it back; the slider keeps its date where it can.
// The Area Records menu does the same for a continent's record (?area=, /api/records?area=), and
// World swaps it back; the two menus combine (the European Under-20 record, say).
// Each record holder has their own colour and point shape, for their points, the line after each
// one, the legend under the graph and the mark beside their name in the table.
(() => {
  "use strict";

  const DAY = 864e5;
  const section = document.getElementById("records");
  const body = document.getElementById("records-rows");
  const scroller = document.getElementById("records-scroll");
  const message = document.getElementById("records-message");
  const count = document.getElementById("records-count");
  const slider = document.getElementById("records-end");
  const endLabel = document.getElementById("records-end-label");
  const startLabel = document.getElementById("records-start");
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const athleteUrl = (id) => section.dataset.athleteUrl.replace(/0$/, String(id));
  const flagUrl = (code) => section.dataset.flagUrl.replace("XXX", code);
  const parseIso = (s) => {
    const m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(s || "");
    return m ? Date.UTC(+m[1], +m[2] - 1, +m[3]) : NaN;
  };
  const isoOf = (t) => new Date(t).toISOString().slice(0, 10);
  const usOf = (t) => { const d = new Date(t); return `${d.getUTCMonth() + 1}/${d.getUTCDate()}/${d.getUTCFullYear()}`; };
  const now = new Date();
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());

  let all = [];          // every record, oldest first, each with its index (i)
  let first = today;     // the first record's date
  const AGES = { senior: null, u20: "Under-20", u18: "Under-18", u16: "Under-16" };
  // Each area's adjective, for the titles ("Evolution of the Asian Record").
  const AREAS = {
    world: null, asia: "Asian", africa: "African", australia: "Australian", europe: "European",
    north_america: "North American", south_america: "South American",
  };
  let age = "senior", area = "world";
  const lists = new Map();   // "age|area" -> the request for its records

  // Record holders, in the order they first set a record, take the eight colours in turn (the
  // dataviz reference palette's dark steps, validated on this chart's surface #0b101c), and a new
  // shape after each eight: a ninth holder is a blue square, so no two holders look the same.
  const PALETTE = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767"];
  const SHAPES = ["circle", "square", "diamond", "triangle"];
  let styles = new Map();    // athleteId -> {color, shape}, from the whole list so the slider never repaints

  function holderStyles(list) {
    const out = new Map();
    for (const r of list) {
      if (out.has(r.id)) continue;
      const k = out.size;
      out.set(r.id, { color: PALETTE[k % PALETTE.length], shape: SHAPES[Math.floor(k / PALETTE.length) % SHAPES.length] });
    }
    return out;
  }

  // A small picture of a holder's point, for the legend and the table.
  function swatch(id) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "holder-mark");
    svg.setAttribute("viewBox", "0 0 14 14");
    svg.setAttribute("aria-hidden", "true");
    const { color, shape } = styles.get(id);
    window.AthleteChart.marker(shape, 7, 7, 4.6, svg).setAttribute("fill", color);
    return svg;
  }

  function nameLink(r) {
    const a = document.createElement("a");
    a.href = athleteUrl(r.id);
    a.textContent = r.name ?? `Athlete ${r.id}`;
    if (r.same_name) {
      const id = document.createElement("span");
      id.className = "athlete-id";
      id.textContent = ` (${r.id})`;
      a.append(id);
    }
    return a;
  }

  // ---- the graph -------------------------------------------------------------------------
  const chart = window.AthleteChart.create(document.getElementById("records-chart"), {
    resetButton: document.getElementById("records-reset"),
    yOf: (r) => r.result, dateOf: (r) => r.iso,
    xTitle: "Year", yTitle: "Time (s)",
    step: true, centerY: 10, minYSpan: 0.05, minPad: 0.05,
    label: "The record over time. Arrow keys move between records, + and − zoom, 0 resets, Esc closes a record.",
    texts: { loading: "Loading records…", empty: "No records up to this date.", failed: "The records could not be loaded" },
    // As the athlete page's popup, with the sprinter's name and without the place and rating.
    describe(r, { line, labelled }) {
      line("chart-popup-date").textContent = r.date;
      line("chart-popup-name").append(nameLink(r));
      line().textContent = [r.venue, r.venue_country_name || r.venue_country].filter(Boolean).join(", ");
      line().textContent = r.round || "";
      labelled("Result", r.result.toFixed(2));
    },
    onSelect: (r) => flashRow(r.i),
    styleOf: (r) => styles.get(r.id),
  });
  const legend = document.getElementById("records-legend");

  // ---- the table ---------------------------------------------------------------------------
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

  // The leaderboard's season-best row, without its rank and place.
  function row(r) {
    const tr = document.createElement("tr");
    tr.dataset.i = r.i;
    cell(tr, r.result.toFixed(2), "num mark");
    cell(tr, r.wind == null ? "" : r.wind.toFixed(1), "num");
    const name = cell(tr);
    const a = nameLink(r);
    name.append(swatch(r.id), a);
    name.title = a.textContent;
    const country = cell(tr);
    if (r.country) {
      const span = document.createElement("span");
      span.title = r.country_name || r.country;
      if (r.flag) span.append(flag(r.country));
      span.append(r.country);
      country.append(span);
    }
    cell(tr, r.dob ?? "");
    cell(tr, r.round ?? "");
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

  // Scroll the record's row to the middle of the table and flash it gold.
  function flashRow(i) {
    const tr = body.querySelector(`tr[data-i="${i}"]`);
    if (!tr) return;
    const top = tr.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop;
    scroller.scrollTo({ top: top - (scroller.clientHeight - tr.offsetHeight) / 2, behavior: reduceMotion ? "auto" : "smooth" });
    tr.classList.remove("flash");
    void tr.offsetWidth;                  // restart the animation when it is already running
    tr.classList.add("flash");
  }
  body.addEventListener("animationend", (e) => e.target.closest("tr")?.classList.remove("flash"));

  // ---- the slider: the date the records end on -----------------------------------------------
  function update() {
    const end = first + Number(slider.value) * DAY;
    const endIso = isoOf(end);
    const shown = all.filter((r) => r.iso <= endIso);
    endLabel.textContent = Number(slider.value) >= Number(slider.max) ? `${usOf(end)} (today)` : usOf(end);
    slider.style.setProperty("--fill", `${(100 * Number(slider.value)) / Math.max(1, Number(slider.max))}%`);
    body.replaceChildren(...shown.slice().reverse().map(row));
    message.hidden = shown.length > 0;
    message.textContent = shown.length ? "" : "No records up to this date.";
    count.textContent = `${shown.length} ${shown.length === 1 ? "record" : "records"}`;
    // The legend: each holder of the records shown, in the order they first held it.
    const holders = [...new Map(shown.map((r) => [r.id, r])).values()];
    legend.replaceChildren(...holders.map((r) => {
      const li = document.createElement("li");
      li.append(swatch(r.id), r.name ?? `Athlete ${r.id}`);
      return li;
    }));
    chart.setData(shown, end);
  }

  // The slider's date, or null when it is at today.
  function endDate() {
    return Number(slider.value) >= Number(slider.max) ? null : first + Number(slider.value) * DAY;
  }

  function setParams() {
    const url = new URL(location.href);
    const end = endDate();
    if (end == null) url.searchParams.delete("date"); else url.searchParams.set("date", isoOf(end));
    if (age === "senior") url.searchParams.delete("age"); else url.searchParams.set("age", age);
    if (area === "world") url.searchParams.delete("area"); else url.searchParams.set("area", area);
    history.replaceState(null, "", url);
  }

  slider.addEventListener("input", update);
  slider.addEventListener("change", setParams);

  // ---- data ----------------------------------------------------------------------------------
  function fetchList(key) {
    if (!lists.has(key)) {
      const params = new URLSearchParams();
      if (age !== "senior") params.set("age", age);
      if (area !== "world") params.set("area", area);
      const query = params.toString();
      const url = query ? `${section.dataset.url}?${query}` : section.dataset.url;
      lists.set(key, fetch(url)
        .then((res) => { if (!res.ok) throw new Error(`HTTP ${res.status}`); return res.json(); })
        .catch((err) => { lists.delete(key); throw err; }));
    }
    return lists.get(key);
  }

  // The graph's title: "Evolution of the World Record" for the world's senior record, the age group
  // in place of "World" ("Under-20"), and an area's adjective before it ("Asian Under-20"). The
  // page's "Records" heading stays as it is.
  function setTitles() {
    const name = [AREAS[area], AGES[age]].filter(Boolean).join(" ");
    document.getElementById("records-chart-title").textContent =
      `Evolution of the ${name || "World"} Record`;
  }

  // nextAge, nextArea: the lists to show; end: the date the slider should show (ms), or null for today.
  async function load(nextAge, nextArea, end) {
    age = nextAge; area = nextArea;
    const key = `${age}|${area}`;
    setTitles();
    for (const item of ageMenu.items) item.setAttribute("aria-checked", String(item.dataset.age === age));
    for (const item of areaMenu.items) item.setAttribute("aria-checked", String(item.dataset.area === area));
    message.hidden = false; message.textContent = "Loading…";
    let list;
    try {
      list = await fetchList(key);
    } catch {
      if (`${age}|${area}` !== key) return;
      body.replaceChildren();
      message.textContent = "The records could not be loaded.";
      chart.say("The records could not be loaded.");
      return;
    }
    if (`${age}|${area}` !== key) return;   // another list was picked meanwhile
    all = list.map((r, i) => ({ ...r, i }));
    styles = holderStyles(all);
    if (!all.length) {
      body.replaceChildren();
      legend.replaceChildren();
      message.textContent = "No records.";
      count.textContent = "";
      chart.setData([]);
      slider.disabled = true;
      return;
    }
    first = parseIso(all[0].iso);
    const days = Math.max(0, Math.round((Math.max(today, parseIso(all[all.length - 1].iso)) - first) / DAY));
    slider.max = String(days);
    slider.value = String(end != null && Number.isFinite(end) ? Math.min(days, Math.max(0, Math.round((end - first) / DAY))) : days);
    slider.disabled = false;
    startLabel.textContent = usOf(first);
    update();
  }

  // ---- the Age Records and Area Records menus ---------------------------------------------------
  // A button that drops down its menu; pick(value) is called with the item's data-<key>.
  function dropdown(buttonId, menuId, key, pick) {
    const button = document.getElementById(buttonId);
    const menu = document.getElementById(menuId);
    const items = [...menu.querySelectorAll(`[data-${key}]`)];
    const open = (on) => {
      menu.hidden = !on;
      button.setAttribute("aria-expanded", String(on));
      if (on) (items.find((b) => b.getAttribute("aria-checked") === "true") ?? items[0]).focus();
    };
    button.addEventListener("click", () => {
      for (const other of menus) if (other.open !== open) other.open(false);   // one menu open at a time
      open(menu.hidden);
    });
    for (const item of items) {
      item.addEventListener("click", () => {
        open(false);
        button.focus();
        pick(item.dataset[key]);
      });
    }
    menu.addEventListener("keydown", (e) => {
      const at = items.indexOf(document.activeElement);
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        items[(at + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length].focus();
      } else if (e.key === "Escape" || e.key === "Tab") {
        if (e.key === "Escape") e.preventDefault();
        open(false);
        if (e.key === "Escape") button.focus();
      }
    });
    document.addEventListener("pointerdown", (e) => {
      if (!menu.hidden && !menu.contains(e.target) && !button.contains(e.target)) open(false);
    });
    return { items, open };
  }

  const ageMenu = dropdown("records-age-button", "records-age-menu", "age", (value) => {
    if (value !== age) load(value, area, endDate()).then(setParams);
  });
  const areaMenu = dropdown("records-area-button", "records-area-menu", "area", (value) => {
    if (value !== area) load(age, value, endDate()).then(setParams);
  });
  const menus = [ageMenu, areaMenu];

  const params = new URLSearchParams(location.search);
  const asked = parseIso(params.get("date"));
  load(params.get("age") in AGES ? params.get("age") : "senior",
       params.get("area") in AREAS ? params.get("area") : "world",
       Number.isFinite(asked) ? asked : null);
})();
