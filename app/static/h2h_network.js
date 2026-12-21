// Head-to-Head Network: search for a sprinter, then fly into their star. Every opponent is a star
// around it, joined by an arrow that points at whoever leads their head to head record.
// Clicking an opponent's star shows that arrow and the record, and offers to center the
// network on them or to show every race the two ran together in a table; otherwise the
// stars are not joined.
// The search floats over a field of stars (h2h_field.js) and the view flies through it to
// the athlete's own star.
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const stage = $("h2h-stage"), svg = $("h2h-svg"), world = $("h2h-world");
  const searchBox = $("h2h-search"), input = $("h2h-input"), list = $("h2h-suggestions"), note = $("h2h-note");
  const toolbar = $("h2h-toolbar"), popup = $("h2h-popup"), zoomControls = $("h2h-zoom");
  const SVG_NS = "http://www.w3.org/2000/svg";
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const pageUrl = stage.dataset.pageUrl;
  const networkUrl = (id) => stage.dataset.networkUrl.replace(/0$/, String(id));
  const racesUrl = (id, vs) => stage.dataset.racesUrl.replace(/1\/2$/, `${id}/${vs}`);
  const pageName = stage.dataset.pageName || "H2H Network";
  const titled = (text) => `${text ? `${text} · ` : ""}${pageName} · The 100m Compendium`;
  // The field of stars, Esc on the table and the arrow keys are on the Head-to-Head Network page only.
  const revamp = "fieldUrl" in stage.dataset;
  const field = window.H2HField && $("h2h-field")
    ? window.H2HField.create($("h2h-field"), { url: stage.dataset.fieldUrl, reduceMotion }) : null;

  // ---- geometry, in world units ------------------------------------------------
  const R_SMALL = 46, R_BIG = 62, BIG_PEAK = 2000;          // star radius by peak rating
  const INNER = 420;                                          // where the spiral of opponents starts
  const GAP = 200;                                            // least space between the outlines of two stars
  const CENTER_GAP = 260;                                     // and around the athlete's star, for the arrows' numbers
  const GOLDEN = Math.PI * (3 - Math.sqrt(5));
  // On screen the arrow's number grows with the zoom, but more gently than the stars, and stays
  // between these sizes so it is readable when zoomed far out and not huge when zoomed far in.
  const LABEL_PX = 18, LABEL_MIN_PX = 13, LABEL_MAX_PX = 30;
  const labelPx = (s) => Math.min(LABEL_MAX_PX, Math.max(LABEL_MIN_PX, LABEL_PX * Math.pow(s, 0.35)));
  const SLIDE_MS = 750;                  // the view sliding to fit an arrow and its record
  const FADE_IN_MS = 700;                // the network appearing round a star reached through the field
  // The shine on the athlete's star once the view arrives at it: this many frames at 60 a second
  // (twice as many on the Head-to-Head Network page, to make the star easier to pick out).
  const SHINE_FRAMES = revamp ? 20 : 10, SHINE_MS = (SHINE_FRAMES * 1000) / 60;
  const ZOOM_STEP = 1.5;
  const MIN_SCALE = 0.04, MAX_SCALE = 4;
  const starRadius = (peak) => (peak != null && peak >= BIG_PEAK ? R_BIG : R_SMALL);
  // Colour by peak rating: yellow from BIG_PEAK (the larger stars), blue from BLUE_PEAK, white below or unrated.
  const BLUE_PEAK = 1600;
  const tier = (peak) => (peak == null || peak < BLUE_PEAK ? "white" : peak < BIG_PEAK ? "blue" : "gold");
  // Thicker for a bigger difference either way; the square root keeps +40 from swamping +2.
  const linkWidth = (diff) => Math.min(20, 2 + 2.2 * Math.sqrt(Math.abs(diff)));
  const meetings = (o) => o.wins + o.losses + o.draws;
  const r1 = (v) => Math.round(v * 10) / 10;

  // ---- formatting --------------------------------------------------------------
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const signed = (d) => (d > 0 ? `+${d}` : d < 0 ? `−${-d}` : "0");
  const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? "" : "s"}`;
  function markText(a) {
    if (a.pb != null) return `PB ${a.pb.toFixed(2)}${a.pb_year ? ` (${a.pb_year})` : ""}`;
    if (a.best != null) return `best ${a.best.toFixed(2)}w${a.best_year ? ` (${a.best_year})` : ""}`;
    return "no recorded time";
  }
  const years = (a) => (!a.first_year ? "" : a.first_year === a.last_year ? a.first_year : `${a.first_year}–${a.last_year}`);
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
    else setNote(`No sprinter matches “${q}”.`);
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
      if (shared) heading(`${group[0].same_name} sprinters are named ${group[0].name}: tell them apart by personal best, years and peak rating`);
      for (const a of group) {
        const li = document.createElement("li");
        li.id = `h2h-opt-${options.length}`;
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", "false");
        li.dataset.index = options.length;
        if (shared) li.classList.add("shared");
        const bits = [`<b>${esc(markText(a))}</b>`];
        if (years(a)) bits.push(years(a));
        bits.push(plural(a.opponents, "opponent"));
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
      setNote(`${exact.length} sprinters are named ${exact[0].name}. Choose one by personal best, years or peak rating.`);
      return;
    }
    if (items.length === 1) return choose(items[0]);
    if (items.length) {
      showList(true);
      highlight(0);
      setNote("Pick a sprinter from the list.");
    }
  }

  function choose(a) {
    input.value = a.name;
    showList(false);
    setNote("");
    openNetwork(a.id);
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

  // ---- camera ----------------------------------------------------------------------
  let camera = { x: 0, y: 0, s: 1 };     // world point at the centre of the screen, and the zoom
  let frame = 0, finish = null;          // the running camera animation, and the resolve of its promise
  let zoomTarget = null;                 // where the + and − buttons are heading, so quick presses add up
  let generation = 0;                    // bumped whenever a new network or the search replaces the view

  const clampScale = (s) => Math.min(MAX_SCALE, Math.max(MIN_SCALE, s));
  function size() { return { w: svg.clientWidth, h: svg.clientHeight }; }

  function applyCamera() {
    const { w, h } = size();
    world.setAttribute("transform",
      `translate(${r1(w / 2 - camera.s * camera.x)} ${r1(h / 2 - camera.s * camera.y)}) scale(${camera.s.toFixed(4)})`);
    sizeLabel();
    placePopup();
    if (field) field.follow(camera);
  }
  const topbarHeight = () => document.querySelector(".topbar").offsetHeight;

  // Frame the athlete and their nearest opponents in the space below the top bar. The
  // constellation is lopsided, so the athlete usually sits off the middle of the screen.
  function homeCamera(center = centerNode, around = nodes) {
    const { w, h } = size();
    const top = topbarHeight();
    const near = [{ x: 0, y: 0, r: center.r },
      ...[...around].sort((a, b) => Math.hypot(a.x, a.y) - Math.hypot(b.x, b.y)).slice(0, 12)];
    const pad = 40;
    const x0 = Math.min(...near.map((n) => n.x - n.r - pad)), x1 = Math.max(...near.map((n) => n.x + n.r + pad));
    const y0 = Math.min(...near.map((n) => n.y - n.r - pad)), y1 = Math.max(...near.map((n) => n.y + n.r + pad));
    const s = clampScale(Math.min(1.3, (w - 32) / (x1 - x0), (h - top - 32) / (y1 - y0)));
    return { x: (x0 + x1) / 2, y: (y0 + y1) / 2 - top / 2 / s, s };
  }

  // Resolves true when the camera arrives, false when something else takes over first.
  // `reframe` re-checks an open record's arrow on arrival: a record opened during the fly-in
  // was placed while the view was still zoomed out.
  function animateCamera(to, ms, { fade = null, reframe = false } = {}) {
    stopAnimation(!fade);      // a move that interrupts a fade-in shows the network fully
    const from = { ...camera };
    const start = performance.now(), gen = generation;
    const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
    return new Promise((resolve) => {
      finish = resolve;
      const step = (now) => {
        if (gen !== generation) return stopAnimation(false);
        const t = ms > 0 ? Math.min(1, (now - start) / ms) : 1;
        const k = ease(t);
        camera = { x: from.x + (to.x - from.x) * k, y: from.y + (to.y - from.y) * k, s: from.s * Math.pow(to.s / from.s, k) };
        if (fade === "in") world.style.opacity = String(Math.min(1, t * 2.5));
        if (fade === "out") world.style.opacity = String(Math.max(0, 1 - Math.max(0, t - 0.4) / 0.6));
        applyCamera();
        if (t < 1) frame = requestAnimationFrame(step);
        else {
          finish = null;
          resolve(true);
          if (reframe && !popup.hidden && arrow && (!placePopup() || !arrowInView())) frameArrow();
        }
      };
      frame = requestAnimationFrame(step);
    });
  }

  function stopAnimation(show = true) {
    cancelAnimationFrame(frame);
    if (finish) { finish(false); finish = null; }
    if (show) world.style.opacity = "1";
  }

  // The + and − buttons zoom about the middle of the screen.
  function zoomBy(factor) {
    if (!data) return;
    zoomTarget = clampScale((finish && zoomTarget ? zoomTarget : camera.s) * factor);
    animateCamera({ ...camera, s: zoomTarget }, reduceMotion ? 0 : 220);
  }

  function zoomAt(px, py, factor) {
    const { w, h } = size();
    const s = clampScale(camera.s * factor);
    const wx = camera.x + (px - w / 2) / camera.s, wy = camera.y + (py - h / 2) / camera.s;
    camera = { x: wx - (px - w / 2) / s, y: wy - (py - h / 2) / s, s };
    applyCamera();
  }

  // ---- drawing -------------------------------------------------------------------------
  let data = null;         // { athlete, opponents } being shown
  let nodes = [];          // opponents with their place in the sky: { ...opponent, x, y, r }
  let centerNode = null;   // the athlete's own star
  let centerEl = null;     // and its <g>
  let linkLayer = null, labelLayer = null;   // hold the selected opponent's arrow and its number
  let starEls = [];        // per node: the star's <g>
  let selected = -1;       // node whose record is open
  let arrow = null;        // the selected arrow's width and where its number sits, for placing the record
  let popupSide = -1;      // which of SIDES the record sits on, kept while it stays clear

  function el(tag, attrs = {}) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  }

  // A small seeded generator, so an athlete's sky looks the same on every visit.
  function random(seed) {
    let t = seed >>> 0;
    return () => {
      t = (t + 0x6d2b79f5) >>> 0;
      let r = Math.imul(t ^ (t >>> 15), 1 | t);
      r ^= r + Math.imul(r ^ (r >>> 7), 61 | r);
      return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
    };
  }

  // Star outlines: 4 to 11 points, with the notches between them
  // at three depths (the template's spikiest rows leave too little room for a name). An athlete
  // always gets the same shape, picked from their athleteId.
  const NAME_FIT = 0.86;                 // the name fits a circle of this many radii; the outline is built around it
  const DEPTHS = [0.68, 0.78, 0.9];      // inner points at this fraction of a plain polygon's corners

  function shapeFor(id) {
    const rand = random(Math.imul(id, 0x9e3779b1));
    const points = 4 + Math.floor(rand() * 8), depth = DEPTHS[Math.floor(rand() * DEPTHS.length)];
    const a = Math.PI / points, q = depth * Math.cos(a);           // inner radius, for an outer radius of 1
    // The largest circle inside the outline: the inner points, or the edges between points.
    const inscribed = Math.min(q, (q * Math.sin(a)) / Math.sqrt(1 + q * q - 2 * q * Math.cos(a)));
    return { points, q, outer: 1 / inscribed };                     // outer radius per unit of that circle
  }

  function starPoints(shape, inner, scale = 1) {
    const R = inner * shape.outer * scale, out = [];
    for (let k = 0; k < 2 * shape.points; k++) {
      const angle = -Math.PI / 2 + (k * Math.PI) / shape.points, rad = k % 2 ? R * shape.q : R;
      out.push(`${r1(rad * Math.cos(angle))},${r1(rad * Math.sin(angle))}`);
    }
    return out.join(" ");
  }

  // Shape, name circle (inner), where arrows stop (edge, between the notches and the tips) and
  // the radius of the tips, which spacing is measured from.
  function dress(n) {
    const shape = shapeFor(n.id), inner = n.r * NAME_FIT;
    return { ...n, shape, inner, edge: (inner * (1 + shape.outer)) / 2, tip: inner * shape.outer };
  }

  // Opponents spiral outward in order of how often they met the athlete, so the most met are
  // roughly closest. Each star is nudged off the spiral and the whole constellation bulges
  // toward one side, so the athlete is not in the middle of it. Overlaps are then pushed apart.
  function layout(opponents, centerTip, seed) {
    const rand = random(seed);
    const sorted = [...opponents].sort((a, b) =>
      meetings(b) - meetings(a) || Math.abs(b.diff) - Math.abs(a.diff) || a.name.localeCompare(b.name));
    const turn = rand() * 2 * Math.PI, lean = rand() * 2 * Math.PI;
    const placed = sorted.map((o) => dress({ ...o, r: starRadius(o.peak) }));
    // Each opponent gets about this much sky, from the average star's size and the gap.
    const tip = placed.reduce((sum, n) => sum + n.tip, 0) / (placed.length || 1);
    const cell = 0.9 * (2 * tip + GAP) ** 2;
    placed.forEach((n, k) => {
      const angle = turn + k * GOLDEN + (rand() - 0.5) * 0.6;
      const radius = Math.sqrt(INNER ** 2 + ((k + 0.5) * cell) / Math.PI)
        * (0.86 + rand() * 0.28) * (1 + 0.34 * Math.cos(angle - lean));
      n.x = radius * Math.cos(angle);
      n.y = radius * Math.sin(angle);
    });
    separate(placed, centerTip);
    return placed;
  }

  // Pushes stars apart until their tips are at least GAP apart (CENTER_GAP from the athlete's).
  // Each pass files the stars into a grid of squares as wide as the farthest two stars can
  // need to be apart, so a star is only checked against those in the squares around its own.
  // Pushes go this much past the minimum, so that the knock-on nudges from other pushes do not
  // set a pair off again and the passes come to rest.
  const SETTLE = 1;
  function separate(stars, centerTip) {
    const size = 2 * Math.max(0, ...stars.map((n) => n.tip)) + GAP;
    for (let pass = 0; pass < 500; pass++) {
      let moved = false;
      const grid = new Map();
      const square = (x, y) => (Math.floor(x / size) + 4096) * 8192 + Math.floor(y / size) + 4096;
      stars.forEach((n, i) => {
        const key = square(n.x, n.y);
        if (grid.has(key)) grid.get(key).push(i); else grid.set(key, [i]);
      });
      for (let i = 0; i < stars.length; i++) {
        const a = stars[i];
        // The athlete's star stays put, with extra room around it for the arrows' numbers.
        let dx = a.x, dy = a.y, d = Math.hypot(dx, dy) || 1, need = a.tip + centerTip + CENTER_GAP;
        if (d < need) { a.x += (dx / d) * (need + SETTLE - d); a.y += (dy / d) * (need + SETTLE - d); moved = true; }
        const home = square(a.x, a.y);
        for (let k = 0; k < 9; k++) {
          const list = grid.get(home + (Math.floor(k / 3) - 1) * 8192 + (k % 3) - 1);
          if (list) for (const j of list) {
            if (j <= i) continue;
            const b = stars[j];
            dx = b.x - a.x; dy = b.y - a.y;
            need = a.tip + b.tip + GAP;
            if (Math.abs(dx) >= need || Math.abs(dy) >= need) continue;
            d = Math.hypot(dx, dy);
            if (d >= need) continue;
            if (d < 0.01) { dx = 1; dy = 0; d = 1; }
            const push = (need + SETTLE - d) / 2;
            a.x -= (dx / d) * push; a.y -= (dy / d) * push;
            b.x += (dx / d) * push; b.y += (dy / d) * push;
            moved = true;
          }
        }
      }
      if (!moved) break;
    }
  }

  // Names are wrapped onto one to three lines, whichever gives the largest text inside the star.
  const measure = document.createElement("canvas").getContext("2d");
  measure.font = '650 100px system-ui, -apple-system, "Segoe UI", sans-serif';
  const em = (s) => measure.measureText(s).width / 100;
  const BOX = [[1.72, 0.95], [1.56, 1.3], [1.36, 1.55]];   // usable width and height, in radii, for 1-3 lines
  const LINE = 1.08;

  function splits(words, n) {
    if (n === 1) return [[words.join(" ")]];
    const out = [];
    for (let i = 1; i <= words.length - n + 1; i++) {
      for (const rest of splits(words.slice(i), n - 1)) out.push([words.slice(0, i).join(" "), ...rest]);
    }
    return out;
  }

  function nameText(name, r) {
    const words = name.split(/\s+/).filter(Boolean).slice(0, 8);
    let best = { lines: [name], size: 0 };
    for (let n = 1; n <= Math.min(3, words.length); n++) {
      for (const lines of splits(words, n)) {
        const widest = Math.max(...lines.map(em));
        const size = Math.min((r * BOX[n - 1][0]) / widest, (r * BOX[n - 1][1]) / (n * LINE), r * 0.5);
        if (size > best.size) best = { lines, size };
      }
    }
    const text = el("text", { "font-size": best.size.toFixed(2) });
    best.lines.forEach((line, i) => {
      const span = el("tspan", { x: 0, y: ((i - (best.lines.length - 1) / 2) * LINE * best.size).toFixed(2) });
      span.textContent = line;
      text.append(span);
    });
    return text;
  }

  function star(n, { center = null, i = -1 } = {}) {
    const t = tier(n.peak);
    const g = el("g", { class: `star ${t}${n.r === R_BIG ? " big" : ""}${center ? " opponent" : " center"}`, transform: `translate(${r1(n.x)} ${r1(n.y)})` });
    const title = el("title");
    title.textContent = `${n.name}\npeak rating ${n.peak != null ? n.peak.toFixed(1) : "none"}${center ? "\nclick for the head to head record" : ""}`;
    g.append(title);
    if (center) {
      g.dataset.i = i;
      g.setAttribute("tabindex", "0");
      g.setAttribute("role", "button");
      g.setAttribute("aria-label", `${n.name}: ${center.name} ${signed(n.diff)} in the head to head. Show record`);
    }
    // The halo follows the outline: two larger copies of it that fade out toward their tips.
    g.append(el("polygon", { class: "glow", points: starPoints(n.shape, n.inner, 1.4), fill: `url(#h2h-halo-${t})`, opacity: 0.4 }));
    g.append(el("polygon", { class: "glow", points: starPoints(n.shape, n.inner, 1.12), fill: `url(#h2h-halo-${t})`, opacity: 0.85 }));
    g.append(el("polygon", { class: "core", points: starPoints(n.shape, n.inner), fill: `url(#h2h-core-${t})` }));
    g.append(nameText(n.name, n.inner));
    return g;
  }

  // The arrow points at whoever leads: from the opponent to the athlete for a positive
  // difference, from the athlete to the opponent for a negative one. Level records get a plain line.
  function link(c, o) {
    const cls = o.diff > 0 ? "pos" : o.diff < 0 ? "neg" : "even";
    const dx = o.x - c.x, dy = o.y - c.y, len = Math.hypot(dx, dy);
    const ux = dx / len, uy = dy / len, nx = -uy, ny = ux;
    const w = linkWidth(o.diff);
    const [from, to, dir] = o.diff > 0 ? [o, c, -1] : [c, o, 1];
    const gap = 7;
    const sx = from.x + dir * ux * (from.edge + gap), sy = from.y + dir * uy * (from.edge + gap);
    const tx = to.x - dir * ux * (to.edge + gap), ty = to.y - dir * uy * (to.edge + gap);
    const headLength = 10 + w * 1.7, headHalf = 5 + w * 1.2;

    const g = el("g", { class: `link ${cls}` });
    if (o.diff === 0) {
      g.append(el("line", { class: "vis", x1: r1(sx), y1: r1(sy), x2: r1(tx), y2: r1(ty), "stroke-width": r1(w) }));
    } else {
      const bx = tx - dir * ux * headLength, by = ty - dir * uy * headLength;
      // The shaft runs 1 unit into the head so no seam shows between them.
      g.append(el("line", { class: "vis", x1: r1(sx), y1: r1(sy), x2: r1(bx + dir * ux), y2: r1(by + dir * uy), "stroke-width": r1(w) }));
      g.append(el("polygon", { class: "vis head",
        points: [[tx, ty], [bx + nx * headHalf, by + ny * headHalf], [bx - nx * headHalf, by - ny * headHalf]]
          .map(([x, y]) => `${r1(x)},${r1(y)}`).join(" ") }));
    }

    // The number floats just above the arrow, near the opponent's end, where arrows are far apart.
    // Its size and place follow the zoom (sizeLabel).
    const label = el("text", { class: `diff-label ${cls}` });
    label.textContent = signed(o.diff);
    return { group: g, label, width: w, geometry: { o, ux, uy, nx, ny, up: ny > 0 ? -1 : 1, headLength } };
  }

  // Where every star of a network goes, worked out without touching the page.
  function arrange(payload) {
    const athlete = payload.athlete, center = dress({ ...athlete, x: 0, y: 0, r: starRadius(athlete.peak) });
    return { center, nodes: layout(payload.opponents, center.tip, athlete.id) };
  }

  function draw(payload, laid = arrange(payload)) {
    data = payload;
    selected = -1;
    const athlete = payload.athlete;
    centerNode = laid.center;
    nodes = laid.nodes;
    starEls = nodes.map((n, i) => star(n, { center: centerNode, i }));

    // Arrows go under the stars and their numbers over them; both stay empty until a star is picked.
    linkLayer = el("g");
    labelLayer = el("g");
    const starLayer = el("g");
    starEls.forEach((g) => starLayer.append(g));
    centerEl = star(centerNode);
    starLayer.append(centerEl);
    world.replaceChildren(linkLayer, starLayer, labelLayer);
    if (field) field.hide(athlete.id);         // this network draws the athlete's star

    const ahead = payload.opponents.filter((o) => o.diff > 0).length;
    const behind = payload.opponents.filter((o) => o.diff < 0).length;
    const level = payload.opponents.length - ahead - behind;
    // The name, a link to the athlete's page, then the country of their most recent race as on the
    // athlete's page: its flag and name in brackets (left out when unknown).
    const profileUrl = stage.dataset.athleteUrl.replace(/0$/, String(athlete.id));
    $("h2h-title").innerHTML = `<a class="h2h-profile-link" href="${esc(profileUrl)}" title="Go to ${esc(athlete.name)}'s profile">${esc(athlete.name)}</a>`
      + (athlete.country
      ? ` <span class="h2h-country">${athlete.flag ? `<img class="flag" src="${esc(stage.dataset.flagsUrl + athlete.country)}.svg" alt="">` : ""}`
        + `(${esc(athlete.country_name || athlete.country)})</span>` : "");
    // The Head-to-Head Network page leaves out the athleteId.
    const facts = [...(revamp ? [] : [`athleteId ${athlete.id}`]), markText(athlete)];
    if (years(athlete)) facts.push(years(athlete));
    facts.push(athlete.peak != null ? `peak rating ${athlete.peak.toFixed(1)}` : "no Glicko rating");
    $("h2h-subtitle").innerHTML = `${esc(facts.join(" · "))}<br>${esc(plural(payload.opponents.length, "opponent"))}: `
      + `<span class="pos-text">${ahead} ahead</span>, <span class="neg-text">${behind} behind</span>, ${level} level`;
    resetOpponentSearch();
    toolbar.hidden = false;
    zoomControls.hidden = false;
    if (racesView.hidden) document.title = titled(athlete.name);   // else the table names the page
  }

  // ---- the shine on the athlete's star -------------------------------------------------
  // A flash over the star, a ring leaving its tips and a four-pointed glint at its upper right,
  // so it is clear which star is the athlete's. With reduced motion, only the flash.
  const GLINT = { points: 4, q: 0.16, outer: 1 };
  let shineFrame = 0;

  function shine() {
    if (!centerEl || !centerNode) return;
    cancelAnimationFrame(shineFrame);
    for (const old of centerEl.querySelectorAll(".shine")) old.remove();
    const n = centerNode, tip = n.tip;
    const g = el("g", { class: "shine" });
    const flash = el("polygon", { points: starPoints(n.shape, n.inner), fill: "#ffffff", opacity: 0 });
    const ring = el("circle", { r: r1(tip), fill: "none", stroke: "#ffffff", opacity: 0 });
    const glint = el("g", { opacity: 0 });
    glint.append(el("circle", { r: 1, fill: "url(#h2h-halo-white)" }),
      el("polygon", { points: starPoints(GLINT, 1), fill: "#ffffff" }));
    g.append(flash);
    if (!reduceMotion) g.append(ring, glint);
    centerEl.insertBefore(g, centerEl.querySelector("text"));      // the name stays on top
    const at = { x: r1(tip * 0.42), y: r1(-tip * 0.42) };
    const start = performance.now();
    const step = (now) => {
      if (!g.isConnected) return;
      const t = Math.min(1, (now - start) / SHINE_MS), up = Math.sin(Math.PI * t);
      flash.setAttribute("opacity", (0.6 * up).toFixed(3));
      ring.setAttribute("r", r1(tip * (1 + 0.35 * t)));
      ring.setAttribute("stroke-width", r1(tip * 0.06 * (1 - t) + 0.5));
      ring.setAttribute("opacity", (0.8 * (1 - t) * Math.min(1, t * 4)).toFixed(3));
      glint.setAttribute("opacity", up.toFixed(3));
      glint.setAttribute("transform", `translate(${at.x} ${at.y}) rotate(${(45 * t).toFixed(1)}) scale(${r1(tip * 0.6 * (0.3 + 0.7 * up))})`);
      if (t < 1) shineFrame = requestAnimationFrame(step);
      else g.remove();
    };
    shineFrame = requestAnimationFrame(step);
  }

  // ---- record popup ------------------------------------------------------------------
  // Only the picked opponent is joined to the athlete; the rest of the sky has no arrows.
  function select(i) {
    if (selected >= 0 && starEls[selected]) starEls[selected].classList.remove("selected", "pos", "neg", "even");
    if (linkLayer) { linkLayer.replaceChildren(); labelLayer.replaceChildren(); }
    selected = i;
    arrow = null;
    if (i >= 0) {
      const o = nodes[i];
      starEls[i].classList.add("selected", o.diff > 0 ? "pos" : o.diff < 0 ? "neg" : "even");
      const l = link(centerNode, o);
      linkLayer.append(l.group);
      labelLayer.append(l.label);
      arrow = { width: l.width, label: l.label, chars: l.label.textContent.length, ...l.geometry };
      sizeLabel();
    }
  }

  // Sets the number's size for the current zoom (in world units, so it stays that size on screen)
  // and moves it to match: above the arrow, a little way back from the opponent's star.
  function sizeLabel() {
    if (!arrow) return;
    const { o, ux, uy, nx, ny, up, headLength } = arrow, size = labelPx(camera.s) / camera.s;
    const along = o.edge + size + headLength, lift = arrow.width / 2 + size * 0.62;
    arrow.size = size;
    arrow.at = { x: o.x - ux * along + up * nx * lift, y: o.y - uy * along + up * ny * lift };
    for (const [k, v] of [["font-size", r1(size)], ["stroke-width", r1(size / 4)], ["x", r1(arrow.at.x)], ["y", r1(arrow.at.y)]]) {
      arrow.label.setAttribute(k, v);
    }
  }

  function openPopup(i, { focus = false } = {}) {
    const o = nodes[i], a = data.athlete;
    select(i);
    const cls = o.diff > 0 ? "pos" : o.diff < 0 ? "neg" : "";
    popup.innerHTML = `<button type="button" class="close" aria-label="Close">×</button>
      <h2>${esc(a.name)} <span>vs</span> ${esc(o.name)}</h2>
      <dl>
        <div><dt>Wins</dt><dd>${o.wins}</dd></div>
        <div><dt>Losses</dt><dd>${o.losses}</dd></div>
        <div><dt>Draws</dt><dd>${o.draws}</dd></div>
        <div><dt>Win rate</dt><dd class="${cls}">${(o.rate * 100).toFixed(1)}%</dd></div>
      </dl>
      <button type="button" class="more">Show more</button>
      <button type="button" class="switch">Center on ${esc(o.name)} →</button>`;
    popup.hidden = false;
    popup.classList.remove("moving");
    framing++;
    popupSide = -1;
    metrics = null;
    const fits = placePopup();
    if (!fits || !arrowInView()) frameArrow();
    if (focus) popup.querySelector(".switch").focus();
  }

  // The record goes beside the selected star, on one of these sides (angles from the star),
  // trying first those facing away from the athlete, out past the end of the arrow. When the
  // star is small on screen its number can stick out further than it does, so the record can
  // also stand off by one or two of the number's heights, though it is kept close if it can be.
  const SIDES = [0, 1, 2].flatMap((step) => Array.from({ length: 16 }, (_, k) => ({ angle: (k * Math.PI) / 8, step })));
  const EDGE = 8, POPUP_GAP = 12;
  let metrics = null;      // sizes of the record and the page furniture, measured once per record and resize
  let framing = 0;         // bumped by each camera move that makes room for a record

  function roomFor() {
    if (metrics) return metrics;
    const { w, h } = size(), top = topbarHeight();
    // The toolbar is a strip across a phone screen; on a wide one it is a box in the corner.
    const bar = toolbar.hidden ? null : { x0: toolbar.offsetLeft, y0: toolbar.offsetTop,
      x1: toolbar.offsetLeft + toolbar.offsetWidth, y1: toolbar.offsetTop + toolbar.offsetHeight };
    const ceiling = bar && bar.x1 - bar.x0 > w / 2 ? bar.y1 : top;
    metrics = { w, h, top: ceiling, bar, pw: popup.offsetWidth, ph: popup.offsetHeight };
    return metrics;
  }

  // In screen pixels: the two stars (to their tips), the arrow between them and its number.
  function arrowParts() {
    const { w, h } = size(), s = camera.s;
    const at = (p) => ({ x: w / 2 + (p.x - camera.x) * s, y: h / 2 + (p.y - camera.y) * s });
    const tip = (n) => ({ ...at(n), r: n.inner * n.shape.outer * s });
    const o = nodes[selected], l = at(arrow.at);
    const lw = (arrow.chars * 0.62 * arrow.size + 6) * s / 2, lh = (arrow.size + 6) * s / 2;
    return { star: tip(o), home: tip(centerNode), half: (arrow.width * s) / 2,
      label: { x0: l.x - lw, y0: l.y - lh, x1: l.x + lw, y1: l.y + lh } };
  }

  const grow = (b, d) => ({ x0: b.x0 - d, y0: b.y0 - d, x1: b.x1 + d, y1: b.y1 + d });
  const boxesMeet = (a, b) => a.x0 < b.x1 && b.x0 < a.x1 && a.y0 < b.y1 && b.y0 < a.y1;
  function circleMeetsBox(c, b) {
    const dx = Math.max(b.x0 - c.x, 0, c.x - b.x1), dy = Math.max(b.y0 - c.y, 0, c.y - b.y1);
    return dx * dx + dy * dy < c.r * c.r;
  }
  function segmentMeetsBox(a, z, b) {
    const dx = z.x - a.x, dy = z.y - a.y;
    let t0 = 0, t1 = 1;
    for (const [p, q] of [[-dx, a.x - b.x0], [dx, b.x1 - a.x], [-dy, a.y - b.y0], [dy, b.y1 - a.y]]) {
      if (p === 0) { if (q < 0) return false; continue; }
      const t = q / p;
      if (p < 0) t0 = Math.max(t0, t); else t1 = Math.min(t1, t);
      if (t0 > t1) return false;
    }
    return true;
  }

  // Both stars, the arrow and its number are on screen and clear of the toolbar.
  function arrowInView() {
    const { w, h, top, bar } = roomFor(), p = arrowParts();
    const view = { x0: EDGE, y0: top + EDGE, x1: w - EDGE, y1: h - EDGE };
    const inside = (b) => b.x0 >= view.x0 && b.x1 <= view.x1 && b.y0 >= view.y0 && b.y1 <= view.y1;
    const ring = (c) => ({ x0: c.x - c.r, y0: c.y - c.r, x1: c.x + c.r, y1: c.y + c.r });
    if (!inside(ring(p.star)) || !inside(ring(p.home)) || !inside(p.label)) return false;
    return !bar || (!segmentMeetsBox(p.home, p.star, grow(bar, p.half)) && !boxesMeet(bar, p.label)
      && !circleMeetsBox(p.star, bar) && !circleMeetsBox(p.home, bar));
  }

  // Beside the selected star, clear of both stars, the arrow, its number and the toolbar; it
  // follows the star as the view moves. Returns false when no side is clear, in which case it
  // sits on the side facing away from the athlete.
  function placePopup() {
    if (popup.hidden || selected < 0 || !nodes[selected] || !arrow) return true;
    const { side, box } = findSide(popupSide);
    if (side >= 0) popupSide = side;
    popup.style.left = `${r1(box.x0)}px`;
    popup.style.top = `${r1(box.y0)}px`;
    return side >= 0;
  }

  // The side the record should take for the current view (-1 when none is clear) and its box.
  // `keep` is the side it is on now, kept while it stays clear.
  function findSide(keep) {
    const { w, h, top, bar, pw, ph } = roomFor(), p = arrowParts();
    const away = Math.atan2(p.star.y - p.home.y, p.star.x - p.home.x), stand = p.label.y1 - p.label.y0 + 6;
    const boxAt = ({ angle, step }) => {
      const reach = p.star.r + POPUP_GAP + step * stand;
      const ux = Math.cos(angle), uy = Math.sin(angle), k = Math.SQRT2;
      // Slide the box round the star so its nearest corner or edge stays `reach` from the centre.
      const cx = p.star.x + ux * reach + (Math.max(-1, Math.min(1, ux * k)) * pw) / 2;
      const cy = p.star.y + uy * reach + (Math.max(-1, Math.min(1, uy * k)) * ph) / 2;
      const x0 = Math.max(EDGE, Math.min(w - pw - EDGE, cx - pw / 2));
      const y0 = Math.max(top + EDGE, Math.min(h - ph - EDGE, cy - ph / 2));
      return { x0, y0, x1: x0 + pw, y1: y0 + ph };
    };
    const clear = (b) => {
      const room = grow(b, 6);
      return !circleMeetsBox(p.star, room) && !circleMeetsBox(p.home, room) && !boxesMeet(room, p.label)
        && !segmentMeetsBox(p.home, p.star, grow(room, p.half)) && !(bar && boxesMeet(room, bar));
    };
    // Keep the side it is on while that stays clear, so it does not hop about during a drag.
    let side = keep >= 0 && clear(boxAt(SIDES[keep])) ? keep : -1;
    if (side < 0) {
      let best = Infinity;
      SIDES.forEach((choice, k) => {
        const turn = Math.abs(Math.atan2(Math.sin(choice.angle - away), Math.cos(choice.angle - away)));
        const cost = choice.step * 10 + turn;       // standing off counts for more than any turn
        if (cost < best && clear(boxAt(choice))) { best = cost; side = k; }
      });
    }
    return { side, box: boxAt(side >= 0 ? SIDES[side] : { angle: away, step: 0 }) };
  }

  // When part of the arrow is off screen, or the record has nowhere clear to go, the view pulls
  // back (never in) and slides so both stars and the arrow fit clear of the toolbar, with a strip
  // left free for the record on the opponent's side. Of the arrangements where the record then
  // has a clear spot, it takes the one that needs least pulling back.
  async function frameArrow() {
    const { w, h, top, bar, pw, ph } = roomFor();
    // The number keeps a screen size of its own, so it is allowed for in the margin: it sits
    // beside the arrow, at most about this far out (the view never zooms in, so it never grows).
    const o = nodes[selected], c = centerNode, pad = 24 + 1.2 * labelPx(camera.s);
    const parts = [o, c].map((n) => ({ x: n.x, y: n.y, r: n.inner * n.shape.outer }));
    const x0 = Math.min(...parts.map((q) => q.x - q.r)), x1 = Math.max(...parts.map((q) => q.x + q.r));
    const y0 = Math.min(...parts.map((q) => q.y - q.r)), y1 = Math.max(...parts.map((q) => q.y + q.r));
    // The screen below the top bar, or beside or below a toolbar in the corner.
    const areas = !bar || bar.y1 <= top ? [{ x0: EDGE, y0: top + EDGE, x1: w - EDGE, y1: h - EDGE }]
      : [{ x0: bar.x1 + EDGE, y0: top + EDGE, x1: w - EDGE, y1: h - EDGE }, { x0: EDGE, y0: bar.y1 + EDGE, x1: w - EDGE, y1: h - EDGE }];
    // The number can sit on the record's side of the arrow, so wider strips are tried too.
    const strips = areas.flatMap((a) => [0, 1.5, 3].flatMap((k) => {
      const across = pw + 2 * POPUP_GAP + k * labelPx(camera.s), along = ph + 2 * POPUP_GAP + k * labelPx(camera.s);
      return [
        { x0: o.x >= c.x ? a.x0 : a.x0 + across, x1: o.x >= c.x ? a.x1 - across : a.x1, y0: a.y0, y1: a.y1 },
        { x0: a.x0, x1: a.x1, y0: o.y >= c.y ? a.y0 : a.y0 + along, y1: o.y >= c.y ? a.y1 - along : a.y1 },
      ];
    })).map((r) => ({ x: r.x0, y: r.y0, w: r.x1 - r.x0, h: r.y1 - r.y0 }))
      .filter((r) => r.w > 2 * pad && r.h > 2 * pad)
      .map((r) => ({ ...r, s: Math.min((r.w - 2 * pad) / (x1 - x0), (r.h - 2 * pad) / (y1 - y0)) }));
    if (!strips.length) return;
    const views = strips.sort((a, b) => b.s - a.s).map((r) => {
      const s = clampScale(Math.min(camera.s, r.s));
      return { s, x: (x0 + x1) / 2 - (r.x + r.w / 2 - w / 2) / s, y: (y0 + y1) / 2 - (r.y + r.h / 2 - h / 2) / s };
    });
    // Try each view without drawing it: the number's size and place follow the zoom.
    const now = camera;
    const target = views.find((v) => {
      camera = v;
      sizeLabel();
      return findSide(-1).side >= 0 && arrowInView();
    }) || views[0];
    camera = now;
    sizeLabel();
    const token = ++framing;
    popup.classList.add("moving");
    await animateCamera(target, reduceMotion ? 0 : SLIDE_MS);
    if (token !== framing) return;
    popupSide = -1;
    placePopup();
    popup.classList.remove("moving");
  }

  function closePopup({ refocus = false } = {}) {
    const was = selected;
    framing++;
    popup.hidden = true;
    popup.classList.remove("moving");
    select(-1);
    if (refocus && was >= 0 && starEls[was]) starEls[was].focus();
  }

  popup.addEventListener("click", (e) => {
    if (e.target.closest(".close")) closePopup({ refocus: true });
    else if (e.target.closest(".more") && selected >= 0) showRaces(data.athlete.id, nodes[selected].id);
    else if (e.target.closest(".switch") && selected >= 0) {
      const o = nodes[selected];
      openNetwork(o.id, { via: o });
    }
  });

  // ---- opponent search (Head-to-Head Network) ----------------------------------------------
  // Under the athlete's details: find one of their opponents by name, and open that opponent's
  // arrow and record just as clicking their star does.
  const oppForm = $("h2h-opp-search"), oppInput = $("h2h-opp-input"), oppList = $("h2h-opp-suggestions");
  const OPP_LIMIT = 12;
  let oppHits = [];        // { i (index into nodes), rank } in display order
  let oppActive = -1;

  // The whole name, then names starting with the search, then names with a word starting with
  // each word searched for, then names containing it. Ties keep the order of nodes: most met first.
  function opponentHits(q) {
    const query = normalize(q), words = query.split(" ").filter(Boolean);
    if (!words.length) return [];
    const hits = [];
    nodes.forEach((n, i) => {
      const name = normalize(n.name), parts = name.split(" ");
      const rank = name === query ? 0 : name.startsWith(query) ? 1
        : words.every((w) => parts.some((p) => p.startsWith(w))) ? 2 : name.includes(query) ? 3 : -1;
      if (rank >= 0) hits.push({ i, rank });
    });
    return hits.sort((a, b) => a.rank - b.rank).slice(0, OPP_LIMIT);
  }

  function renderOpponents() {
    const q = oppInput.value;
    oppHits = data ? opponentHits(q) : [];
    oppActive = -1;
    oppList.replaceChildren();
    if (normalize(q) && !oppHits.length) {
      const li = document.createElement("li");
      li.className = "group-head";
      li.setAttribute("role", "presentation");
      li.textContent = `${data ? data.athlete.name : "This athlete"} never raced anyone matching “${q}”.`;
      oppList.append(li);
    }
    oppHits.forEach(({ i }, k) => {
      const o = nodes[i], cls = o.diff > 0 ? "pos-text" : o.diff < 0 ? "neg-text" : "";
      const li = document.createElement("li");
      li.id = `h2h-opp-${k}`;
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", "false");
      li.dataset.index = k;
      const bits = [plural(meetings(o), "race"), `<b>${o.wins}–${o.losses}–${o.draws}</b>`, `net <span class="${cls}">${signed(o.diff)}</span>`];
      if (o.peak != null) bits.push(`peak ${o.peak.toFixed(1)}`);
      li.innerHTML = `<span class="sg-name">${esc(o.name)}</span><span class="sg-meta">${bits.join(" · ")}</span>`;
      oppList.append(li);
    });
    showOpponents(oppList.children.length > 0 && document.activeElement === oppInput);
  }

  function showOpponents(show) {
    oppList.hidden = !show;
    oppInput.setAttribute("aria-expanded", String(show));
    if (!show) oppInput.removeAttribute("aria-activedescendant");
  }

  function highlightOpponent(k) {
    oppActive = k;
    for (const li of oppList.querySelectorAll('[role="option"]')) {
      const on = Number(li.dataset.index) === k;
      li.setAttribute("aria-selected", String(on));
      if (on) {
        li.scrollIntoView({ block: "nearest" });
        oppInput.setAttribute("aria-activedescendant", li.id);
      }
    }
  }

  // Once the arrow is up the box empties, back to its placeholder, ready for the next opponent.
  function chooseOpponent(k) {
    const { i } = oppHits[k];
    resetOpponentSearch();
    oppInput.blur();                         // so the arrow keys and + and − move the view again
    openPopup(i);
  }

  // Enter picks the highlighted name, or the only match, or a whole-name match that no other
  // shares; otherwise the list opens on its first name.
  function submitOpponent() {
    if (!data) return;
    if (oppActive >= 0 && !oppList.hidden) return chooseOpponent(oppActive);
    renderOpponents();
    if (!oppHits.length) return showOpponents(oppList.children.length > 0);
    if (oppHits.length === 1 || (oppHits[0].rank === 0 && oppHits[1].rank > 0)) return chooseOpponent(0);
    showOpponents(true);
    highlightOpponent(0);
  }

  // Each new network, and each opponent found, leaves an empty search.
  function resetOpponentSearch() {
    if (!oppForm) return;
    oppInput.value = "";
    oppHits = [];
    oppActive = -1;
    oppList.replaceChildren();
    showOpponents(false);
  }

  if (oppForm) {
    oppForm.addEventListener("submit", (e) => {
      e.preventDefault();
      submitOpponent();
    });
    oppInput.addEventListener("input", renderOpponents);
    oppInput.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (!oppHits.length) return;
        showOpponents(true);
        const step = e.key === "ArrowDown" ? 1 : -1;
        highlightOpponent(oppActive < 0 ? (step > 0 ? 0 : oppHits.length - 1) : (oppActive + step + oppHits.length) % oppHits.length);
      } else if (e.key === "Escape" && !oppList.hidden) {
        e.stopPropagation();                   // close the list, not the record
        showOpponents(false);
        oppActive = -1;
      }
    });
    oppInput.addEventListener("focus", () => showOpponents(oppList.children.length > 0));
    oppInput.addEventListener("blur", () => showOpponents(false));
    // mousedown rather than click, so the input keeps focus and the list stays open until chosen.
    oppList.addEventListener("mousedown", (e) => {
      e.preventDefault();
      const li = e.target.closest('[role="option"]');
      if (li) chooseOpponent(Number(li.dataset.index));
    });
    oppList.addEventListener("mousemove", (e) => {
      const li = e.target.closest('[role="option"]');
      if (li && Number(li.dataset.index) !== oppActive) highlightOpponent(Number(li.dataset.index));
    });
  }

  // ---- pan, zoom and taps ---------------------------------------------------------------
  const pointers = new Map();
  let gesture = null;
  // Dragging the view for this long with a record open closes the record.
  const DRAG_CLOSE_MS = 2000;
  let dragTimer = 0;
  const stopDragTimer = () => { clearTimeout(dragTimer); dragTimer = 0; };

  function local(e) {
    const box = svg.getBoundingClientRect();
    return { x: e.clientX - box.left, y: e.clientY - box.top };
  }

  function startGesture() {
    const pts = [...pointers.values()];
    if (pts.length >= 2) {
      const [a, b] = pts;
      return { pinch: true, dist: Math.hypot(a.x - b.x, a.y - b.y), mid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }, cam: { ...camera }, moved: true };
    }
    return { pinch: false, start: { ...pts[0] }, cam: { ...camera }, moved: false };
  }

  svg.addEventListener("pointerdown", (e) => {
    if (!data) return;
    stopAnimation();
    svg.setPointerCapture(e.pointerId);
    pointers.set(e.pointerId, local(e));
    gesture = startGesture();
  });

  svg.addEventListener("pointermove", (e) => {
    if (!gesture || !pointers.has(e.pointerId)) return;
    pointers.set(e.pointerId, local(e));
    const { w, h } = size();
    if (gesture.pinch && pointers.size >= 2) {
      const [a, b] = [...pointers.values()];
      const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      const s = clampScale(gesture.cam.s * Math.hypot(a.x - b.x, a.y - b.y) / gesture.dist);
      // Keep the world point that was under the fingers' midpoint under it.
      const wx = gesture.cam.x + (gesture.mid.x - w / 2) / gesture.cam.s, wy = gesture.cam.y + (gesture.mid.y - h / 2) / gesture.cam.s;
      camera = { x: wx - (mid.x - w / 2) / s, y: wy - (mid.y - h / 2) / s, s };
    } else if (!gesture.pinch) {
      const p = pointers.get(e.pointerId);
      const dx = p.x - gesture.start.x, dy = p.y - gesture.start.y;
      if (!gesture.moved && Math.hypot(dx, dy) < 5) return;
      if (!gesture.moved) {
        gesture.moved = true;
        svg.classList.add("dragging");
        if (!popup.hidden) dragTimer = setTimeout(() => { dragTimer = 0; closePopup(); }, DRAG_CLOSE_MS);
      }
      camera = { ...gesture.cam, x: gesture.cam.x - dx / gesture.cam.s, y: gesture.cam.y - dy / gesture.cam.s };
    }
    applyCamera();
  });

  function endPointer(e) {
    if (!pointers.has(e.pointerId)) return;
    pointers.delete(e.pointerId);
    stopDragTimer();                                  // the drag ended, or became a pinch
    if (pointers.size === 0) {
      svg.classList.remove("dragging");
      if (gesture && !gesture.moved && e.type === "pointerup") tap(e);
      gesture = null;
    } else {
      gesture = { ...startGesture(), moved: true };   // pinch became a drag
    }
  }
  svg.addEventListener("pointerup", endPointer);
  svg.addEventListener("pointercancel", endPointer);

  // A tap opens the record of the opponent star under it, or the nearest one within a few
  // pixels when the view is zoomed far out. Anywhere else closes the record.
  function tap(e) {
    const p = local(e), { w, h } = size();
    const wx = camera.x + (p.x - w / 2) / camera.s, wy = camera.y + (p.y - h / 2) / camera.s;
    let best = -1, bestGap = Infinity;
    nodes.forEach((n, i) => {
      const gap = Math.hypot(wx - n.x, wy - n.y) - n.edge;
      if (gap < bestGap) { bestGap = gap; best = i; }
    });
    if (best >= 0 && bestGap <= 8 / camera.s) openPopup(best);
    else closePopup();
  }

  svg.addEventListener("wheel", (e) => {
    if (!data) return;
    e.preventDefault();
    stopAnimation();
    const p = local(e);
    zoomAt(p.x, p.y, Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0018)));
  }, { passive: false });

  svg.addEventListener("keydown", (e) => {
    const g = e.target.closest && e.target.closest(".star.opponent");
    if (!g || (e.key !== "Enter" && e.key !== " ")) return;
    e.preventDefault();
    openPopup(Number(g.dataset.i), { focus: true });
  });

  $("h2h-zoom-in").addEventListener("click", () => zoomBy(ZOOM_STEP));
  $("h2h-zoom-out").addEventListener("click", () => zoomBy(1 / ZOOM_STEP));

  document.addEventListener("keydown", (e) => {
    if (!racesView.hidden) {                       // the table has the screen; the network is set aside
      // On the Head-to-Head Network page Esc leaves the table, as Return to the H2H Network does.
      if (revamp && e.key === "Escape" && !racesView.classList.contains("leaving")) {
        e.preventDefault();
        $("h2h-races-back").click();
      }
      return;
    }
    if (e.key === "Escape" && !popup.hidden) return closePopup({ refocus: popup.contains(document.activeElement) });
    if (!data || e.target === input || e.target === oppInput || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "+" || e.key === "=") zoomBy(ZOOM_STEP);
    else if (e.key === "-" || e.key === "_") zoomBy(1 / ZOOM_STEP);
    else if (revamp && ARROWS[e.key]) {
      e.preventDefault();
      startPan(e.key);
    }
  });

  // ---- arrow keys (Head-to-Head Network) -------------------------------------------------------
  // Held arrow keys move the view as dragging does, toward the arrow's direction (two at once go
  // diagonally). The speed builds up over PAN_RAMP_MS, so a tap nudges the view. Held for
  // DRAG_CLOSE_MS with a record open, they close it, as a drag does.
  const PAN_PX = 700, PAN_RAMP_MS = 250;           // px a second on screen, at full speed
  const ARROWS = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
  const held = new Set();
  let panFrame = 0, panStart = 0, panLast = 0, panTimer = 0;

  function startPan(key) {
    if (!held.size) {
      stopAnimation();
      panStart = panLast = performance.now();
      if (!popup.hidden) panTimer = setTimeout(() => { panTimer = 0; closePopup(); }, DRAG_CLOSE_MS);
    }
    held.add(key);
    if (!panFrame) panFrame = requestAnimationFrame(panStep);
  }

  function panStep(now) {
    if (!data || !held.size || !racesView.hidden) return stopPan();
    let dx = 0, dy = 0;
    for (const key of held) { dx += ARROWS[key][0]; dy += ARROWS[key][1]; }
    const len = Math.hypot(dx, dy);
    if (len) {
      const speed = PAN_PX * Math.min(1, 0.2 + (now - panStart) / PAN_RAMP_MS);
      const step = (speed * Math.min(0.05, (now - panLast) / 1000)) / camera.s;
      camera = { ...camera, x: camera.x + (dx / len) * step, y: camera.y + (dy / len) * step };
      applyCamera();
    }
    panLast = now;
    panFrame = requestAnimationFrame(panStep);
  }

  function stopPan() {
    held.clear();
    cancelAnimationFrame(panFrame);
    panFrame = 0;
    clearTimeout(panTimer);
    panTimer = 0;
  }

  document.addEventListener("keyup", (e) => {
    if (!held.delete(e.key) || held.size) return;
    stopPan();
  });
  window.addEventListener("blur", stopPan);        // a key released in another window never arrives

  // ---- the table of races --------------------------------------------------------------
  const racesView = $("h2h-races"), racesTable = $("h2h-races-table");
  let networkId = null;    // the athlete whose network is shown or loading
  let racesGen = 0;        // bumped whenever the table is opened or closed, so a late answer is dropped
  let racesData = null;    // the races on show, kept so Finals Only can redraw them without a fetch
  let finalsOnly = false;  // the table shows finals only, with the win rate over finals only
  const finalsButton = $("h2h-races-finals");

  const ordinal = (n) => {
    if (n == null) return "";
    const t = n % 100, u = n % 10;
    return `${n}${t >= 11 && t <= 13 ? "th" : u === 1 ? "st" : u === 2 ? "nd" : u === 3 ? "rd" : "th"}`;
  };
  const mark = (result, place) => (result == null ? "—" : `${result.toFixed(2)}${place != null ? ` <span class="place">${ordinal(place)}</span>` : ""}`);
  const percent = (rate) => `${(rate * 100).toFixed(1)}%`;
  const LEAVE_MS = 250;    // the table fading out, as long as its fade in (h2h_network.css)

  // The network, its toolbar and buttons are set aside (and out of the Tab order) behind the table.
  function setAside(aside) {
    for (const node of [svg, toolbar, zoomControls, popup, searchBox]) node.inert = aside;
    stage.classList.toggle("table-open", aside);
  }

  async function showRaces(athleteId, opponentId, { push = true } = {}) {
    const gen = ++racesGen;
    racesView.classList.remove("leaving");
    racesData = null;
    setFinalsOnly(false);                            // each table opens on all results
    finalsButton.hidden = true;
    // fromNetwork marks a table opened from the network page before it in the history.
    if (push) history.pushState({ athlete: athleteId, vs: opponentId, fromNetwork: true }, "", `${pageUrl}?athlete=${athleteId}&vs=${opponentId}`);
    setAside(true);
    racesView.hidden = false;
    racesView.scrollTop = 0;
    racesTable.hidden = true;
    $("h2h-races-title").textContent = "";
    $("h2h-races-summary").textContent = "Loading races…";
    $("h2h-races-back").focus();
    let d;
    try {
      const r = await fetch(racesUrl(athleteId, opponentId));
      if (r.status === 404) throw new Error("These two athletes have no races together.");
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
      d = await r.json();
    } catch (e) {
      if (gen === racesGen) $("h2h-races-summary").textContent = e.message;
      return;
    }
    if (gen !== racesGen) return;
    racesData = d;
    finalsButton.hidden = false;
    renderRaces();
    document.title = titled(`${d.athlete.name} vs ${d.opponent.name}`);
  }

  function setFinalsOnly(on) {
    finalsOnly = on;
    finalsButton.textContent = on ? "All Results" : "Finals Only";
    finalsButton.setAttribute("aria-pressed", String(on));
  }

  finalsButton.addEventListener("click", () => {
    setFinalsOnly(!finalsOnly);
    if (racesData) renderRaces();
  });

  // The races, newest first, as the server sends them: all of them with the win rate over all
  // races, or the finals only with the win rate over finals only. The column labels stay the same.
  function renderRaces() {
    const d = racesData, a = d.athlete.name, o = d.opponent.name;
    const record = finalsOnly ? d.final_record : d.record;
    const races = finalsOnly ? d.races.filter((x) => x.final) : d.races;
    const n = record.wins + record.losses + record.draws;
    $("h2h-races-title").innerHTML = `${esc(a)} <span>vs</span> ${esc(o)}`;
    if (!n) {
      $("h2h-races-summary").textContent = "They never met in a final.";
      racesTable.hidden = true;
      return;
    }
    const counted = (k, one, many) => `${k.toLocaleString()} ${k === 1 ? one : many}`;
    const trend = (v) => (v > 0 ? "pos-text" : v < 0 ? "neg-text" : "even-text");
    // Each part stays on one line when the summary wraps on a narrow screen.
    $("h2h-races-summary").innerHTML = [finalsOnly ? counted(n, "final", "finals") : counted(n, "race", "races"),
      `<span class="pos-text">${counted(record.wins, "win", "wins")}</span>, `
        + `<span class="neg-text">${counted(record.losses, "loss", "losses")}</span>, ${counted(record.draws, "draw", "draws")}`,
      `win rate <b class="pos-text">${percent(record.rate)}</b>`,
      `net <b class="${trend(record.diff)}">${signed(record.diff)}</b>`].map((part) => `<span>${part}</span>`).join(" · ");
    const numeric = new Set([4, 5, 7]);
    $("h2h-races-head").innerHTML = ["Date", "Venue", "Competition", "Round", a, o, "Winner", "Win Rate"]
      .map((h, i) => `<th scope="col"${numeric.has(i) ? ' class="num"' : ""}>${esc(h)}</th>`).join("");
    $("h2h-races-rows").innerHTML = races.map((x) => {
      const who = x.winner === "athlete" ? a : x.winner === "opponent" ? o : "Draw";
      const cls = x.winner === "athlete" ? "pos-text" : x.winner === "opponent" ? "neg-text" : "even-text";
      // The win rate after the race: green when it went up, red when it went down, grey otherwise.
      const rate = finalsOnly ? x.final_rate : x.rate, change = finalsOnly ? x.final_change : x.change;
      const up = change > 0 ? "pos-text" : change < 0 ? "neg-text" : "same";
      return `<tr><td class="date">${esc(x.date || "")}</td><td>${esc(x.venue || "")}</td>`
        + `<td>${esc(x.competition || "")}</td><td>${esc(x.round || "")}</td>`
        + `<td class="num">${mark(x.result, x.place)}</td><td class="num">${mark(x.opponent_result, x.opponent_place)}</td>`
        + `<td class="${cls}">${esc(who)}</td><td class="num ${up}">${percent(rate)}</td></tr>`;
    }).join("");
    racesTable.hidden = false;
  }

  // The table fades out over the network, which is back in use straight away.
  function hideRaces() {
    if (racesView.hidden || racesView.classList.contains("leaving")) return;
    const gen = ++racesGen;
    setAside(false);
    if (data) document.title = titled(data.athlete.name);
    racesView.classList.add("leaving");
    setTimeout(() => {
      if (gen !== racesGen) return;            // opened again while fading
      racesView.classList.remove("leaving");
      racesView.hidden = true;
      // Back on the network, the record that opened the table keeps the focus.
      const button = popup.hidden ? null : popup.querySelector(".more");
      if (button) button.focus();
    }, reduceMotion ? 0 : LEAVE_MS);
  }

  $("h2h-races-back").addEventListener("click", () => {
    if (history.state && history.state.fromNetwork) return history.back();
    const id = new URLSearchParams(location.search).get("athlete");
    history.replaceState({ athlete: Number(id) }, "", `${pageUrl}?athlete=${id}`);
    fromUrl();
  });

  // ---- moving between the search and a network ----------------------------------------
  // `via` is the opponent star being switched to: the camera dives into it while its network loads.
  async function openNetwork(id, { push = true, via = null } = {}) {
    const gen = ++generation;
    networkId = id;
    const dive = via && data && !reduceMotion;
    closePopup();
    data = null; nodes = []; starEls = []; centerNode = null;     // no taps or zooms on the network that is leaving
    searchBox.classList.add("gone");
    input.blur();
    stage.classList.add("zoomed");
    if (push) history.pushState({ athlete: id }, "", `${pageUrl}?athlete=${id}`);
    const started = performance.now();
    const flight = dive ? animateCamera({ x: via.x, y: via.y, s: clampScale(camera.s * 3.2) }, 800, { fade: "out" }) : null;
    // On the Head-to-Head Network page the view flies through the field to the athlete's own star.
    const trip = field && !dive ? field.flyTo(id, shapeFor(id), landingGuess()) : null;
    if (trip) {
      stage.classList.add("landing");
      fadeOut(gen);                                    // a network already shown fades as the flight starts
    }
    let payload;
    try {
      const r = await fetch(networkUrl(id));
      if (r.status === 404) throw new Error("That athlete has no head to head records.");
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
      payload = await r.json();
    } catch (e) {
      if (gen !== generation) return;
      showSearch({ push: false });
      setNote(e.message);
      return;
    }
    if (flight) await flight;
    if (gen !== generation) return;
    if (trip && await land(trip, payload, gen)) return;
    if (gen !== generation) return;
    // Let the search box fade before the star appears.
    const wait = dive || reduceMotion ? 0 : Math.max(0, 380 - (performance.now() - started));
    setTimeout(() => {
      if (gen !== generation) return;
      const close = dive ? camera.s : 0;
      draw(payload);
      world.style.opacity = "0";
      const home = homeCamera();
      // After a dive the new athlete starts large where the old star was, and the view pulls back.
      camera = { x: 0, y: 0, s: dive ? close : home.s * 0.03 };
      if (field) field.anchor(camera);                 // the field carries on behind the new network
      applyCamera();
      animateCamera(home, reduceMotion ? 0 : dive ? 1300 : 1700, { fade: "in", reframe: true })
        .then((arrived) => { if (arrived) shine(); });
    }, wait);
  }

  function fadeOut(gen) {
    const from = Number(world.style.opacity || 1), start = performance.now();
    const step = (now) => {
      if (gen !== generation) return;
      const t = reduceMotion ? 1 : Math.min(1, (now - start) / 300);
      world.style.opacity = String(from * (1 - t));
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  // Where the athlete's star should end up, until their network says: the middle of the screen
  // below the top bar.
  function landingGuess() {
    const { w, h } = size(), top = topbarHeight();
    return { x: w / 2, y: top + (h - top) / 2, r: 40, stroke: 1.5 };
  }

  // The flight through the field lands the athlete's star where their network's centre star sits
  // in the home view, at its size; the network then fades in round it. Its stars are only put on
  // the page once the flight has arrived, as doing so mid-flight would stall it. False when the
  // field could not be shown (the network then flies in from far away) or the flight
  // was called off.
  async function land(trip, payload, gen) {
    const laid = arrange(payload), home = homeCamera(laid.center, laid.nodes), { w, h } = size();
    const landed = await trip.land({ x: w / 2 - home.x * home.s, y: h / 2 - home.y * home.s,
      r: laid.center.tip * home.s, stroke: 3 * home.s });
    if (gen !== generation) return true;
    stage.classList.remove("landing");
    if (!landed) return false;
    draw(payload, laid);
    world.style.opacity = "0";
    camera = home;
    field.anchor(camera);
    applyCamera();
    const arrived = await animateCamera(home, reduceMotion ? 0 : FADE_IN_MS, { fade: "in", reframe: true });
    field.release();
    if (arrived) shine();
    return true;
  }

  function showSearch({ push = true } = {}) {
    generation++;
    networkId = null;
    stage.classList.remove("landing");
    if (field) field.overview();
    hideRaces();
    stopAnimation(false);
    closePopup();
    data = null; nodes = []; starEls = []; centerNode = null;
    toolbar.hidden = true;
    setCollapsed(false);
    zoomControls.hidden = true;
    world.replaceChildren();
    world.style.opacity = "0";
    stage.classList.remove("zoomed");
    searchBox.classList.remove("gone");
    document.title = titled("");
    if (push) history.pushState({}, "", pageUrl);
    input.focus();
    input.select();
  }

  $("h2h-new-search").addEventListener("click", () => showSearch());
  // Recenter also closes any open record, so its arrow and box do not linger over the home view,
  // and the athlete's star shines once the view is back on it.
  $("h2h-recenter").addEventListener("click", () => {
    if (!data) return;
    closePopup();
    animateCamera(homeCamera(), reduceMotion ? 0 : 600).then((arrived) => { if (arrived) shine(); });
  });

  // The expand button folds the window down to its row (New search, Recenter and itself) and opens
  // it again. A record is placed clear of the window, so its size is measured again. A new search
  // opens it.
  const collapseButton = $("h2h-collapse"), toolbarBody = $("h2h-toolbar-body");
  function setCollapsed(collapsed) {
    toolbar.classList.toggle("collapsed", collapsed);
    toolbarBody.hidden = collapsed;
    collapseButton.setAttribute("aria-expanded", String(!collapsed));
    const label = collapsed ? "Show the details" : "Hide the details";
    collapseButton.title = label;
    collapseButton.querySelector(".visually-hidden").textContent = label;
    metrics = null;
  }
  collapseButton.addEventListener("click", () => setCollapsed(!toolbar.classList.contains("collapsed")));

  // ?athlete=<id> is a network, and &vs=<id> adds the table of their races against that opponent.
  // Going back from the table to the network it was opened from leaves that network as it was.
  function fromUrl() {
    const params = new URLSearchParams(location.search);
    const id = Number(params.get("athlete")), vs = Number(params.get("vs"));
    if (!(Number.isInteger(id) && id > 0)) return showSearch({ push: false });
    if (networkId !== id) openNetwork(id, { push: false });
    if (Number.isInteger(vs) && vs > 0) showRaces(id, vs, { push: false });
    else hideRaces();
  }
  window.addEventListener("popstate", fromUrl);

  function syncTopbar() {
    document.body.style.setProperty("--topbar-h", `${topbarHeight()}px`);
    metrics = null;
    if (data) applyCamera();
  }
  window.addEventListener("resize", syncTopbar);
  syncTopbar();
  fromUrl();
})();
