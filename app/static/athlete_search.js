// Home page: search for an athlete, then go to their page. The suggestions work as the
// Head-to-Head Network's search does (h2h_network.js), but show each athlete's country,
// flag and code, in place of their number of opponents.
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const stage = $("athlete-stage"), input = $("athlete-input"), list = $("athlete-suggestions"), note = $("athlete-note");
  const athleteUrl = (id) => stage.dataset.athleteUrl.replace(/0$/, String(id));
  const flagUrl = (code) => stage.dataset.flagUrl.replace("XXX", encodeURIComponent(code));

  // ---- formatting --------------------------------------------------------------
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  function markText(a) {
    if (a.pb != null) return `PB ${a.pb.toFixed(2)}${a.pb_year ? ` (${a.pb_year})` : ""}`;
    if (a.best != null) return `best ${a.best.toFixed(2)}w${a.best_year ? ` (${a.best_year})` : ""}`;
    return "no recorded time";
  }
  const years = (a) => (!a.first_year ? "" : a.first_year === a.last_year ? a.first_year : `${a.first_year}–${a.last_year}`);
  // A missing flag file just leaves the code.
  const country = (code) => `<span class="sg-country"><img class="flag" src="${esc(flagUrl(code))}" alt="" onerror="this.remove()">(${esc(code)})</span>`;
  const normalize = (s) => s.normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();

  function setNote(text) { note.textContent = text; }

  // ---- search and suggestions --------------------------------------------------
  let items = [];          // suggestions for itemsFor, in server order
  let itemsFor = "";
  let options = [];        // suggestions in display order (keyboard navigation)
  let active = -1;
  let request = null, debounce = 0;

  async function suggest(q) {
    if (request) request.abort();
    clearTimeout(debounce);
    if (!normalize(q)) {
      items = []; itemsFor = q; render(); setNote("");
      return;
    }
    const controller = request = new AbortController();
    try {
      const r = await fetch(`${stage.dataset.searchUrl}?q=${encodeURIComponent(q)}`, { signal: controller.signal });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
      items = await r.json();
    } catch (e) {
      if (e.name === "AbortError") return;
      items = [];
      setNote(`Search failed: ${e.message}`);
    }
    itemsFor = q;
    active = -1;
    render();
    if (items.length) setNote(items.every((a) => a.fuzzy) ? `No exact match for “${q}”.` : "");
    else setNote(`No athlete matches “${q}”.`);
  }

  // Athletes sharing a name are pulled together under a heading so the choice is explicit.
  function groups(list) {
    const byName = new Map();
    for (const a of list) {
      const key = normalize(a.name);
      if (!byName.has(key)) byName.set(key, []);
      byName.get(key).push(a);
    }
    return [...byName.values()];
  }

  function heading(text) {
    const li = document.createElement("li");
    li.className = "group-head";
    li.setAttribute("role", "presentation");
    li.textContent = text;
    list.append(li);
  }

  function render() {
    list.replaceChildren();
    options = [];
    let fuzzyHeading = false;
    for (const group of groups(items)) {
      if (group[0].fuzzy && !fuzzyHeading) {
        heading("Did you mean…");
        fuzzyHeading = true;
      }
      const shared = group[0].same_name > 1;
      if (shared) heading(`${group[0].same_name} athletes are named ${group[0].name}: tell them apart by personal best, years, country and peak rating`);
      for (const a of group) {
        const li = document.createElement("li");
        li.id = `athlete-opt-${options.length}`;
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", "false");
        li.dataset.index = options.length;
        if (shared) li.classList.add("shared");
        const bits = [`<b>${esc(markText(a))}</b>`];
        if (years(a)) bits.push(years(a));
        if (a.country) bits.push(country(a.country));
        if (a.peak != null) bits.push(`peak ${a.peak.toFixed(1)}`);
        li.innerHTML = `<span class="sg-name">${esc(a.name)}</span><span class="sg-meta">${bits.join(" · ")}</span>`;
        list.append(li);
        options.push(a);
      }
    }
    showList(options.length > 0 && document.activeElement === input);
  }

  function showList(show) {
    list.hidden = !show;
    input.setAttribute("aria-expanded", String(show));
    if (!show) input.removeAttribute("aria-activedescendant");
  }

  function highlight(i) {
    active = i;
    for (const li of list.querySelectorAll('[role="option"]')) {
      const on = Number(li.dataset.index) === i;
      li.setAttribute("aria-selected", String(on));
      if (on) {
        li.scrollIntoView({ block: "nearest" });
        input.setAttribute("aria-activedescendant", li.id);
      }
    }
  }

  async function submit() {
    if (active >= 0 && !list.hidden) return choose(options[active]);
    const q = input.value;
    if (!normalize(q)) return;
    if (itemsFor !== q) await suggest(q);
    const exact = items.filter((a) => a.exact);
    if (exact.length === 1) return choose(exact[0]);
    if (exact.length > 1) {
      // A shared name: never guess, show just those athletes.
      items = exact;
      render();
      showList(true);
      setNote(`${exact.length} athletes are named ${exact[0].name}. Choose one by personal best, years, country or peak rating.`);
      return;
    }
    if (items.length === 1) return choose(items[0]);
    if (items.length) {
      showList(true);
      highlight(0);
      setNote("Pick an athlete from the list.");
    }
  }

  function choose(a) {
    input.value = a.name;
    showList(false);
    setNote("");
    location.assign(athleteUrl(a.id));
  }

  input.addEventListener("input", () => {
    clearTimeout(debounce);
    const q = input.value;
    debounce = setTimeout(() => suggest(q), 140);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!options.length) return;
      e.preventDefault();
      showList(true);
      const step = e.key === "ArrowDown" ? 1 : -1;
      highlight(active < 0 ? (step > 0 ? 0 : options.length - 1) : (active + step + options.length) % options.length);
    } else if (e.key === "Enter") {
      e.preventDefault();
      submit();
    } else if (e.key === "Escape") {
      showList(false);
      active = -1;
    }
  });
  input.addEventListener("focus", () => showList(options.length > 0));
  input.addEventListener("blur", () => showList(false));
  // mousedown rather than click, so the input keeps focus and the list stays open until chosen.
  list.addEventListener("mousedown", (e) => {
    e.preventDefault();
    const li = e.target.closest('[role="option"]');
    if (li) choose(options[Number(li.dataset.index)]);
  });
  list.addEventListener("mousemove", (e) => {
    const li = e.target.closest('[role="option"]');
    if (li && Number(li.dataset.index) !== active) highlight(Number(li.dataset.index));
  });

  // Coming back to the page restores the typed name; offer its suggestions again.
  if (normalize(input.value)) suggest(input.value);
})();
