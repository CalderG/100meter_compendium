// The field of stars behind the Head-to-Head Network page: one star for every athleteId
// in the race table, on black. Each star has a star-shaped outline and the
// colour of the athlete's peak rating (yellow, blue or white, as their star in a network). The
// search floats over the whole field. Choosing an athlete flies the view through the field to their
// own star, which grows into the star at the middle of their network. While a network is shown,
// the field stays behind it as a far-off layer that moves and zooms less than the network does.
// The field is drawn with WebGL, one point per star, so the flight stays smooth with all 34,000 or so
// on screen; the star being flown to is drawn over it on a 2D canvas. Without WebGL everything is
// drawn on that 2D canvas, which is slower while the whole field is in view.
window.H2HField = (() => {
  "use strict";

  const AREA_PER_STAR = 36;    // px² of screen per star in the overview: on a desktop the whole field fits
  const ARRIVAL_SPACING = 75;  // neighbouring stars are about this far apart (px) when a flight arrives
  const FLIGHT_MS = 2000;      // the flight to an athlete's star
  const SETTLE_MS = 450;       // a flight that arrived before the network did, moving to where the network puts it
  const BLEND_MS = 300;        // a flight turning toward the network's place once that is known
  const OVERVIEW_MS = 1400;    // back out to the whole field for a new search
  const GROW = 0.3;            // stars grow as zoom^GROW, so they stay points as they spread apart
  const MAX_R = 9;             // and no larger than this (px, to the tips)
  const DRIFT = 0.35;          // behind a network the field pans this fraction as far as the network does
  const DRIFT_ZOOM = 0.35;     // and zooms as (the network's zoom)^DRIFT_ZOOM
  const DIM = 0.7;             // the field's brightness behind a network
  // The template's four rows of notch depth (inner points at this fraction of a plain polygon's
  // corners) and its 4 to 11 points. A network's stars skip the spikiest row, to fit a name.
  const DEPTHS = [0.5, 0.68, 0.78, 0.9];
  const SHAPES = [];
  for (let points = 4; points <= 11; points++) {
    for (const depth of DEPTHS) SHAPES.push({ points, q: depth * Math.cos(Math.PI / points) });
  }
  const rgba = (hex, a) => `rgba(${parseInt(hex.slice(1, 3), 16)}, ${parseInt(hex.slice(3, 5), 16)}, ${parseInt(hex.slice(5, 7), 16)}, ${a})`;
  const TIERS = ["white", "blue", "gold"];     // drawn in this order, so the brighter stars are on top
  // Tip radius (px) in the overview and brightness, each spread at random between the two values.
  const LOOK = [
    { r: [0.6, 1.6], a: [0.45, 1] },
    { r: [1.9, 2.8], a: [0.8, 1] },
    { r: [3.2, 4.4], a: [1, 1] },
  ];
  // The network's star gradients (h2h_network.html): the halo and the body, as [offset, colour, opacity].
  const HALO = {
    white: [[0, "#ffffff", 0.9], [0.45, "#dde4f0", 0.5], [0.75, "#dde4f0", 0.18], [1, "#dde4f0", 0]],
    blue: [[0, "#dbe8ff", 0.9], [0.45, "#6f9dff", 0.5], [0.75, "#6f9dff", 0.18], [1, "#6f9dff", 0]],
    gold: [[0, "#fff0c8", 0.9], [0.45, "#ffd27a", 0.5], [0.75, "#ffd27a", 0.18], [1, "#ffd27a", 0]],
  };
  const CORE = {
    white: [[0, "#ffffff", 1], [0.68, "#f4f6fa", 1], [1, "#c8d0dd", 1]],
    blue: [[0, "#f6f9ff", 1], [0.68, "#d3e2ff", 1], [1, "#86aeff", 1]],
    gold: [[0, "#fffdf6", 1], [0.68, "#fff0cc", 1], [1, "#ffcf6e", 1]],
  };
  // Stars too small on screen to show their outline (under DOT_R px to the tips) are dots of these
  // colours. Their brightness is rounded to one of LEVELS steps, so that without WebGL the dots of
  // each colour and step can be drawn together.
  const DOT = ["#eef1f7", "#b4cbff", "#ffe2a0"];
  const DOT_R = 1.8, LEVELS = 6, LOW = 0.4;
  const level = (a) => Math.round(((Math.max(LOW, a) - LOW) / (1 - LOW)) * (LEVELS - 1));
  const levelAlpha = (k) => LOW + ((1 - LOW) * k) / (LEVELS - 1);
  const DOT_STYLE = DOT.map((hex) => Array.from({ length: LEVELS }, (_, k) => rgba(hex, levelAlpha(k).toFixed(3))));
  const SPRITE = 64, REACH = 1.45;                  // pre-drawn stars, and how far the halo reaches in tip radii

  // ---- WebGL: every star is a point, a dot or a picture of its outline from an atlas ------------
  const ATLAS_COLS = 16, ATLAS_ROWS = 8, ATLAS_REACH = 1.6;   // cells of SPRITE px; the star's tips at 1/ATLAS_REACH of the half cell
  const VERTEX = `
    attribute vec2 aPos;
    attribute vec4 aLook;                     // tip radius, brightness, atlas cell, star number
    uniform vec3 uCam;                        // field point at the middle of the screen, and the zoom
    uniform vec2 uView, uWorld;
    uniform float uDpr, uGrow, uDim, uHidden, uSkip;
    uniform vec3 uDot[3];
    varying vec4 vColor;
    varying vec2 vCell;
    varying float vDot;
    void main() {
      // The field repeats in every direction; each star is drawn at its copy nearest the view.
      vec2 q = aPos - uWorld * floor((aPos - uCam.xy) / uWorld + 0.5);
      vec2 p = uView * 0.5 + (q - uCam.xy) * uCam.z;
      float r = min(${MAX_R.toFixed(1)}, aLook.x * uGrow), a = aLook.y * uDim, tier = mod(aLook.z, 3.0);
      vCell = vec2(mod(aLook.z, ${ATLAS_COLS}.0), floor(aLook.z / ${ATLAS_COLS}.0));
      if (r < ${DOT_R.toFixed(1)}) {
        float d = 2.0 * r * uDpr;             // the dot's width in device pixels
        gl_PointSize = max(1.0, d);
        a *= min(1.0, d * d);                 // narrower than a pixel: as bright as its area
        vDot = 1.0;
      } else {
        gl_PointSize = 2.0 * r * ${ATLAS_REACH.toFixed(1)} * uDpr;
        vDot = 0.0;
      }
      vColor = vec4(tier < 0.5 ? uDot[0] : tier < 1.5 ? uDot[1] : uDot[2], 1.0) * a;
      bool gone = aLook.w == uHidden || aLook.w == uSkip;
      gl_Position = gone ? vec4(2.0, 2.0, 2.0, 1.0) : vec4(p.x / uView.x * 2.0 - 1.0, 1.0 - p.y / uView.y * 2.0, 0.0, 1.0);
    }`;
  const FRAGMENT = `
    precision mediump float;
    uniform sampler2D uAtlas;
    varying vec4 vColor;
    varying vec2 vCell;
    varying float vDot;
    void main() {
      if (vDot > 0.5) { gl_FragColor = vColor; return; }
      gl_FragColor = texture2D(uAtlas, (vCell + gl_PointCoord) / vec2(${ATLAS_COLS}.0, ${ATLAS_ROWS}.0)) * vColor.a;
    }`;

  // A WebGL painter for the field, or null when WebGL is not available.
  function webgl(canvas) {
    const gl = canvas.getContext("webgl", { alpha: false, antialias: false, premultipliedAlpha: true });
    if (!gl) return null;
    const shader = (type, source) => {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, source);
      gl.compileShader(sh);
      return gl.getShaderParameter(sh, gl.COMPILE_STATUS) ? sh : null;
    };
    const vs = shader(gl.VERTEX_SHADER, VERTEX), fs = shader(gl.FRAGMENT_SHADER, FRAGMENT);
    if (!vs || !fs) return null;
    const prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return null;
    gl.useProgram(prog);
    const at = (name) => gl.getUniformLocation(prog, name);
    const u = { cam: at("uCam"), view: at("uView"), world: at("uWorld"), dpr: at("uDpr"), grow: at("uGrow"), dim: at("uDim"),
      hidden: at("uHidden"), skip: at("uSkip") };
    gl.uniform3fv(at("uDot[0]"), DOT.flatMap((hex) => [1, 3, 5].map((k) => parseInt(hex.slice(k, k + 2), 16) / 255)));
    const aPos = gl.getAttribLocation(prog, "aPos"), aLook = gl.getAttribLocation(prog, "aLook");
    const buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.enableVertexAttribArray(aPos);
    gl.enableVertexAttribArray(aLook);
    gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 24, 0);
    gl.vertexAttribPointer(aLook, 4, gl.FLOAT, false, 24, 8);
    // Every outline in every colour, drawn once into a texture.
    const atlas = document.createElement("canvas");
    atlas.width = ATLAS_COLS * SPRITE;
    atlas.height = ATLAS_ROWS * SPRITE;
    const g = atlas.getContext("2d");
    for (let shape = 0; shape < SHAPES.length; shape++) {
      for (let tier = 0; tier < 3; tier++) {
        const cell = shape * 3 + tier, x = (cell % ATLAS_COLS) * SPRITE + SPRITE / 2, y = Math.floor(cell / ATLAS_COLS) * SPRITE + SPRITE / 2;
        drawStar(g, x, y, SPRITE / 2 / ATLAS_REACH, SHAPES[shape], TIERS[tier]);
      }
    }
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, atlas);
    gl.generateMipmap(gl.TEXTURE_2D);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.uniform1i(at("uAtlas"), 0);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.clearColor(0, 0, 0, 1);
    let count = 0;
    return {
      lost: () => gl.isContextLost(),
      // The stars' places and looks, sent again whenever the field is laid out.
      upload(X, Y, R, A, S, T, n) {
        const data = new Float32Array(n * 6);
        for (let i = 0; i < n; i++) data.set([X[i], Y[i], R[i], A[i], S[i] * 3 + T[i], i], i * 6);
        gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
        gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
        count = n;
      },
      paint(cam, w, h, world, dpr, dim, hidden, skip) {
        gl.viewport(0, 0, canvas.width, canvas.height);
        gl.clear(gl.COLOR_BUFFER_BIT);
        if (!count) return;
        gl.uniform3f(u.cam, cam.x, cam.y, cam.s);
        gl.uniform2f(u.view, w, h);
        gl.uniform2f(u.world, world.w, world.h);
        gl.uniform1f(u.dpr, dpr);
        gl.uniform1f(u.grow, Math.pow(cam.s, GROW));
        gl.uniform1f(u.dim, dim);
        gl.uniform1f(u.hidden, hidden);
        gl.uniform1f(u.skip, skip);
        gl.drawArrays(gl.POINTS, 0, count);
      },
    };
  }

  const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  const smooth = (t) => t * t * (3 - 2 * t);

  // A small seeded generator, so each athlete's star is in the same place on every visit.
  function random(seed) {
    let t = seed >>> 0;
    return () => {
      t = (t + 0x6d2b79f5) >>> 0;
      let r = Math.imul(t ^ (t >>> 15), 1 | t);
      r ^= r + Math.imul(r ^ (r >>> 7), 61 | r);
      return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
    };
  }

  function outline(g, x, y, r, shape) {
    g.beginPath();
    for (let k = 0; k < 2 * shape.points; k++) {
      const a = -Math.PI / 2 + (k * Math.PI) / shape.points, d = k % 2 ? r * shape.q : r;
      if (k) g.lineTo(x + d * Math.cos(a), y + d * Math.sin(a));
      else g.moveTo(x + d * Math.cos(a), y + d * Math.sin(a));
    }
    g.closePath();
  }

  function gradient(g, x, y, r, stops) {
    const grad = g.createRadialGradient(x, y, 0, x, y, r);
    for (const [at, hex, a] of stops) grad.addColorStop(at, rgba(hex, a));
    return grad;
  }

  // A star as the network draws one: two fading halos (1.4× and 1.12× the outline) and the body.
  // `r` is the radius to the tips; `stroke` an optional white edge, as round the network's centre star.
  function drawStar(g, x, y, r, shape, tier, stroke = 0) {
    const alpha = g.globalAlpha;
    for (const [scale, opacity] of [[1.4, 0.4], [1.12, 0.85]]) {
      outline(g, x, y, r * scale, shape);
      g.globalAlpha = alpha * opacity;
      g.fillStyle = gradient(g, x, y, r * scale, HALO[tier]);
      g.fill();
    }
    g.globalAlpha = alpha;
    outline(g, x, y, r, shape);
    g.fillStyle = gradient(g, x, y, r, CORE[tier]);
    g.fill();
    if (stroke > 0) {
      g.lineWidth = stroke;
      g.lineJoin = "round";
      g.strokeStyle = "#ffffff";
      g.stroke();
    }
  }

  function create(canvas, { url, reduceMotion = false }) {
    // The 2D canvas over the field, for the star being flown to (and for the whole field without WebGL).
    const overlay = document.createElement("canvas");
    overlay.className = canvas.className;
    overlay.setAttribute("aria-hidden", "true");
    canvas.after(overlay);
    const ctx = overlay.getContext("2d");
    let gl = webgl(canvas);
    let n = 0;
    let U, V, X, Y, R, A, S, T;   // per star: place in the unit square and in the field, radius, brightness, shape, colour
    let groups = [];              // runs of stars of one colour and brightness step: { start, end, style }
    const index = new Map();      // athleteId -> star
    let W = 0, H = 0;             // the field's size, in px at the overview's zoom
    let cam = { x: 0, y: 0, s: 1 };   // field point at the middle of the screen, and the zoom
    let dim = 1;
    let mode = "overview";        // overview, flight, landed or follow (behind a network)
    let tween = null;             // the camera heading back to the overview
    let flight = null;            // the flight to an athlete's star
    let target = null;            // that star while it is flown to: { i, shape, x, y, r, stroke } on screen
    let hidden = -1;              // the star of the athlete whose network is shown (the network draws it)
    let anchor = null;            // { field, net }: the two cameras when the field started following the network
    let frame = 0;
    const sprites = new Map();

    // The canvas's size, read only on resize: reading it every frame would force the page's layout.
    let size = { w: canvas.clientWidth, h: canvas.clientHeight };
    const view = () => size;
    const overviewCamera = () => ({ x: W / 2, y: H / 2, s: 1 });
    const spacing = () => Math.sqrt((W * H) / Math.max(1, n));

    const ready = fetch(url)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(r.statusText))))
      .then((d) => { build(d); return true; })
      .catch(() => false);

    function build(d) {
      const stars = [];
      let id = 0;
      d.ids.forEach((gap, k) => {
        id += gap;
        stars.push({ id, tier: Math.max(0, "wbg".indexOf(d.tiers[k])) });
      });
      n = stars.length;
      U = new Float32Array(n); V = new Float32Array(n); X = new Float32Array(n); Y = new Float32Array(n);
      R = new Float32Array(n); A = new Float32Array(n); S = new Uint8Array(n); T = new Uint8Array(n);
      // A band of denser stars crosses the field, like the Milky Way; the rest are scattered evenly.
      const along = [1.1, -0.45], len = Math.hypot(...along), across = [-along[1] / len, along[0] / len];
      for (const star of stars) {
        const rand = random(Math.imul(star.id, 0x85ebca6b) ^ 0x2545f491);
        let u = rand(), v = rand();
        if (rand() < 0.3) {
          const t = rand(), off = 0.07 * Math.sqrt(-2 * Math.log(1 - rand())) * Math.cos(2 * Math.PI * rand());
          const bu = -0.05 + along[0] * t + across[0] * off, bv = 0.75 + along[1] * t + across[1] * off;
          if (bu >= 0 && bu <= 1 && bv >= 0 && bv <= 1) { u = bu; v = bv; }
        }
        const look = LOOK[star.tier];
        Object.assign(star, { u, v, r: look.r[0] + rand() * (look.r[1] - look.r[0]), shape: Math.floor(rand() * SHAPES.length) });
        star.level = level(look.a[0] + rand() * (look.a[1] - look.a[0]));
      }
      // By colour (white first, so the brighter colours are drawn over it), then brightness step.
      stars.sort((a, b) => a.tier - b.tier || a.level - b.level);
      groups = [];
      stars.forEach((star, i) => {
        U[i] = star.u; V[i] = star.v; R[i] = star.r; A[i] = levelAlpha(star.level); S[i] = star.shape; T[i] = star.tier;
        index.set(star.id, i);
        const last = groups[groups.length - 1];
        if (last && last.tier === star.tier && last.level === star.level) last.end = i + 1;
        else groups.push({ start: i, end: i + 1, tier: star.tier, level: star.level, style: DOT_STYLE[star.tier][star.level] });
      });
      place();
      if (mode === "overview" && !tween) cam = overviewCamera();
      requestDraw();
    }

    // The field has the screen's shape and at least AREA_PER_STAR of it per star, so on a small
    // screen the overview shows part of it.
    function place() {
      const { w, h } = view();
      if (!w || !h) return;
      const area = Math.max(w * h, n * AREA_PER_STAR);
      W = Math.sqrt((area * w) / h);
      H = area / W;
      for (let i = 0; i < n; i++) { X[i] = U[i] * W; Y[i] = V[i] * H; }
      if (gl) gl.upload(X, Y, R, A, S, T, n);
    }

    function sprite(shape, tier) {
      const key = shape * 3 + tier;
      let c = sprites.get(key);
      if (!c) {
        c = document.createElement("canvas");
        c.width = c.height = SPRITE;
        drawStar(c.getContext("2d"), SPRITE / 2, SPRITE / 2, SPRITE / 2 / REACH, SHAPES[shape], TIERS[tier]);
        sprites.set(key, c);
      }
      return c;
    }

    function requestDraw() {
      if (!frame) frame = requestAnimationFrame(render);
    }

    function render(now) {
      frame = 0;
      let more = false;
      if (tween) more = stepTween(now);
      if (flight) more = stepFlight(now) || more;
      paint();
      if (more) requestDraw();
    }

    function paint() {
      const dpr = window.devicePixelRatio || 1, { w, h } = view();
      const cw = Math.round(w * dpr), ch = Math.round(h * dpr);
      for (const c of [canvas, overlay]) if (c.width !== cw || c.height !== ch) { c.width = cw; c.height = ch; }
      if (gl && gl.lost()) gl = null;          // the GPU was reset: carry on in 2D
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.globalAlpha = 1;
      if (gl) {
        gl.paint(cam, w, h, { w: W, h: H }, dpr, dim, hidden, target ? target.i : -1);
        ctx.clearRect(0, 0, w, h);
      } else {
        ctx.fillStyle = "#000000";
        ctx.fillRect(0, 0, w, h);
        paint2d(w, h);
      }
      if (target) drawStar(ctx, target.x, target.y, target.r, target.shape, TIERS[T[target.i]], target.stroke);
    }

    function paint2d(w, h) {
      if (!n) return;
      const s = cam.s, grow = Math.pow(s, GROW), ox = w / 2 - cam.x * s, oy = h / 2 - cam.y * s;
      const skip = target ? target.i : -1, shaped = [];
      // The dots first, a colour and brightness step at a time, so the browser can draw each run of
      // squares together; stars large enough to show their outline are kept for afterwards.
      ctx.globalAlpha = dim;
      for (const group of groups) {
        ctx.fillStyle = group.style;
        for (let i = group.start; i < group.end; i++) {
          if (i === hidden || i === skip) continue;
          // The field repeats; each star at its copy nearest the view, as in the WebGL drawing.
          const x = ox + (X[i] - W * Math.round((X[i] - cam.x) / W)) * s, y = oy + (Y[i] - H * Math.round((Y[i] - cam.y) / H)) * s;
          if (x < -20 || y < -20 || x > w + 20 || y > h + 20) continue;
          const r = Math.min(MAX_R, R[i] * grow);
          if (r < DOT_R) ctx.fillRect(x - r, y - r, 2 * r, 2 * r);
          else shaped.push(i, x, y, r);
        }
      }
      for (let k = 0; k < shaped.length; k += 4) {
        const i = shaped[k], half = shaped[k + 3] * REACH;
        ctx.globalAlpha = A[i] * dim;
        ctx.drawImage(sprite(S[i], T[i]), shaped[k + 1] - half, shaped[k + 2] - half, 2 * half, 2 * half);
      }
      ctx.globalAlpha = 1;
    }

    // ---- the flight to an athlete's star ---------------------------------------------------
    // Flies to the star of athlete `id`, drawn with `shape` (the outline of their star in the
    // network) and heading for `guess` ({ x, y, r, stroke } on screen) until land() gives the
    // place and size of the star at the middle of their network. land() resolves true when the
    // star is there, or false if the flight was called off or the field could not be loaded.
    function flyTo(id, shape, guess) {
      cancel();
      const f = flight = { id, shape, guess, at: null, landedAt: 0, held: false, from: null };
      f.result = new Promise((resolve) => { f.resolve = resolve; });
      ready.then((ok) => {
        if (flight !== f) return;
        if (!ok) { flight = null; f.resolve(false); return; }
        begin(f, FLIGHT_MS, true);
      });
      return {
        land(at) {
          if (flight === f && !f.at) {
            f.at = at;
            f.landedAt = performance.now();
            if (f.held) begin(f, SETTLE_MS, false);
          }
          return f.result;
        },
      };
    }

    function begin(f, ms, first) {
      const { w, h } = view();
      tween = null;
      anchor = null;
      mode = "flight";
      if (first) {
        hidden = -1;
        // Every athlete with a network has a star; should one be missing, the nearest star stands in.
        let i = index.get(f.id);
        if (i === undefined) {
          let best = Infinity;
          for (let k = 0; k < n; k++) {
            const d = Math.hypot(X[k] - cam.x, Y[k] - cam.y);
            if (d < best) { best = d; i = k; }
          }
        }
        f.i = i;
        target = { i, shape: f.shape, x: 0, y: 0, r: Math.min(MAX_R, R[i] * Math.pow(cam.s, GROW)), stroke: 0 };
      }
      // The star's copy nearest the view (the field repeats), so the flight never goes the long way round.
      f.x = X[f.i] - W * Math.round((X[f.i] - cam.x) / W);
      f.y = Y[f.i] - H * Math.round((Y[f.i] - cam.y) / H);
      const px = w / 2 + (f.x - cam.x) * cam.s, py = h / 2 + (f.y - cam.y) * cam.s;
      const goal = f.at || f.guess;
      f.from = { px, py, s: cam.s, r: target.r, stroke: target.stroke, dim };
      f.sEnd = first ? ARRIVAL_SPACING / spacing() : cam.s;
      // A star far off screen (on a small screen, or from another network) is reached by pulling
      // back on the way, rather than streaking across the whole field.
      f.dip = first ? Math.max(0, Math.log(Math.hypot(px - goal.x, py - goal.y) / Math.max(w, h))) : 0;
      f.grow = first ? 3 : 1;      // on the first flight the star swells mostly at the end, as it is reached
      f.start = performance.now();
      f.ms = reduceMotion ? 0 : ms;
      f.held = false;
      target.x = px;
      target.y = py;
      requestDraw();
    }

    // Where the flight is heading now: the guess, turning toward the network's place once known.
    function goalOf(f, now) {
      if (!f.at) return f.guess;
      const b = smooth(Math.min(1, Math.max(0, (now - f.landedAt) / BLEND_MS)));
      const g = f.guess, a = f.at;
      return { x: g.x + (a.x - g.x) * b, y: g.y + (a.y - g.y) * b, r: g.r * Math.pow(a.r / g.r, b), stroke: g.stroke + (a.stroke - g.stroke) * b };
    }

    function stepFlight(now) {
      const f = flight;
      if (!f.from || f.held) return false;
      const { w, h } = view();
      const t = f.ms > 0 ? Math.min(1, (now - f.start) / f.ms) : 1, k = ease(t), kr = Math.pow(k, f.grow);
      const goal = goalOf(f, now);
      const s = f.from.s * Math.pow(f.sEnd / f.from.s, k) * Math.exp(-f.dip * Math.sin(Math.PI * k));
      const px = f.from.px + (goal.x - f.from.px) * k, py = f.from.py + (goal.y - f.from.py) * k;
      cam = { x: f.x - (px - w / 2) / s, y: f.y - (py - h / 2) / s, s };
      dim = f.from.dim + (DIM - f.from.dim) * k;
      Object.assign(target, { x: px, y: py, r: f.from.r * Math.pow(goal.r / f.from.r, kr), stroke: f.from.stroke + (goal.stroke - f.from.stroke) * kr });
      if (t < 1) return true;
      if (!f.at) { f.held = true; return false; }          // there before the network: wait for it
      if (now - f.landedAt < BLEND_MS) return true;          // still turning toward its place
      flight = null;
      mode = "landed";
      f.resolve(true);
      return false;
    }

    function cancel() {
      if (flight) {
        const f = flight;
        flight = null;
        f.resolve(false);
      }
      target = null;
    }

    // ---- behind a network ------------------------------------------------------------------
    // The field follows the network's camera `net`, as a layer further away, once anchored to it.
    function follow(net) {
      if (mode !== "follow" || !anchor) return;
      const { field, net: at } = anchor;
      const s = field.s * Math.pow(net.s / at.s, DRIFT_ZOOM);
      // How far (px) the network's view has moved, by the point that was in the middle of the screen.
      const dx = (at.x - net.x) * net.s, dy = (at.y - net.y) * net.s;
      cam = { x: field.x - (dx * DRIFT) / s, y: field.y - (dy * DRIFT) / s, s };
      requestDraw();
    }

    // Starts following the network's camera `net` from where the field is now: once a flight has
    // landed, and again whenever the network's camera is replaced (another athlete's network).
    function anchorTo(net) {
      if (mode !== "landed" && mode !== "follow") return;
      mode = "follow";
      anchor = { field: { ...cam }, net: { ...net } };
    }

    // The network's own centre star is showing: stop drawing the athlete's star in the field.
    function release() {
      if (!target) return;
      hidden = target.i;
      target = null;
      requestDraw();
    }

    function hide(id) {
      const i = index.get(id);
      hidden = i === undefined ? -1 : i;
      requestDraw();
    }

    // Back out to the whole field, for a new search.
    function overview() {
      cancel();
      hidden = -1;
      anchor = null;
      mode = "overview";
      // The field repeats, so the copy of the view nearest the overview is just as good a start.
      const from = { x: cam.x - W * Math.round((cam.x - W / 2) / W), y: cam.y - H * Math.round((cam.y - H / 2) / H), s: cam.s };
      tween = { from, to: overviewCamera(), dim, start: performance.now(), ms: reduceMotion ? 0 : OVERVIEW_MS };
      requestDraw();
    }

    function stepTween(now) {
      const q = tween, t = q.ms > 0 ? Math.min(1, (now - q.start) / q.ms) : 1, k = ease(t);
      cam = { x: q.from.x + (q.to.x - q.from.x) * k, y: q.from.y + (q.to.y - q.from.y) * k, s: q.from.s * Math.pow(q.to.s / q.from.s, k) };
      dim = q.dim + (1 - q.dim) * k;
      if (t < 1) return true;
      tween = null;
      place();                   // the screen may have changed shape while the field was zoomed in
      cam = overviewCamera();
      return false;
    }

    window.addEventListener("resize", () => {
      size = { w: canvas.clientWidth, h: canvas.clientHeight };
      if (mode === "overview" && !tween && n) { place(); cam = overviewCamera(); }
      requestDraw();
    });
    requestDraw();

    return { ready, flyTo, follow, anchor: anchorTo, release, hide, overview };
  }

  return { create };
})();
