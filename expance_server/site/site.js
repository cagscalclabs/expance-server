// ExpanCE site. The page is a stack of scenes in a fixed stage; the scroll
// position drives a timeline instead of moving the page:
//   read scene 0 (a tall scene slides up) -> warp 0->1 -> read scene 1 -> ...
// A warp plays as a short film once the reader scrolls into it: the outgoing
// scene is pulled into the black hole, stretched thin, and laid down into the
// accretion disk; then sparks of light leave the disk and gather into the
// next scene.
// No libraries, no network calls.
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const clamp = (x, a, b) => x < a ? a : x > b ? b : x;
  const ss = (a, b, x) => { const t = clamp((x - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };
  const lerp = (a, b, t) => a + (b - a) * t;
  const rnd = i => { const x = Math.sin(i * 12.9898 + 78.233) * 43758.5453; return x - Math.floor(x); };
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const root = document.documentElement.style;

  const header = document.querySelector('.topbar'), stage = document.querySelector('.stage'),
        scroller = $('scroller'), glow = $('bh-glow'), win = $('sky-window'), surge = $('surge'),
        canvas = $('sparks'), ctx = canvas.getContext('2d');
  const scenes = [...stage.children].filter(e => e.classList.contains('scene')).map(el => ({ el }));

  // Where the black hole is on screen; must match the .universe backdrop CSS
  // (wide image `cover` at 74% 30%; tall image full width from the top).
  // r: the shadow's radius (2.6 r_s; 1 r_s = 1.5% of the image's short side).
  function holeAt() {
    const w = innerWidth, h = innerHeight;
    return w / h <= .8 ? { x: .7 * w, y: .3867 * w, r: 2.6 * .015 * w, tall: true }
                       : { x: .74 * w, y: .3 * h, r: 2.6 * .015 * 1620 * Math.max(w / 2880, h / 1620), tall: false };
  }
  // The disk as tools/sky.html renders it: in the hole's equatorial plane,
  // seen 7 degrees above it, so on screen an ellipse 0.12 as tall as wide,
  // its near side below the hole. It turns so that its left side comes toward
  // us (the brighter side): increasing phi.
  const INC = Math.sin(7 * Math.PI / 180);
  const rs = () => hole.r / 2.6;                                   // px per Schwarzschild radius
  const diskX = (R, phi) => hole.x + R * Math.cos(phi);
  const diskY = (R, phi) => hole.y + R * INC * Math.sin(phi);
  const spin = R => 2.6 * Math.pow(4.5 * rs() / R, 1.5);           // radians a warp, Kepler-ish

  // ---- split every scene into pieces: words, plus elements that fly whole
  const INLINE = 'em, dt, .specs a, .copy';        // made inline-block
  const BLOCK = '.btn, .hero-frame, .reel-item, .tick, .tick-sep, .diagram';
  const ATOM = INLINE + ',' + BLOCK;
  let uid = 0;
  for (const s of scenes) {
    const walk = document.createTreeWalker(s.el, NodeFilter.SHOW_TEXT), texts = [];
    while (walk.nextNode()) texts.push(walk.currentNode);
    for (const t of texts) {
      if (!t.data.trim() || t.parentElement.closest(ATOM) || t.parentElement.closest('svg')) continue;
      const frag = document.createDocumentFragment();
      for (const part of t.data.split(/(\s+)/)) {
        if (!part) continue;
        if (/^\s+$/.test(part)) { frag.append(part); continue; }
        const w = document.createElement('span'); w.className = 'w'; w.textContent = part; frag.append(w);
      }
      t.replaceWith(frag);
    }
    // outermost atoms only: a button inside the CTA panel flies with the panel
    for (const e of s.el.querySelectorAll(ATOM)) {
      if (e.parentElement.closest(ATOM)) continue;
      e.classList.add(e.matches(INLINE) ? 'w' : 'wp');
    }
    s.pieces = [...s.el.querySelectorAll('.w, .wp')].map(el => ({ el, id: uid++ }));
  }

  // ---- layout: scene offsets, piece positions, the timeline
  let hole = holeAt(), hh = 0, avail = 0, segs = [], total = 0, dpr = 1;
  function layout() {
    // where the reader is, as (segment, fraction), so a re-layout keeps them there
    const at = segs.findIndex(g => scrollY < g.start + g.len), here = segs.length
      ? { i: at < 0 ? segs.length - 1 : at, f: at < 0 ? 1 : (scrollY - segs[at].start) / segs[at].len } : null;
    hh = header.offsetHeight; const vh = innerHeight; avail = vh - hh;
    hole = holeAt();
    root.setProperty('--hh', hh + 'px'); root.setProperty('--avail', avail + 'px');
    root.setProperty('--bxp', hole.x + 'px'); root.setProperty('--byp', hole.y + 'px');
    root.setProperty('--bhr', hole.r.toFixed(1) + 'px');
    dpr = Math.min(2, devicePixelRatio || 1);
    canvas.width = Math.round(innerWidth * dpr); canvas.height = Math.round(vh * dpr); inked = true;
    for (const s of scenes) {
      s.el.style.transform = ''; s.dirty = true; clear(s);
      s.h = s.el.offsetHeight;
      const extra = s.h - avail;
      if (extra > 0) { s.y0 = 0; s.y1 = -extra; }                 // too tall: slides up while read
      else s.y0 = s.y1 = (!hole.tall && s.el.dataset.align === 'center') ? Math.round(-extra / 2) : 0;
      const sr = s.el.getBoundingClientRect();
      for (const k of s.pieces) {
        const r = k.el.getBoundingClientRect(), t = getComputedStyle(k.el).transform;
        k.base = t && t !== 'none' ? ' ' + t : '';                 // keep e.g. the feed's 3D tilt
        k.rx = r.left - sr.left + r.width / 2; k.ry = r.top - sr.top + r.height / 2;
        k.w = r.width; k.h = r.height;
        k.big = clamp((Math.max(r.width, r.height) - 80) / 320, 0, 1);
        k.R = rs() * (3.3 + 3.4 * rnd(k.id));                     // where in the disk it ends up
      }
      // falling: nearest the hole goes first; emerging: nearest the hole forms first
      const dist = (k, off) => Math.hypot(k.rx - hole.x, hh + off + k.ry - hole.y);
      const far = (off) => Math.max(1, ...s.pieces.map(k => dist(k, off)));
      const fo = far(s.y1), fi = far(s.y0);
      for (const k of s.pieces) { k.dOut = .38 * dist(k, s.y1) / fo; k.dIn = .4 * dist(k, s.y0) / fi; }
      sparksFor(s);
    }
    const warp = Math.round(vh * .5), dwell = Math.round(vh * .12);
    segs = []; let t = 0;
    scenes.forEach((s, i) => {
      const len = (s.y0 - s.y1) + dwell;
      segs.push({ warp: false, i, start: t, len }); t += len;
      if (i < scenes.length - 1) { segs.push({ warp: true, i, start: t, len: warp }); t += warp; }
    });
    total = t;
    scroller.style.height = (total + avail) + 'px';               // header + scroller - viewport = total
    lastY = -1;
    if (play) {
      const g = segs.find(g => g.warp && g.i === play.g.i);
      if (g) { play.g = g; play.y = play.to > play.p0 ? g.start + g.len : g.start - 1; }
      pin(play.y);
    } else {
      if (here && segs[here.i]) pin(Math.round(segs[here.i].start + clamp(here.f, 0, 1) * segs[here.i].len));
      frame();
    }
  }

  // Sparks that build a scene: a few per word, more for panels, from random
  // places in the disk (mostly its bright, approaching left side).
  const SPARK_MAX = 2200;
  function sparksFor(s) {
    const want = k => k.el.classList.contains('wp') ? clamp(Math.round(k.w * k.h / 700), 10, 320)
                                                    : clamp(Math.round(k.w / 9), 3, 9);
    const n = s.pieces.reduce((a, k) => a + want(k), 0), f = Math.min(1, SPARK_MAX / n);
    s.sparks = [];
    for (const k of s.pieces) {
      const m = Math.max(1, Math.round(want(k) * f));
      for (let j = 0; j < m; j++) {
        const seed = k.id * 31 + j * 7, u = i => rnd(seed + i * 101);
        const left = u(1) < .7;
        s.sparks.push({
          k, R: rs() * (3.1 + 4 * u(2)),
          phi: left ? Math.PI + (u(3) - .5) * 2.2 : u(3) * Math.PI * 2,
          launch: k.dIn + .22 * u(4), fly: .24 + .12 * u(5),
          kick: 50 + 110 * u(6), carry: 30 + 70 * u(7),
          ex: (u(8) - .5) * k.w * .9, ey: (u(9) - .5) * k.h * .75, size: .8 + .9 * u(10),
        });
      }
    }
  }

  function clear(s) {
    for (const k of s.pieces) { k.el.style.transform = ''; k.el.style.opacity = ''; }
    s.el.style.removeProperty('--hf');
  }

  // ---- falling: q = 0 (in place) .. 1 (gone into the disk)
  // The piece spirals in toward its place in the disk while it stretches
  // along its path and thins across it; near the end it lies along the disk,
  // turning with it, and fades out as its light joins the disk's (drawn on
  // the canvas, see streaks()).
  function fall(k, s, q) {
    const st = k.el.style;
    if (q <= 0) { if (st.transform || st.opacity) { st.transform = ''; st.opacity = ''; } return; }
    if (reduce.matches) { st.transform = ''; st.opacity = String(1 - q); return; }
    const cx = k.rx, cy = hh + s.off + k.ry, dx = cx - hole.x, dy = cy - hole.y,
          r0 = Math.hypot(dx, dy), a0 = Math.atan2(dy, dx),
          phi0 = Math.atan2(Math.sin(a0), INC * Math.cos(a0)),     // the disk point in its direction
          phi = phi0 + spin(k.R) * Math.pow(ss(.15, 1, q), 1.4),
          tx = diskX(k.R, phi), ty = diskY(k.R, phi);
    let at = Math.atan2(ty - hole.y, tx - hole.x);                  // unwrap: wind the way the disk turns
    at += 2 * Math.PI * Math.round((a0 + (phi - phi0) - at) / (2 * Math.PI));
    const e = Math.pow(ss(0, .78, q), 1.25),
          r = lerp(r0, Math.hypot(tx - hole.x, ty - hole.y), e), a = lerp(a0, at, e),
          x = hole.x + r * Math.cos(a), y = hole.y + r * Math.sin(a),
          // stretch along the fall, then along the disk
          tang = Math.atan2(INC * Math.cos(phi), -Math.sin(phi)), lie = ss(.5, .85, q),
          th = Math.atan2(lerp(Math.sin(a), Math.sin(tang), lie), lerp(Math.cos(a), Math.cos(tang), lie)),
          long = 1 + 5 * (1 - .75 * k.big) * Math.pow(ss(.05, .8, q), 1.3),
          fit = lerp(1, Math.min(1, 2.4 * k.R / (Math.max(k.w, k.h) * long)), ss(.2, .8, q)),
          sx = long * fit, sy = Math.max(.05, 1 - .93 * ss(.05, .7, q)) * Math.max(fit, .25);
    k.phi = phi; k.len = Math.max(k.w, k.h) * sx;                    // for the streak
    st.opacity = String(1 - ss(.62, .94, q));
    st.transform = `translate(${(x - cx).toFixed(1)}px,${(y - cy).toFixed(1)}px) rotate(${th.toFixed(4)}rad) ` +
                   `scale(${sx.toFixed(3)},${sy.toFixed(3)}) rotate(${(-th).toFixed(4)}rad)` + k.base;
  }

  // ---- emerging: e = 0..1 over the second half of the warp
  function emerge(k, e) {
    const st = k.el.style, v = ss(k.dIn + .3, k.dIn + .6, e);
    if (v >= 1) { if (st.transform || st.opacity) { st.transform = ''; st.opacity = ''; } return; }
    if (reduce.matches) { st.transform = ''; st.opacity = String(v); return; }
    st.opacity = String(v);
    st.transform = `scale(${(1.06 - .06 * v).toFixed(4)})` + k.base;
  }

  // ---- the canvas: streaks in the disk, sparks out of it
  let inked = false;
  function ink(a, qa, b, e) {
    if (inked) { ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, canvas.width, canvas.height); inked = false; }
    if (reduce.matches || (!a && !b)) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.globalCompositeOperation = 'lighter';
    ctx.lineCap = 'round';
    if (a) for (const k of a.pieces) {                       // matter lying down in the disk
      const q = qa(k), m = ss(.5, .9, q) * (1 - ss(.9, 1, q));
      if (m <= .01 || k.phi === undefined) continue;
      const span = clamp(k.len / k.R, .15, 1.4), r = k.R;
      ctx.strokeStyle = `rgba(255,236,214,${(.55 * m).toFixed(3)})`; ctx.lineWidth = 1.6;
      ctx.beginPath();
      for (let i = 0; i <= 10; i++) { const f = k.phi - span * (i / 10); ctx[i ? 'lineTo' : 'moveTo'](diskX(r, f), diskY(r, f)); }
      ctx.stroke();
      inked = true;
    }
    if (b && e > 0) for (const p of b.sparks) {              // light leaving the disk
      const t0 = p.launch, t1 = t0 + p.fly;
      if (e < t0 - .06 || e > t1 + .14) continue;
      const phi = p.phi + spin(p.R) * (.5 + .5 * Math.min(e, t0)),
            sxp = diskX(p.R, phi), syp = diskY(p.R, phi),
            ex = p.k.rx + p.ex, ey = hh + b.off + p.k.ry + p.ey,
            up = ey < hole.y ? -1 : 1,
            cxp = sxp - Math.sin(phi) * p.carry, cyp = syp + up * p.kick,
            at = u => { const w = 1 - u; return [w * w * sxp + 2 * w * u * cxp + u * u * ex, w * w * syp + 2 * w * u * cyp + u * u * ey]; };
      let alpha, u;
      if (e < t0) { u = 0; alpha = .9 * ss(t0 - .06, t0, e); }           // a glint in the disk
      else if (e <= t1) { u = 1 - Math.pow(1 - (e - t0) / p.fly, 2.2); alpha = 1; }
      else { u = 1; alpha = 1 - (e - t1) / .14; }                         // lands, flares, fades
      const [x, y] = at(u);
      if (u > 0 && u < 1) {
        const [px, py] = at(Math.max(0, u - .05 * (1 - u)));
        ctx.strokeStyle = `rgba(150,215,255,${(.45 * alpha * (1 - u * u)).toFixed(3)})`; ctx.lineWidth = p.size;
        ctx.beginPath(); ctx.moveTo(px, py); ctx.lineTo(x, y); ctx.stroke();
      }
      const flare = u >= 1 ? 1.8 * alpha : 1;
      ctx.fillStyle = `rgba(120,200,255,${(.22 * alpha).toFixed(3)})`;
      ctx.beginPath(); ctx.arc(x, y, p.size * 3.2 * flare, 0, 7); ctx.fill();
      ctx.fillStyle = `rgba(235,248,255,${(.95 * alpha).toFixed(3)})`;
      ctx.beginPath(); ctx.arc(x, y, p.size * .9, 0, 7); ctx.fill();
      inked = true;
    }
  }

  function place(s, off) { s.off = off; s.el.style.transform = off ? `translateY(${off}px)` : ''; }

  // ---- one frame of the timeline
  // Warp phases (p 0..1): .00-.56 the old scene falls into the disk;
  // .44-1 the new one forms from its light.
  const FALL = .56, RISE = .44;
  let shown = new Set();
  function render(seg, y, p) {
    const now = new Set();
    let flare = 0, swell = 0;
    if (!seg.warp) {
      const s = scenes[seg.i];
      place(s, s.y0 - clamp(y - seg.start, 0, s.y0 - s.y1));
      if (s.dirty) { clear(s); s.dirty = false; }
      now.add(s);
      ink(null);
    } else {
      const a = scenes[seg.i], b = scenes[seg.i + 1];
      place(a, a.y1); place(b, b.y0); a.dirty = b.dirty = true;
      const pa = clamp(p / FALL, 0, 1), e = clamp((p - RISE) / (1 - RISE), 0, 1);
      const qa = k => ss(k.dOut, k.dOut + .62, pa);
      for (const k of a.pieces) fall(k, a, qa(k));
      for (const k of b.pieces) emerge(k, e);
      a.el.style.setProperty('--hf', (1 - ss(0, .3, p)).toFixed(3));   // backgrounds and rules
      b.el.style.setProperty('--hf', ss(.75, 1, p).toFixed(3));
      ink(pa > 0 && pa < 1 ? a : null, qa, e > 0 && e < 1 ? b : null, e);
      if (pa < 1) now.add(a);
      if (e > 0) now.add(b);
      flare = reduce.matches ? 0 : .7 * Math.exp(-Math.pow((p - .5) / .06, 2));
      swell = Math.sin(Math.PI * p);
    }
    for (const s of scenes) {
      const live = now.has(s);
      if (!live && shown.has(s)) { clear(s); s.dirty = false; }
      s.el.classList.toggle('live', live);
      s.el.classList.toggle('on', live && !seg.warp);
      s.el.inert = !(live && !seg.warp);
    }
    shown = now;
    // the hole glows while it feeds and flares as it turns the matter around
    root.setProperty('--glow', (.9 * swell).toFixed(3));
    glow.style.opacity = String(.9 * swell);
    surge.style.opacity = flare.toFixed(3);
    win.classList.toggle('under', seg.warp && p > .02 && p < .98);   // phones: let pieces show over the hole
  }

  let lastY = -1, queued = false;
  function frame() {
    queued = false;
    if (play) return;
    const y = clamp(scrollY, 0, total);
    if (y === lastY) return;
    lastY = y;
    let seg = segs[segs.length - 1];
    for (const g of segs) if (y < g.start + g.len) { seg = g; break; }
    render(seg, y, seg.warp ? (y - seg.start) / seg.len : 0);
  }

  // ---- a warp plays at its own pace once entered; scrolling waits for it
  const DUR = 3400;                                          // ms for a whole warp
  // A scroll that is already moving (a smoothed wheel notch, Space/PageDown,
  // trackpad momentum) keeps going after the warp starts; it must not carry
  // the reader into the next warp. So: the scroll position is pinned to the
  // warp's end while it plays, wheel input is swallowed until the gesture
  // stops, and a jump across several warps plays only the first.
  let play = null, dir = 1, lastScroll = scrollY, settling = false, settleT = 0;
  function pin(y) {
    lastScroll = y;
    if (Math.abs(scrollY - y) > .5) scrollTo({ top: y, behavior: 'instant' });
  }
  // the first warp the scroll moved into or across, going from a to b
  function crossed(a, b) {
    if (b > a) return segs.find(g => g.warp && b > g.start && a < g.start + g.len);
    if (b < a) return [...segs].reverse().find(g => g.warp && b < g.start + g.len && a > g.start);
    return null;
  }
  function start(g, d, from) {
    const p0 = clamp((from - g.start) / g.len, 0, 1), to = d > 0 ? 1 : 0;
    const dur = (reduce.matches ? 600 : DUR) * Math.max(.15, Math.abs(to - p0));
    play = { g, p0, to, t0: performance.now(), dur, y: d > 0 ? g.start + g.len : g.start - 1 };   // -1: in the scene, not the warp's first frame
    pin(play.y);
    requestAnimationFrame(step);
  }
  function settle() { clearTimeout(settleT); settling = true; settleT = setTimeout(() => { settling = false; }, 250); }
  function step(now) {
    if (!play) return;
    pin(play.y);
    const t = clamp((now - play.t0) / play.dur, 0, 1), p = lerp(play.p0, play.to, t);
    render(play.g, 0, p);
    if (t < 1) { requestAnimationFrame(step); return; }
    play = null; lastY = -1;
    settle();
    frame();
  }
  const hold = e => {
    if (play) e.preventDefault();
    else if (settling && e.type === 'wheel') { e.preventDefault(); settle(); }   // until the gesture stops
  };
  addEventListener('wheel', hold, { passive: false });
  addEventListener('touchmove', hold, { passive: false });
  addEventListener('keydown', e => {
    if (play && /^(Space| |PageUp|PageDown|ArrowUp|ArrowDown|Home|End)$/.test(e.key === ' ' ? 'Space' : e.key)) e.preventDefault();
  });
  addEventListener('scroll', () => {
    if (play) { pin(play.y); return; }
    const from = lastScroll, y = scrollY;
    if (y !== from) dir = Math.sign(y - from);
    lastScroll = y;
    if (!window.expanceNoSnap) {                             // set by tools/cdp-shoot.mjs
      const g = crossed(from, y);
      if (g) { start(g, dir, from); return; }
    }
    if (!queued) { queued = true; requestAnimationFrame(frame); }
  }, { passive: true });
  let rz; addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(() => { reel(); layout(); }, 150); });
  document.querySelectorAll('a[href="#top"]').forEach(a => a.addEventListener('click', e => { e.preventDefault(); if (!play) { pin(0); lastY = -1; frame(); } }));

  // ---- gallery reel: images sit centred in a row. Only when they don't fit
  // does the row slide: the set is followed by one copy of itself and the
  // track moves right by one set's width, so it loops without a jump. The set
  // is wider than the row, so no image is ever on screen twice.
  const GAP = 22;
  function reel() {
    const box = $('reel'), track = $('reel-track');
    if (!box) return;
    track.querySelectorAll('.clone').forEach(c => c.remove());
    const items = [...track.children];
    const setW = items.reduce((w, e) => w + e.getBoundingClientRect().width + GAP, 0);
    const slide = items.length > 1 && setW - GAP > box.clientWidth;
    box.classList.toggle('sliding', slide);
    if (!slide) return;
    for (const o of items) {
      const c = o.cloneNode(true); c.classList.add('clone'); c.setAttribute('aria-hidden', 'true'); c.tabIndex = -1; track.append(c);
    }
    track.style.setProperty('--reel-s', (setW / 45).toFixed(1) + 's');   // ~45 px/s
  }

  // ---- copy the server address
  document.querySelectorAll('.copy').forEach(b => b.addEventListener('click', async () => {
    const hint = b.querySelector('.copy-hint');
    try { await navigator.clipboard.writeText(b.dataset.copy); hint.textContent = 'copied'; }
    catch { hint.textContent = 'select to copy'; }
    setTimeout(() => { hint.textContent = 'copy'; }, 1600);
  }));

  // ---- screenshot viewer
  const modal = $('viewer');
  document.addEventListener('click', e => {
    const s = e.target.closest('.reel-item');
    if (!s) return;
    $('viewer-img').src = s.dataset.img; $('viewer-title').textContent = s.dataset.title;
    modal.showModal();
  });
  $('viewer-close').addEventListener('click', () => modal.close());
  modal.addEventListener('click', e => { if (e.target === modal) modal.close(); });

  window.expanceTimeline = () => segs.map(g => ({ ...g }));    // for tools/cdp-shoot.mjs
  reel(); layout();
  if (document.fonts) document.fonts.ready.then(layout);
  addEventListener('load', layout);
})();
