// Athlete page: the Glicko rating after each race, drawn in SVG. Dragging over the graph zooms to
// the dragged box (a flat drag zooms the dates only and fits the ratings to them); the scroll wheel
// and a pinch zoom both axes; the From/to dates zoom to that range; double-click or Reset shows the
// whole career. Each race is a circle on the curve, and clicking one shows the race and the change
// in rating. The data is fetched from /api/athletes/<id>/ratings the first time it is shown.
// The Records page (records.js) draws the world record's progression with the same graph: its
// options give the values, axis titles and popup, a stepped line, and an axis centred on a value.
(() => {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";
  const DAY = 864e5;
  const M = { top: 14, right: 18, bottom: 46, left: 64 };   // room for the ticks and axis titles
  const SAME_DAY_STEP = DAY / 4;      // same-day races sit a quarter day apart, so each can be picked
  const MIN_X_SPAN = 7 * DAY, MIN_Y_SPAN = 4;
  const ZOOM_STEP = 1.25;             // one wheel notch, or + and −
  const DRAG_MIN_PX = 6;              // a shorter drag is a click
  const FLAT_PX = 16;                 // a drag flatter than this zooms the dates only
  const HIT_PX = 16;                  // pick the nearest circle within this distance (a 32px target)
  const R = 4, R_ON = 6;              // circle radius, and when hovered or picked
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  const parseDate = (s) => {
    const m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(s || "");
    return m ? Date.UTC(+m[1], +m[2] - 1, +m[3]) : NaN;
  };
  const isoDate = (t) => new Date(t).toISOString().slice(0, 10);
  const usDate = (s) => {
    const m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(s || "");
    return m ? `${+m[2]}/${+m[3]}/${m[1]}` : s || "";
  };
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

  function el(tag, attrs = {}, parent = null) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (parent) parent.append(node);
    return node;
  }

  // Round numbers for the rating axis: steps of 1, 2, 2.5 or 5 × 10^n.
  function niceTicks(lo, hi, count) {
    const raw = (hi - lo) / Math.max(1, count);
    const mag = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].map((f) => f * mag).find((s) => s >= raw) || 10 * mag;
    const out = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(+v.toFixed(6));
    return { ticks: out, step };
  }

  // Dates: years over more than four years, months over a shorter span, days when zoomed right in.
  function dateTicks(x0, x1, maxTicks) {
    const years = (x1 - x0) / (365.25 * DAY);
    const out = [];
    if (years > 4) {
      const step = [1, 2, 5, 10, 20].find((s) => years / s <= maxTicks) || 25;
      for (let y = Math.ceil(new Date(x0).getUTCFullYear() / step) * step; ; y += step) {
        const t = Date.UTC(y, 0, 1);
        if (t > x1) break;
        if (t >= x0) out.push({ t, label: String(y) });
      }
    } else if ((x1 - x0) / DAY > 45) {
      const months = (x1 - x0) / (30.44 * DAY);
      const step = [1, 2, 3, 6].find((s) => months / s <= maxTicks) || 12;
      const d = new Date(x0);
      const y = d.getUTCFullYear();
      for (let m = Math.ceil(d.getUTCMonth() / step) * step; ; m += step) {
        const t = Date.UTC(y, m, 1);
        if (t > x1) break;
        const td = new Date(t);
        // January is labelled with its year alone, the other months with month and year.
        if (t >= x0) out.push({ t, label: td.getUTCMonth() === 0 ? String(td.getUTCFullYear()) : `${MONTHS[td.getUTCMonth()]} ${td.getUTCFullYear()}` });
      }
    } else {
      const days = (x1 - x0) / DAY;
      const step = [1, 2, 7, 14].find((s) => days / s <= maxTicks) || 14;
      for (let t = Math.ceil(x0 / (step * DAY)) * step * DAY; t <= x1; t += step * DAY) {
        const d = new Date(t);
        out.push({ t, label: `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()}` });
      }
    }
    return out;
  }

  // A point of radius r as a circle, square, diamond or triangle, each about the circle's size.
  function marker(shape, cx, cy, r, parent) {
    const pts = (list) => list.map(([x, y]) => `${(cx + x).toFixed(1)},${(cy + y).toFixed(1)}`).join(" ");
    if (shape === "square") {
      const h = r * 0.9;
      return el("rect", { x: cx - h, y: cy - h, width: 2 * h, height: 2 * h, rx: 1 }, parent);
    }
    if (shape === "diamond") {
      const h = r * 1.3;
      return el("polygon", { points: pts([[0, -h], [h, 0], [0, h], [-h, 0]]) }, parent);
    }
    if (shape === "triangle") {
      const h = r * 1.45;
      return el("polygon", { points: pts([[0, -h], [h * 0.866, h * 0.5], [-h * 0.866, h * 0.5]]) }, parent);
    }
    return el("circle", { cx, cy, r }, parent);
  }

  // The athlete page's popup: the race, the place and the rating after it with its change.
  function ratingPopup(r, { line, labelled }) {
    line("chart-popup-date").textContent = usDate(r.date);
    line().textContent = [r.venue, r.country_name || r.country].filter(Boolean).join(", ");
    line().textContent = r.round || "";
    labelled("Result", r.result != null ? r.result.toFixed(2) : "—");
    labelled("Pos", r.place != null ? String(r.place) : "—");
    const rating = labelled("Rating", r.rating_after.toFixed(1));
    // The change from before the race: green for a gain, red for a loss.
    const diff = Math.round((r.rating_after - r.rating_before) * 10) / 10;
    const change = document.createElement("span");
    change.className = diff > 0 ? "pos" : diff < 0 ? "neg" : "even";
    change.textContent = ` (${diff > 0 ? "+" : diff < 0 ? "−" : "±"}${Math.abs(diff).toFixed(1)})`;
    rating.append(change);
  }

  // Options besides the athlete page's (url and the From/to inputs, each may be left out):
  //   yOf(race)       the value drawn for a race (the rating after it)
  //   dateOf(race)    its date, YYYY-MM-DD (race.date)
  //   xTitle, yTitle  the axis titles
  //   describe(race, {line, labelled})  fills the popup
  //   step            draw the line as steps: each value holds until the next point, and past the
  //                   last one to the end given to setData
  //   centerY         the whole graph (before zooming) has this value in the middle of its axis
  //   minYSpan, minPad  the least span zoomed to, and the least padding above and below the values
  //   onSelect(race, i)  called when a point is picked
  //   styleOf(race)   {color, shape} for its point (shape: circle, square, diamond or triangle)
  //                   and, with step, the line that follows it
  function create(container, {
    url = null, fromInput = null, toInput = null, resetButton = null,
    yOf = (race) => race.rating_after, dateOf = (race) => race.date, xTitle = "Date", yTitle = "Glicko Rating",
    describe = ratingPopup, step = false, centerY = null, minYSpan = MIN_Y_SPAN, minPad = 10,
    onSelect = null, styleOf = null,
    label ="Glicko rating after each race. Arrow keys move between races, + and − zoom, 0 resets, Esc closes a race.",
    texts = { loading: "Loading ratings…", empty: "No Glicko ratings for this athlete.", failed: "The ratings could not be loaded" },
  } = {}) {
    let points = null;           // [{x, y, race}], oldest first
    let full = null, view = null;
    let endX = null;             // with step: where the last value's line ends
    let loading = null;
    let hover = -1, selected = -1;
    let size = { w: 0, h: 0 };

    container.tabIndex = 0;
    container.setAttribute("role", "application");
    container.setAttribute("aria-label", label);

    const svg = el("svg", { "aria-hidden": "true" });
    const clipId = `chart-clip-${Math.random().toString(36).slice(2)}`;
    const clipRect = el("rect", {}, el("clipPath", { id: clipId }, el("defs", {}, svg)));
    const grid = el("g", { class: "grid" }, svg);
    const axes = el("g", {}, svg);
    const plot = el("g", { "clip-path": `url(#${clipId})` }, svg);
    const curve = el("path", { class: "curve" }, plot);
    const segments = el("g", {}, plot);      // with styleOf: the line in one piece per point
    const dots = el("g", {}, plot);
    const box = el("rect", { class: "zoom-box", visibility: "hidden" }, svg);
    const overlay = el("rect", { class: "overlay" }, svg);
    container.append(svg);

    const message = document.createElement("p");
    message.className = "chart-message";
    message.setAttribute("aria-live", "polite");
    container.append(message);

    const popup = document.createElement("div");
    popup.className = "h2h-popup chart-popup";
    popup.setAttribute("role", "dialog");
    popup.hidden = true;
    container.append(popup);

    // ---- scales ------------------------------------------------------------------
    const plotW = () => Math.max(1, size.w - M.left - M.right);
    const plotH = () => Math.max(1, size.h - M.top - M.bottom);
    const sx = (x) => M.left + ((x - view.x0) / (view.x1 - view.x0)) * plotW();
    const sy = (y) => M.top + (1 - (y - view.y0) / (view.y1 - view.y0)) * plotH();
    const ix = (px) => view.x0 + ((px - M.left) / plotW()) * (view.x1 - view.x0);
    const iy = (py) => view.y0 + (1 - (py - M.top) / plotH()) * (view.y1 - view.y0);

    // The rating along the curve at any date, between the races either side (stepped: the last one's).
    function valueAt(x) {
      if (x <= points[0].x) return points[0].y;
      const last = points[points.length - 1];
      if (x >= last.x) return last.y;
      let lo = 0, hi = points.length - 1;
      while (hi - lo > 1) {
        const mid = (lo + hi) >> 1;
        if (points[mid].x <= x) lo = mid; else hi = mid;
      }
      const a = points[lo], b = points[hi];
      if (step) return a.y;
      return a.y + ((b.y - a.y) * (x - a.x)) / (b.x - a.x || 1);
    }

    // Ratings from just under the lowest to just over the highest the curve reaches between x0 and x1.
    function fitY(x0, x1) {
      let lo = Math.min(valueAt(x0), valueAt(x1)), hi = Math.max(valueAt(x0), valueAt(x1));
      for (const p of points) if (p.x >= x0 && p.x <= x1) { lo = Math.min(lo, p.y); hi = Math.max(hi, p.y); }
      const pad = Math.max((hi - lo) * 0.08, minPad);
      return { y0: lo - pad, y1: hi + pad };
    }

    // Keep the view inside the whole career, and not zoomed in past a week or a few rating points.
    function clampView(v) {
      const fx = full.x1 - full.x0, fy = full.y1 - full.y0;
      const xs = clamp(v.x1 - v.x0, Math.min(MIN_X_SPAN, fx), fx);
      const ys = clamp(v.y1 - v.y0, Math.min(minYSpan, fy), fy);
      const xc = (v.x0 + v.x1) / 2, yc = (v.y0 + v.y1) / 2;
      const x0 = clamp(xc - xs / 2, full.x0, full.x1 - xs);
      const y0 = clamp(yc - ys / 2, full.y0, full.y1 - ys);
      return { x0, x1: x0 + xs, y0, y1: y0 + ys };
    }

    function setView(v) {
      view = clampView(v);
      render();
      syncInputs();
    }

    function zoomAt(px, py, factor) {
      const x = ix(px), y = iy(py);
      setView({
        x0: x - (x - view.x0) * factor, x1: x + (view.x1 - x) * factor,
        y0: y - (y - view.y0) * factor, y1: y + (view.y1 - y) * factor,
      });
    }

    function zoomToDates(x0, x1) {
      setView({ x0, x1, ...fitY(x0, x1) });
    }

    // ---- drawing -----------------------------------------------------------------
    function render() {
      if (!view) return;
      size = { w: container.clientWidth, h: container.clientHeight };
      if (!size.w || !size.h) return;           // hidden
      svg.setAttribute("viewBox", `0 0 ${size.w} ${size.h}`);
      const pw = plotW(), ph = plotH();
      for (const r of [clipRect, overlay]) {
        r.setAttribute("x", M.left); r.setAttribute("y", M.top);
        r.setAttribute("width", pw); r.setAttribute("height", ph);
      }
      grid.replaceChildren();
      axes.replaceChildren();

      const { ticks: yTicks, step: tickStep } = niceTicks(view.y0, view.y1, Math.max(3, Math.round(ph / 55)));
      // As many decimals as the step has: 0.5 and 0.1 one, 0.25 and 0.05 two.
      const decimals = (String(+tickStep.toFixed(6)).split(".")[1] || "").length;
      const yFmt = (v) => (tickStep < 1 ? v.toFixed(decimals) : Math.round(v).toLocaleString());
      for (const v of yTicks) {
        const y = Math.round(sy(v)) + 0.5;
        el("line", { x1: M.left, x2: M.left + pw, y1: y, y2: y }, grid);
        el("text", { class: "tick", x: M.left - 8, y, "text-anchor": "end", "dominant-baseline": "middle" }, axes).textContent = yFmt(v);
      }
      for (const { t, label } of dateTicks(view.x0, view.x1, Math.max(2, Math.floor(pw / 80)))) {
        const x = Math.round(sx(t)) + 0.5;
        el("line", { x1: x, x2: x, y1: M.top, y2: M.top + ph }, grid);
        el("text", { class: "tick", x, y: M.top + ph + 18, "text-anchor": "middle" }, axes).textContent = label;
      }
      el("line", { class: "axis-line", x1: M.left, x2: M.left + pw, y1: M.top + ph + 0.5, y2: M.top + ph + 0.5 }, axes);
      el("line", { class: "axis-line", x1: M.left - 0.5, x2: M.left - 0.5, y1: M.top, y2: M.top + ph }, axes);
      el("text", { class: "axis-title", x: M.left + pw / 2, y: size.h - 6, "text-anchor": "middle" }, axes).textContent = xTitle;
      el("text", { class: "axis-title", transform: `translate(14 ${M.top + ph / 2}) rotate(-90)`, "text-anchor": "middle" }, axes).textContent = yTitle;

      const X = (x) => sx(x).toFixed(1), Y = (y) => sy(y).toFixed(1);
      segments.replaceChildren();
      if (step && styleOf) {
        // Each point's own colour, for the line that follows it: across until the next point and
        // down (or up) to it, and for the last point, across to endX.
        curve.removeAttribute("d");
        points.forEach((p, i) => {
          const next = points[i + 1];
          const to = next ? next.x : endX != null && endX > p.x ? endX : null;
          if (to == null) return;
          const d = `M${X(p.x)} ${Y(p.y)}L${X(to)} ${Y(p.y)}${next ? `L${X(next.x)} ${Y(next.y)}` : ""}`;
          el("path", { class: "curve", d, style: `stroke:${styleOf(p.race).color}` }, segments);
        });
      } else if (step) {
        // Across at each value until the next point, then down (or up) to it; the last runs to endX.
        let d = `M${X(points[0].x)} ${Y(points[0].y)}`;
        for (let i = 1; i < points.length; i++) d += `L${X(points[i].x)} ${Y(points[i - 1].y)}L${X(points[i].x)} ${Y(points[i].y)}`;
        const last = points[points.length - 1];
        if (endX != null && endX > last.x) d += `L${X(endX)} ${Y(last.y)}`;
        curve.setAttribute("d", d);
      } else {
        curve.setAttribute("d", points.map((p, i) => `${i ? "L" : "M"}${X(p.x)} ${Y(p.y)}`).join(""));
      }
      dots.replaceChildren();
      const slack = (view.x1 - view.x0) * 0.02;
      points.forEach((p, i) => {
        if (p.x < view.x0 - slack || p.x > view.x1 + slack) return;
        const cls = i === selected ? "race selected" : i === hover ? "race hover" : "race";
        const r = i === selected || i === hover ? R_ON : R;
        if (!styleOf) { el("circle", { class: cls, cx: sx(p.x), cy: sy(p.y), r }, dots); return; }
        const { color, shape } = styleOf(p.race);
        const m = marker(shape, sx(p.x), sy(p.y), r, dots);
        m.setAttribute("class", `${cls} styled`);
        m.style.setProperty("--mark", color);
      });
      // The picked circle is drawn last, over its neighbours.
      const picked = dots.querySelector(".selected");
      if (picked) dots.append(picked);
      placePopup();
    }

    function inView(p) {
      return p.x >= view.x0 && p.x <= view.x1 && p.y >= view.y0 && p.y <= view.y1;
    }

    // The circle nearest a point on the screen, within HIT_PX.
    function nearest(px, py) {
      let best = -1, bestD = HIT_PX;
      points.forEach((p, i) => {
        if (!inView(p)) return;
        const d = Math.hypot(sx(p.x) - px, sy(p.y) - py);
        if (d <= bestD) { best = i; bestD = d; }
      });
      return best;
    }

    // ---- the race popup ------------------------------------------------------------
    function line(parent, cls = "") {
      const p = document.createElement("p");
      if (cls) p.className = cls;
      parent.append(p);
      return p;
    }
    function labelled(parent, label, value) {
      const p = line(parent);
      p.append(`${label} `);
      const b = document.createElement("b");
      b.textContent = value;
      p.append(b);
      return p;
    }

    function openPopup(i) {
      selected = i;
      const r = points[i].race;
      popup.replaceChildren();
      const close = document.createElement("button");
      close.type = "button";
      close.className = "close";
      close.setAttribute("aria-label", "Close");
      close.textContent = "×";
      close.addEventListener("click", () => closePopup(true));
      popup.append(close);
      describe(r, { line: (cls) => line(popup, cls), labelled: (label, value) => labelled(popup, label, value) });
      popup.setAttribute("aria-label", `${usDate(r.date)}, ${r.round || "race"}`);
      popup.hidden = false;
      render();
      if (onSelect) onSelect(r, i);
    }

    function closePopup(refocus = false) {
      if (selected < 0 && popup.hidden) return;
      selected = -1;
      popup.hidden = true;
      render();
      if (refocus) container.focus();
    }

    // Beside the circle, on whichever side has room, inside the graph.
    function placePopup() {
      if (selected < 0 || popup.hidden) return;
      const p = points[selected];
      if (!inView(p)) { popup.style.visibility = "hidden"; return; }
      popup.style.visibility = "";
      const cx = sx(p.x), cy = sy(p.y);
      const w = popup.offsetWidth, h = popup.offsetHeight, gap = 12;
      let left = cx + gap;
      if (left + w > size.w - 4) left = cx - gap - w;
      left = clamp(left, 4, Math.max(4, size.w - w - 4));
      const top = clamp(cy - h / 2, 4, Math.max(4, size.h - h - 4));
      popup.style.left = `${left}px`;
      popup.style.top = `${top}px`;
    }

    // ---- pointer: drag to zoom to a box, click a circle, pinch and wheel to zoom ----------
    const pointers = new Map();
    let drag = null, pinch = null;

    function local(e) {
      const r = svg.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    }

    overlay.addEventListener("pointerdown", (e) => {
      if (!view || (e.pointerType === "mouse" && e.button !== 0)) return;
      overlay.setPointerCapture(e.pointerId);
      pointers.set(e.pointerId, local(e));
      container.focus({ preventScroll: true });
      if (pointers.size === 2) {
        const [a, b] = [...pointers.values()];
        drag = null;
        box.setAttribute("visibility", "hidden");
        pinch = { view: { ...view }, d: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)), mid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 } };
      } else if (pointers.size === 1) {
        const p = local(e);
        drag = { x: p.x, y: p.y, moved: false };
      }
    });

    overlay.addEventListener("pointermove", (e) => {
      if (!view) return;
      const p = local(e);
      if (pointers.has(e.pointerId)) pointers.set(e.pointerId, p);
      if (pinch && pointers.size >= 2) {
        const [a, b] = [...pointers.values()];
        const d = Math.max(1, Math.hypot(a.x - b.x, a.y - b.y));
        const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
        const f = pinch.d / d, v = pinch.view;
        // The point of the graph under the fingers' first midpoint stays under their midpoint.
        const kx = (pinch.mid.x - M.left) / plotW(), ky = 1 - (pinch.mid.y - M.top) / plotH();
        const ax = v.x0 + kx * (v.x1 - v.x0), ay = v.y0 + ky * (v.y1 - v.y0);
        const xs = (v.x1 - v.x0) * f, ys = (v.y1 - v.y0) * f;
        const nx = (mid.x - M.left) / plotW(), ny = 1 - (mid.y - M.top) / plotH();
        if (selected >= 0) closePopup();
        setView({ x0: ax - nx * xs, x1: ax - nx * xs + xs, y0: ay - ny * ys, y1: ay - ny * ys + ys });
        return;
      }
      if (drag) {
        if (!drag.moved && Math.hypot(p.x - drag.x, p.y - drag.y) < DRAG_MIN_PX) return;
        drag.moved = true;
        const x = clamp(p.x, M.left, M.left + plotW()), y = clamp(p.y, M.top, M.top + plotH());
        const flat = Math.abs(y - drag.y) < FLAT_PX;
        box.setAttribute("x", Math.min(x, drag.x));
        box.setAttribute("width", Math.abs(x - drag.x));
        box.setAttribute("y", flat ? M.top : Math.min(y, drag.y));
        box.setAttribute("height", flat ? plotH() : Math.abs(y - drag.y));
        box.setAttribute("visibility", "visible");
        return;
      }
      const i = nearest(p.x, p.y);
      overlay.classList.toggle("on-race", i >= 0);
      if (i !== hover) { hover = i; render(); }
    });

    function endPointer(e) {
      if (!pointers.has(e.pointerId)) return;
      const p = local(e);
      pointers.delete(e.pointerId);
      if (pinch) {
        if (pointers.size < 2) pinch = null;   // the finger left on the screen does not start a drag
        return;
      }
      if (!drag) return;
      const d = drag;
      drag = null;
      box.setAttribute("visibility", "hidden");
      if (e.type === "pointercancel") return;
      if (!d.moved) {
        const i = nearest(p.x, p.y);
        if (i >= 0) openPopup(i); else closePopup();
        return;
      }
      const x = clamp(p.x, M.left, M.left + plotW()), y = clamp(p.y, M.top, M.top + plotH());
      if (Math.abs(x - d.x) < DRAG_MIN_PX) return;
      const x0 = ix(Math.min(x, d.x)), x1 = ix(Math.max(x, d.x));
      closePopup();
      if (Math.abs(y - d.y) < FLAT_PX) zoomToDates(x0, x1);
      else setView({ x0, x1, y0: iy(Math.max(y, d.y)), y1: iy(Math.min(y, d.y)) });
    }
    overlay.addEventListener("pointerup", endPointer);
    overlay.addEventListener("pointercancel", endPointer);
    overlay.addEventListener("pointerleave", () => {
      if (hover >= 0 && !drag) { hover = -1; overlay.classList.remove("on-race"); render(); }
    });

    overlay.addEventListener("wheel", (e) => {
      if (!view) return;
      e.preventDefault();
      const p = local(e);
      closePopup();
      zoomAt(p.x, p.y, e.deltaY < 0 ? 1 / ZOOM_STEP : ZOOM_STEP);
    }, { passive: false });
    overlay.addEventListener("dblclick", (e) => {
      e.preventDefault();
      reset();
    });

    // ---- keys ------------------------------------------------------------------------
    container.addEventListener("keydown", (e) => {
      if (!view || (e.target !== container && !popup.contains(e.target))) return;
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        const visible = points.map((p, i) => (inView(p) ? i : -1)).filter((i) => i >= 0);
        if (!visible.length) return;
        e.preventDefault();
        const at = visible.indexOf(selected >= 0 ? selected : hover);
        const next = at < 0 ? (e.key === "ArrowRight" ? 0 : visible.length - 1)
          : clamp(at + (e.key === "ArrowRight" ? 1 : -1), 0, visible.length - 1);
        openPopup(visible[next]);
      } else if (e.key === "Escape") {
        if (selected >= 0) { e.preventDefault(); closePopup(true); }
      } else if (e.key === "+" || e.key === "=" || e.key === "-" || e.key === "_") {
        e.preventDefault();
        closePopup();
        zoomAt(M.left + plotW() / 2, M.top + plotH() / 2, e.key === "+" || e.key === "=" ? 1 / ZOOM_STEP : ZOOM_STEP);
      } else if (e.key === "0") {
        e.preventDefault();
        reset();
      }
    });

    // ---- the From/to dates ------------------------------------------------------------
    function syncInputs() {
      if (!view || !fromInput || !toInput) return;
      fromInput.value = isoDate(clamp(view.x0, full.first, full.last));
      // The view runs to the end of its last day, so that day is the one shown.
      toInput.value = isoDate(clamp(view.x1 - 1, full.first, full.last));
    }

    // changed: the box the user changed. A "to" date before "from" moves "from" to January 1st of the
    // "to" date's year (or the first race, if later); a "from" date after "to" swaps the two.
    function fromDates(changed) {
      if (changed === toInput && fromInput.value && toInput.value && fromInput.value > toInput.value) {
        fromInput.value = [fromInput.min, `${toInput.value.slice(0, 4)}-01-01`].sort().pop();
      }
      let a = parseDate(fromInput.value), b = parseDate(toInput.value);
      if (!Number.isFinite(a) || !Number.isFinite(b) || !full) return;
      if (a > b) [a, b] = [b, a];
      closePopup();
      zoomToDates(a, b + DAY);
    }
    if (fromInput && toInput) {
      fromInput.addEventListener("change", () => fromDates(fromInput));
      toInput.addEventListener("change", () => fromDates(toInput));
    }
    if (resetButton) resetButton.addEventListener("click", reset);

    function reset() {
      if (!full) return;
      closePopup();
      setView({ x0: full.x0, x1: full.x1, y0: full.y0, y1: full.y1 });
    }

    // ---- data ----------------------------------------------------------------------
    function say(text) {
      message.textContent = text;
      message.hidden = !text;
    }

    // races: oldest first, each with its date (YYYY-MM-DD). end (ms, optional): with step, the
    // last value's line runs to that date, and the graph reaches it. Shows the whole graph again.
    function setData(races, end = null) {
      const seen = new Map();
      points = [];
      selected = hover = -1;
      popup.hidden = true;
      for (const race of races) {
        const t = parseDate(dateOf(race));
        const y = yOf(race);
        if (!Number.isFinite(t) || y == null) continue;
        const k = seen.get(t) || 0;
        seen.set(t, k + 1);
        points.push({ x: t + k * SAME_DAY_STEP, y, race });
      }
      if (!points.length) {
        view = full = null;
        for (const g of [grid, axes, segments, dots]) g.replaceChildren();
        curve.removeAttribute("d");
        say(texts.empty);
        for (const input of [fromInput, toInput, resetButton]) if (input) input.disabled = true;
        return;
      }
      const first = points[0].x;
      endX = end != null && end > points[points.length - 1].x ? end : null;
      const last = endX ?? points[points.length - 1].x;
      const pad = Math.max((last - first) * 0.03, 20 * DAY);
      let ys = fitY(first, last);
      if (centerY != null) {
        // As far above the centre as below it, so the centre is in the middle.
        const half = Math.max(ys.y1 - centerY, centerY - ys.y0);
        ys = { y0: centerY - half, y1: centerY + half };
      }
      full = { x0: first - pad, x1: last + pad, ...ys, first, last };
      for (const input of [fromInput, toInput]) {
        if (!input) continue;
        input.min = isoDate(first);
        input.max = isoDate(last);
      }
      for (const input of [fromInput, toInput, resetButton]) if (input) input.disabled = false;
      say("");
      view = { x0: full.x0, x1: full.x1, y0: full.y0, y1: full.y1 };
      render();
      syncInputs();
    }

    new ResizeObserver(() => render()).observe(container);

    return {
      // Load and draw the first time the graph is shown; afterwards just redraw at its size.
      show() {
        if (points || !url) { render(); return; }
        if (loading) return;
        say(texts.loading);
        loading = fetch(url)
          .then(async (r) => {
            if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
            return r.json();
          })
          .then(setData)
          .catch((e) => {
            loading = null;
            say(`${texts.failed}: ${e.message}`);
          });
      },
      setData,
      say,
    };
  }

  window.AthleteChart = { create, marker };
})();
