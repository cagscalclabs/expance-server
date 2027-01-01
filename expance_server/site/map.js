// ExpanCE world map: a live chart drawn from the server's /map.json
// (server/webmap.py), fetched again every `poll` seconds. Two views:
//   system: the whole sector, distances from its star log-scaled, pilots on it;
//   local:  to scale, centred on a selected ship (or the home station),
//           with every ship and body around it.
// Chat (server/chat.py): pilots' lines from /chat.json as bubbles at their
// markers on the system chart, and the comms box posting to /chat as WEB or a /handle.
// No libraries; SVG built with DOM calls (the site's CSP allows no inline style).
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const NS = 'http://www.w3.org/2000/svg';
  const C = 299792458, AU = 149597870700;
  const FEED = '/map.json';
  const LOOK = { terran: '#5fb8ff', desert: '#e0794a', venus: '#e8d39a', barren: '#9aa3ad',
                 gas_warm: '#d9a878', gas_pale: '#e6d6a4', gas_cool: '#8fd6e8', ice: '#d8ecf7',
                 ember: '#f0b24a' };
  // a star's light, and its face
  const STAR = { red: ['#ff7a48', '#ffb08c'], orange: ['#ffb060', '#ffdcae'], yellow: ['#ffcf7a', '#fff1cc'],
                 white: ['#fff4dc', '#ffffff'], blue: ['#a8c8ff', '#e6f0ff'], 'white dwarf': ['#d6e4ff', '#ffffff'],
                 'red giant': ['#ff6a3c', '#ff9a72'], 'blue giant': ['#7fa8ff', '#c4d8ff'],
                 magnetar: ['#ba78ff', '#f0e4ff'],
                 pulsar: ['#96ecff', '#ecfcff'] };
  const starOf = b => STAR[b.look] || STAR.yellow;
  // local view half-widths, m
  const ZOOM = [2e3, 1e4, 5e4, 2.5e5, 1e6, 5e6, 2.5e7, 1e8, 5e8, 2e9, 1e10, 5e10, 2e11, 1e12, 5e12];
  const HOME_ZOOM = 8;                                   // the Earth-Moon system
  const TWEEN = 1200;                                    // ms ships glide to new positions
  const phone = matchMedia('(max-width: 750px)');

  let data = null, sector = null, prev = new Map(), t0 = 0, tweening = false;
  let sel = { kind: 'home' }, zoom = HOME_ZOOM, manualZoom = false, timer = 0, failures = 0;

  // ---------------------------------------------------------------- helpers
  const el = (tag, attrs, parent, text) => {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (text !== undefined) e.textContent = text;
    if (parent) parent.append(e);
    return e;
  };
  const html = (tag, cls, parent, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    if (parent) parent.append(e);
    return e;
  };
  const f1 = v => v.toFixed(1);
  const d2 = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
  const d3 = (a, b) => Math.hypot(a.x - b.x, a.y - b.y, (a.z || 0) - (b.z || 0));
  const num = (v, dp = 0) => v.toLocaleString('en-US', { maximumFractionDigits: dp, minimumFractionDigits: dp });
  function dist(m) {
    if (m < 1e3) return `${Math.round(m)} m`;
    if (m < 1e9) return `${num(m / 1e3, m < 1e5 ? 1 : 0)} km`;
    if (m < 1.5e11) return `${num(m / C, 1)} ls`;
    return `${num(m / AU, 2)} AU`;
  }
  function light(m) {
    const s = m / C;
    return s < 120 ? `${num(s, 1)} ls` : s < 7200 ? `${num(s / 60, 1)} light-min` : `${num(s / 3600, 1)} light-hr`;
  }
  function speed(v) {
    if (v < .5) return 'holding';
    if (v < 1e4) return `${num(v)} m/s`;
    if (v < 3e5) return `${num(v / 1e3, 1)} km/s`;
    return `${(v / C).toFixed(3)}c`;
  }
  const tier = lvl => lvl < 1 ? 't1' : lvl < 1.6 ? 't2' : lvl < 2.3 ? 't3' : 't4';
  const label = b => b.name || ({ star: 'Star', planet: 'Planet', station: 'Station', asteroids: 'Asteroids', nebula: 'Nebula',
                                   blackhole: 'Black hole' })[b.kind] || 'Body';
  // what a system turns around: its star, or a black hole where the star should be
  const central = b => b.kind === 'star' || b.kind === 'blackhole';
  // alive is null while the server's map is still pending (nothing old enough to show)
  const vexText = (alive, ships, lo, hi) =>
    `VEX ${alive == null ? ships : `${alive}/${ships}`} · ${lo === hi ? lo : `${lo}–${hi}`}x`;
  const posted = p => p.alive == null ? p.ships : p.alive;

  // where a ship is drawn: gliding from where it was to where it is
  function pos(s) {
    const p = prev.get(s.id);
    if (!p || !tweening) return s;
    let t = Math.min(1, (performance.now() - t0) / TWEEN); t = t * t * (3 - 2 * t);
    return { x: p.x + (s.x - p.x) * t, y: p.y + (s.y - p.y) * t, z: p.z + (s.z - p.z) * t };
  }

  // Labels: try a few spots around a point and take the first that is clear.
  function placer(W) {
    const boxes = [];
    // how badly a box collides: off the chart counts as fully covered
    const cost = b => (b[0] < 2 || b[1] < 2 || b[2] > W - 2 || b[3] > W - 2 ? 1e6 : 0) +
      boxes.reduce((a, o) => a + Math.max(0, Math.min(b[2], o[2]) - Math.max(b[0], o[0])) *
                                 Math.max(0, Math.min(b[3], o[3]) - Math.max(b[1], o[1])), 0);
    return {
      block(x, y, r) { boxes.push([x - r, y - r, x + r, y + r]); },
      put(g, x, y, r, lines, scale = 1) {
        lines = lines.filter(l => l && !(l.sub && phone.matches && scale > 1));
        const fs = lines.map(l => (l.size || (l.sub ? 12.5 : 15)) * scale), lh = fs.map(s => s * 1.2);
        const w = Math.max(...lines.map((l, i) => l.text.length * fs[i] * .74)), h = lh.reduce((a, b) => a + b, 0);
        const g2 = r + 6 * scale, g3 = g2 + 14 * scale;
        const spots = [['start', x + g2, y - h / 2], ['end', x - g2, y - h / 2], ['middle', x, y - g2 - h],
                       ['middle', x, y + g2], ['start', x + g2 * .8, y - g2 - h * .7], ['start', x + g2 * .8, y + g2 * .3],
                       ['end', x - g2 * .8, y - g2 - h * .7], ['end', x - g2 * .8, y + g2 * .3],
                       ['start', x + g3, y - h / 2], ['end', x - g3, y - h / 2], ['middle', x, y - g3 - h], ['middle', x, y + g3]];
        const box = ([a, lx, ty]) => {
          const left = a === 'start' ? lx : a === 'end' ? lx - w : lx - w / 2;
          return [left, ty, left + w, ty + h];
        };
        let pick = spots[0], best = Infinity;
        for (const sp of spots) { const k = cost(box(sp)); if (k < best) { best = k; pick = sp; } if (!k) break; }
        boxes.push(box(pick));
        let ty = pick[2];
        lines.forEach((l, i) => {
          ty += lh[i];
          el('text', { class: l.cls, x: f1(pick[1]), y: f1(ty - lh[i] * .22), 'text-anchor': pick[0] }, g, l.text);
        });
      },
    };
  }

  // ------------------------------------------------------------- the data
  const ships = () => data ? data.ships.filter(s => s.sx === sector.sx && s.sy === sector.sy) : [];
  const pilots = () => data ? data.ships.filter(s => s.kind === 'pilot') : [];
  function selected() {
    if (!data) return null;
    if (sel.kind === 'pilot') return data.ships.find(s => s.kind === 'pilot' && s.name === sel.name) || null;
    if (sel.kind === 'ship') return data.ships.find(s => s.id === sel.id) || null;
    return null;
  }
  const homeSector = () => data.sectors.find(s => s.home) || data.sectors[0];
  const homeStation = sec => sec.bodies.find(b => b.kind === 'station') || sec.bodies[0];
  // bodies that orbit something other than the star (moons, stations, Trojan clouds)
  function hosts(sec) {
    const star = sec.bodies.find(central) || { x: 0, y: 0, z: 0 };
    const planets = sec.bodies.filter(b => b.kind === 'planet');
    const host = new Map();
    for (const b of sec.bodies) {
      if (b === star) continue;
      // close to a planet in both its own terms and the system's (the Moon, Waypoint,
      // Earth's Trojan clouds: yes; the main belt around Ceres: no)
      const h = planets.filter(q => q !== b && (b.kind !== 'planet' || q.r > b.r) &&
                                    d3(b, q) < Math.min(.06 * d2(q, star), 200 * q.r))
                       .sort((p, q) => d3(b, p) - d3(b, q))[0];
      if (h) host.set(b, h);
    }
    return { star, host };
  }
  function nearestBody(sec, p) {
    let best = null, bd = Infinity;
    for (const b of sec.bodies) {
      if (central(b)) continue;
      const d = Math.max(0, d3(b, p) - b.r);
      if (d < bd) { bd = d; best = b; }
    }
    return [best, bd];
  }

  // ------------------------------------------------------------ system view
  function drawSystem() {
    const svg = $('sys'); svg.replaceChildren();
    const sec = sector, { star, host } = hosts(sec), W = 1000, c = W / 2, RMAX = 455;
    const big = phone.matches ? 1.55 : 1;
    const prim = sec.bodies.filter(b => b !== star && !host.has(b));
    const A = Math.max(1, ...prim.map(b => d2(b, star))) * 1.04, A0 = A * .015;
    const rad = d => RMAX * Math.log1p(d / A0) / Math.log1p(A / A0);
    const proj = p => { const d = d2(p, star), a = Math.atan2(p.y - star.y, p.x - star.x), r = rad(d);
                        return [c + r * Math.cos(a), c - r * Math.sin(a), a]; };
    const home = sec.home ? homeStation(sec) : null, homeHost = home && (host.get(home) || home);
    const pl = placer(W);
    // distance rings
    const nice = [.05, .1, .2, .5, 1, 2, 5, 10, 20, 50, 100, 200].map(v => v * AU).filter(v => v > A0 * 2.5 && v <= A);
    const rings = nice.filter((v, i) => nice.length <= 5 || (nice.length - 1 - i) % 2 === 0);
    const ra = -38 * Math.PI / 180;
    for (const v of rings) {
      el('circle', { class: 'ring', cx: c, cy: c, r: f1(rad(v)) }, svg);
      el('text', { class: 'ring-l', x: f1(c + rad(v) * Math.cos(ra) + 4), y: f1(c - rad(v) * Math.sin(ra) - 4) },
         svg, `${v / AU >= 1 ? v / AU : (v / AU).toFixed(2)} AU`);
    }
    // the star
    const sun = el('g', {}, svg);
    el('title', {}, sun, label(star));
    if (star.kind === 'blackhole') {                      // dark, ringed by what falls in
      el('circle', { cx: c, cy: c, r: 14, fill: 'none', stroke: '#e0794a', 'stroke-opacity': .45, 'stroke-width': 4 }, sun);
      el('circle', { cx: c, cy: c, r: 7, fill: '#000', stroke: '#f0b24a', 'stroke-width': 1.5 }, sun);
    } else {
      el('circle', { cx: c, cy: c, r: 24, fill: starOf(star)[0], 'fill-opacity': .18 }, sun);
      el('circle', { cx: c, cy: c, r: 6, fill: starOf(star)[1] }, sun);
    }
    pl.block(c, c, 10);
    // posts, gathered onto the body they guard (moons' posts count for their planet)
    const posts = new Map();
    sec.posts.forEach(p => {
      const b = sec.bodies[p.body], h = host.get(b) || b, a = posts.get(h) || [];
      a.push({ ...p, b }); posts.set(h, a);
    });
    // orbits, belts, bodies
    for (const b of prim) {
      const r = rad(d2(b, star));
      if (b.kind === 'asteroids') el('circle', { class: 'belt', cx: c, cy: c, r: f1(r), 'stroke-width': 26 }, svg);
      else el('circle', { class: 'orbit' + (b === homeHost ? ' home' : ''), cx: c, cy: c, r: f1(r) }, svg);
    }
    const marks = [];
    for (const b of prim) {
      const [x, y] = proj(b), g = el('g', { tabindex: 0 }, svg);
      const sz = b.kind === 'asteroids' ? 4 : Math.max(2.5, Math.min(9, 2.2 + 2.6 * Math.log10(b.r / 1e6)));
      const ps = posts.get(b) || [], moons = [...host].filter(([, h]) => h === b).map(([m]) => m);
      const known = ps.every(p => p.alive != null);
      const alive = known ? ps.reduce((a, p) => a + p.alive, 0) : null, total = ps.reduce((a, p) => a + p.ships, 0);
      const lo = Math.min(...ps.map(p => p.level)), hi = Math.max(...ps.map(p => p.level));
      el('title', {}, g, `${label(b)}: ${dist(d2(b, star))} from ${label(star)}` +
        (ps.length ? `; Vex ${known ? `${alive} of ` : ''}${total} at ${ps.map(p => label(p.b)).join(', ')}` : '') +
        (moons.length ? `; also ${moons.map(label).join(', ')}` : ''));
      if (ps.length) el('circle', { class: 'post ' + (alive !== 0 ? tier(hi) : 't0'), cx: f1(x), cy: f1(y), r: f1(sz + 6) }, g);
      if (b === homeHost) el('circle', { class: 'beacon', cx: f1(x), cy: f1(y), r: f1(sz + (ps.length ? 10 : 5)) }, g);
      if (b.kind === 'asteroids') {
        for (let i = 0; i < 7; i++) el('circle', { class: 'rock', cx: f1(x + 4 * Math.cos(i * 2.4)), cy: f1(y + 4 * Math.sin(i * 2.4)), r: 1 }, g);
      } else {
        moons.filter(m => m.kind === 'planet').forEach((m, i) => {
          const a = 1.2 + i * .75;
          el('circle', { class: 'moon', cx: f1(x + (sz + 4) * Math.cos(a)), cy: f1(y - (sz + 4) * Math.sin(a)), r: 1.3 }, g);
        });
        el('circle', { cx: f1(x), cy: f1(y), r: f1(sz), fill: LOOK[b.look] || '#9aa3ad' }, g);
        if (b.look === 'gas_pale') el('ellipse', { class: 'rings', cx: f1(x), cy: f1(y), rx: f1(sz * 1.9), ry: f1(sz * .55), transform: `rotate(-18 ${f1(x)} ${f1(y)})` }, g);
      }
      pl.block(x, y, sz + 7);
      marks.push([b, x, y, sz, g, ps.length ? vexText(alive, total, lo, hi) : null, alive !== 0 ? tier(hi) : 't0']);
    }
    // pilots, in clusters where they would overlap
    const ps = ships().filter(s => s.kind === 'pilot').sort((a, b) => a.name.localeCompare(b.name));
    const clusters = [];
    for (const s of ps) {
      let [x, y] = proj(pos(s));
      const k = clusters.find(k => Math.hypot(k.x - x, k.y - y) < 16 * big);
      if (k) k.ships.push(s); else clusters.push({ x, y, ships: [s] });
    }
    const cur = selected();
    for (const k of clusters) {
      // lift a cluster off the body it sits on
      const on = marks.find(([, x, y, sz]) => Math.hypot(k.x - x, k.y - y) < sz + 9);
      if (on) { k.x = on[1] + 13 * big; k.y = on[2] - 13 * big; }
      const one = k.ships.length === 1, has = cur && k.ships.includes(cur);
      const g = el('g', { class: 'ship pilot' + (one ? '' : ' cluster'), tabindex: 0, role: 'button' }, svg);
      el('title', {}, g, k.ships.map(s => `${s.name}: ${where(s)}`).join('\n'));
      el('circle', { class: 'hit', cx: f1(k.x), cy: f1(k.y), r: 14 * big }, g);
      if (one) {
        const r = 7 * big;
        el('path', { class: 'mk', d: `M${f1(k.x)} ${f1(k.y - r)}L${f1(k.x + r * .8)} ${f1(k.y + r * .6)}L${f1(k.x - r * .8)} ${f1(k.y + r * .6)}Z` }, g);
      } else {
        el('circle', { class: 'mk', cx: f1(k.x), cy: f1(k.y), r: 9 * big }, g);
        el('text', { class: 'cnt', x: f1(k.x), y: f1(k.y + 4 * big), 'text-anchor': 'middle' }, g, k.ships.length);
      }
      if (has) el('circle', { class: 'sel', cx: f1(k.x), cy: f1(k.y), r: 13 * big }, g);
      pl.block(k.x, k.y, 10 * big);
      k.g = g;
      const pick = () => choose({ kind: 'pilot', name: (has ? cur : k.ships[0]).name });
      g.addEventListener('click', pick);
      g.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } });
    }
    pilotPts = new Map();                                  // where chat bubbles point
    for (const k of clusters) for (const s of k.ships) pilotPts.set(s.name, [k.x, k.y]);
    // labels last, so they can dodge every marker
    for (const [b, x, y, sz, g, vex, t] of marks) {
      pl.put(g, x, y, sz + 2, [{ text: label(b).toUpperCase() + (b === homeHost ? ' · HOME' : ''), cls: 'lbl' + (b === homeHost ? ' home' : '') },
                               vex && { text: vex, cls: 'sub ' + t, sub: true }], big);
    }
    for (const k of clusters) {
      const names = k.ships.map(s => s.name);
      const text = names.length <= 3 ? names.join(', ') : `${names.slice(0, 2).join(', ')} +${names.length - 2}`;
      pl.put(k.g, k.x, k.y, 9 * big, [{ text, cls: 'nm', size: 13 }], big);
    }
  }

  // ------------------------------------------------------------- local view
  function centre() {
    const s = selected();
    if (s) return { at: pos(s), name: s.kind === 'pilot' ? s.name : s.kind === 'vex' ? 'Vex' : 'Drone', ship: s };
    const st = homeStation(sector);
    return { at: st, name: label(st) };
  }
  function drawLocal() {
    const svg = $('local'); svg.replaceChildren();
    const { at, name, ship } = centre(), H = ZOOM[zoom], s = 185 / H, c = 200;
    const P = p => [c + (p.x - at.x) * s, c - (p.y - at.y) * s];
    const pl = placer(400);
    $('loc-h').textContent = `Local // ${name}` + (ship && ship.docked ? ' (docked)' : '');
    $('loc-scale').textContent = `View ±${dist(H)}`;
    $('zoom-in').disabled = zoom === 0; $('zoom-out').disabled = zoom === ZOOM.length - 1;
    for (const f of [.5, 1]) {
      el('circle', { class: 'local-ring', cx: c, cy: c, r: f1(185 * f) }, svg);
    }
    el('text', { class: 'ring-l', x: c, y: f1(c + 185 * .5 + 12), 'text-anchor': 'middle' }, svg, dist(H / 2));
    pl.block(c, c + 185 * .5 + 8, 14);
    el('line', { class: 'cross', x1: c - 8, y1: c, x2: c + 8, y2: c }, svg);
    el('line', { class: 'cross', x1: c, y1: c - 8, x2: c, y2: c + 8 }, svg);
    // bodies
    const { host } = hosts(sector), postAt = new Map(sector.posts.map(p => [sector.bodies[p.body], p]));
    const home = sector.home ? homeStation(sector) : null;
    const labels = [];
    for (const b of sector.bodies) {
      if (d2(b, at) - b.r > H * 1.45) continue;
      const [x, y] = P(b), r = b.r * s, g = el('g', { tabindex: 0 }, svg), p = postAt.get(b);
      el('title', {}, g, `${label(b)}: ${dist(Math.max(0, d3(b, at) - b.r))} away` +
        (p ? `; Vex outpost, ${p.alive == null ? '' : `${p.alive} of `}${p.ships} ships, strength ${p.level}x` : ''));
      let rr;
      if (b.kind === 'star') {
        rr = Math.max(6, r);
        el('circle', { cx: f1(x), cy: f1(y), r: f1(rr * 1.8), fill: starOf(b)[0], 'fill-opacity': .15 }, g);
        el('circle', { cx: f1(x), cy: f1(y), r: f1(rr), fill: starOf(b)[1] }, g);
      } else if (b.kind === 'blackhole') {
        rr = Math.max(4, r);
        el('circle', { cx: f1(x), cy: f1(y), r: f1(rr * 2.2), fill: 'none', stroke: '#e0794a', 'stroke-opacity': .45, 'stroke-width': 3 }, g);
        el('circle', { cx: f1(x), cy: f1(y), r: f1(rr), fill: '#000', stroke: '#f0b24a', 'stroke-width': 1.5 }, g);
      } else if (b.kind === 'station') {
        rr = 5;
        el('rect', { class: 'station', x: f1(x - 3.5), y: f1(y - 3.5), width: 7, height: 7, transform: `rotate(45 ${f1(x)} ${f1(y)})` }, g);
        if (b === home) el('circle', { class: 'beacon', cx: f1(x), cy: f1(y), r: 9 }, g);
      } else if (b.kind === 'asteroids') {
        rr = Math.max(8, r);
        el('circle', { class: 'local-ring', cx: f1(x), cy: f1(y), r: f1(rr) }, g);
        for (let i = 0; i < 14; i++) {
          const a = i * 2.4, d = rr * Math.sqrt((i * 37 % 13) / 13);
          el('circle', { class: 'rock', cx: f1(x + d * Math.cos(a)), cy: f1(y + d * Math.sin(a)), r: .9 }, g);
        }
      } else {
        rr = Math.max(2.5, r);
        el('circle', { cx: f1(x), cy: f1(y), r: f1(rr), fill: LOOK[b.look] || '#9aa3ad' }, g);
      }
      if (p) el('circle', { class: 'post ' + (posted(p) ? tier(p.level) : 't0'), cx: f1(x), cy: f1(y), r: f1(Math.min(rr, 300) + 7) }, g);
      if (rr < 400) pl.block(x, y, Math.min(rr, 60) + 4);
      labels.push([g, x, y, Math.min(rr, 60), [{ text: label(b).toUpperCase() + (b === home ? ' · HOME' : ''), cls: 'lbl' + (b === home ? ' home' : ''), size: 11 },
        p && { text: vexText(p.alive, p.ships, p.level, p.level), cls: 'sub ' + (posted(p) ? tier(p.level) : 't0'), size: 9.5 }]]);
    }
    // ships
    let beyond = 0;
    const list = ships().sort((a, b) => (a.kind === 'pilot') - (b.kind === 'pilot'));   // pilots on top
    for (const sh of list) {
      const q = pos(sh);
      if (Math.abs(q.x - at.x) > H * 1.08 || Math.abs(q.y - at.y) > H * 1.08) { beyond++; continue; }
      const [x, y] = P(q), v = Math.hypot(sh.vx, sh.vy), on = ship && sh.id === ship.id;
      const g = el('g', { class: 'ship ' + sh.kind, tabindex: 0, role: 'button' }, svg);
      el('title', {}, g, `${sh.kind === 'pilot' ? sh.name : sh.kind === 'vex' ? 'Vex fighter' : 'Training drone'}: ` +
        `${speed(Math.hypot(sh.vx, sh.vy, sh.vz))}` + (sh.docked ? ', docked' : '') +
        (Math.abs(q.z - at.z) > 1 ? `; ${dist(Math.abs(q.z - at.z))} ${q.z > at.z ? 'above' : 'below'}` : ''));
      el('circle', { class: 'hit', cx: f1(x), cy: f1(y), r: 11 }, g);
      if (!sh.docked && v > .5) {
        const k = Math.min(60, v * 60 * s) / v;                      // where it will be in a minute
        el('line', { class: 'vel', x1: f1(x), y1: f1(y), x2: f1(x + sh.vx * k), y2: f1(y - sh.vy * k) }, g);
      }
      const r = sh.kind === 'pilot' ? 7 : sh.kind === 'vex' ? 5.5 : 4.5;
      if (sh.kind === 'drone') el('circle', { class: 'mk', cx: f1(x), cy: f1(y), r: f1(r * .8) }, g);
      else if (v > .5 && !sh.docked) {
        const a = Math.atan2(-sh.vy, sh.vx) * 180 / Math.PI + 90;
        el('path', { class: 'mk', d: `M0 ${-r}L${f1(r * .75)} ${f1(r * .7)}L0 ${f1(r * .3)}L${f1(-r * .75)} ${f1(r * .7)}Z`,
                     transform: `translate(${f1(x)} ${f1(y)}) rotate(${f1(a)})` }, g);
      } else el('rect', { class: 'mk', x: f1(x - r * .6), y: f1(y - r * .6), width: f1(r * 1.2), height: f1(r * 1.2), transform: `rotate(45 ${f1(x)} ${f1(y)})` }, g);
      if (on) el('circle', { class: 'sel', cx: f1(x), cy: f1(y), r: 11 }, g);
      pl.block(x, y, r + 2);
      labels.push([g, x, y, r, [{ text: sh.kind === 'pilot' ? sh.name : sh.kind === 'vex' ? 'VEX' : 'DRONE', cls: 'nm', size: sh.kind === 'pilot' ? 10.5 : 8.5 }]]);
      const pick = () => choose(sh.kind === 'pilot' ? { kind: 'pilot', name: sh.name } : { kind: 'ship', id: sh.id }, true);
      g.addEventListener('click', pick);
      g.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } });
    }
    for (const [g, x, y, r, lines] of labels) pl.put(g, x, y, r, lines);
    if (beyond) el('text', { class: 'empty', x: 12, y: 390 }, svg, `+${beyond} ship${beyond > 1 ? 's' : ''} out of view`);
  }

  // The zoom that shows what is around a ship: its nearest neighbour or body.
  function fit(s) {
    let near = Infinity;
    for (const o of data.ships) if (o !== s && o.sx === s.sx && o.sy === s.sy) near = Math.min(near, d3(o, s));
    for (const b of sector.bodies) { const d = d3(b, s); if (d - b.r > 2e3) near = Math.min(near, d); }
    const want = Math.max(4e3, near * 1.35);
    const i = ZOOM.findIndex(z => z >= want);
    return i < 0 ? HOME_ZOOM : Math.min(i, HOME_ZOOM);
  }

  // ---------------------------------------------------------- galaxy grid
  function drawGalaxy() {
    const svg = $('galaxy'); svg.replaceChildren();
    if (!data || data.rings == null) return;
    const r = data.rings, n = r * 2 + 1;
    svg.setAttribute('viewBox', `0 0 ${n} ${n}`);
    $('gal-sub').textContent = `Ring ${r} · ${n}×${n}`;
    const home = data.sectors.find(s => s.home);
    if (!home) return;
    const hx = home.sx, hy = home.sy;
    const knownKeys = new Set(data.sectors.map(s => `${s.sx},${s.sy}`));
    const pilotSectors = new Set(data.ships.filter(s => s.kind === 'pilot').map(s => `${s.sx},${s.sy}`));
    for (let dy = -r; dy <= r; dy++) {
      for (let dx = -r; dx <= r; dx++) {
        const sx = hx + dx, sy = hy + dy;
        const x = dx + r, y = dy + r;
        const isKnown = knownKeys.has(`${sx},${sy}`);
        const isHome = dx === 0 && dy === 0;
        const isCur = sector && sector.sx === sx && sector.sy === sy;
        const hasPilot = pilotSectors.has(`${sx},${sy}`);
        const g = el('g', isKnown ? { tabindex: 0, role: 'button' } : {}, svg);
        el('rect', { x: x + .06, y: y + .06, width: .88, height: .88,
                     class: ['gcell', isKnown && 'gc-act', isHome && 'gc-home', isCur && 'gc-cur'].filter(Boolean).join(' ') }, g);
        if (hasPilot) el('circle', { cx: x + .5, cy: y + .5, r: .19, class: 'gc-pip' }, g);
        if (isKnown) {
          const pick = () => jumpTo(sx, sy);
          g.addEventListener('click', pick);
          g.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(); } });
        }
      }
    }
  }
  function jumpTo(sx, sy) {
    sel = { kind: 'sector', sx, sy };
    zoom = HOME_ZOOM; manualZoom = false; setHash(); draw();
  }

  // ------------------------------------------------------------ the lists
  function where(s) {
    const sec = data.sectors.find(q => q.sx === s.sx && q.sy === s.sy);
    if (!sec) return `sector ${s.sx}.${s.sy}`;
    const [b, d] = nearestBody(sec, s), star = sec.bodies.find(central);
    if (s.docked && b) return `Docked at ${label(b)}`;
    if (b && d === 0 && b.kind !== 'planet') return `In ${label(b)}`;
    if (b && d < .05 * AU) return `Near ${label(b)} · ${dist(d)}`;
    return star ? `${dist(d2(s, star))} from ${label(star)}` : `Sector ${s.sx}.${s.sy}`;
  }
  function drawRoster() {
    const ul = $('roster'), ps = pilots().sort((a, b) => a.name.localeCompare(b.name)), cur = selected();
    ul.replaceChildren();
    $('pil-n').textContent = ps.length ? `${ps.length} in flight` : '';
    if (!ps.length) {
      html('p', 'none', ul, data.pending ? 'Pilots show up here once the server has been running for '
                                          + `${Math.round(data.delay / 60)} minutes.` : 'No pilots in flight right now.');
      return;
    }
    for (const s of ps) {
      const b = html('button', '', html('li', '', ul));
      b.type = 'button'; b.setAttribute('aria-pressed', String(cur === s));
      html('i', 'k pilot', b); html('span', 'nm', b, s.name);
      html('span', 'sp', b, s.docked ? 'docked' : speed(Math.hypot(s.vx, s.vy, s.vz)));
      const wh = html('span', 'wh', b, where(s));
      const vex = data.ships.filter(o => o.kind === 'vex' && o.sx === s.sx && o.sy === s.sy && d3(o, s) < 5e4).length;
      if (vex) html('span', 'warn', wh, ` · ${vex} Vex within 50 km`);
      b.addEventListener('click', () => choose({ kind: 'pilot', name: s.name }));
    }
  }
  function drawPosts() {
    const tb = $('posts'), sec = sector, home = sec.home ? homeStation(sec) : null;
    tb.replaceChildren();
    for (const p of [...sec.posts].sort((a, b) => a.level - b.level)) {
      const b = sec.bodies[p.body], tr = html('tr', posted(p) ? '' : 'cleared', tb);
      const th = html('th', '', tr, label(b)); th.scope = 'row';
      html('td', '', tr, p.alive == null ? String(p.ships) : `${p.alive}/${p.ships}`);
      const td = html('td', '', tr); html('span', 'pip ' + tier(p.level), td); td.append(`${p.level}x`);
      html('td', '', tr, home ? light(d3(b, home)) : '—');
    }
  }

  // ------------------------------------------------------------------ chat
  const CHAT_FEED = '/chat.json', CHAT_POLL = 3000, CHAT_MAX = 128;
  const bubbles = new Map();                 // pilot name -> { el, until }
  let pilotPts = new Map(), chatLast = -1, chatTimer = 0, sentTimer = 0;
  // a bubble sits over its pilot's marker (two minutes late, like the marker);
  // a pilot not on the chart (another sector, just launched) gets one in the corner
  function placeBubbles() {
    const now = performance.now();
    let loose = 0;
    for (const [name, b] of bubbles) {
      if (now > b.until + 600) { b.el.remove(); bubbles.delete(name); continue; }
      b.el.classList.toggle('out', now > b.until);
      const p = pilotPts.get(name);
      b.el.classList.toggle('loose', !p);
      if (p) {
        const x = p[0] / 10, y = p[1] / 10;
        b.el.style.left = `${x}%`; b.el.style.top = `${y}%`;
        b.el.style.setProperty('--tail', `${x < 24 ? 14 : x > 76 ? 86 : 50}%`);
      } else b.el.style.bottom = `${3 + 11 * loose++}%`;
    }
  }
  function bubble(line) {
    const old = bubbles.get(line.from);
    if (old) old.el.remove();
    const e = html('div', 'bubble', $('bubbles'));
    html('b', '', e, line.from);
    e.append(document.createTextNode(line.text));
    bubbles.set(line.from, { el: e, until: performance.now() + Math.min(14000, 6000 + 90 * line.text.length) });
    placeBubbles();
  }
  const input = $('chat-text'), count = $('chat-count'), sent = $('chat-sent'), send = $('chat-send');
  // History: everything said lately (pilots' and this page's), newest at the bottom
  const hist = $('chat-hist'), histLog = $('chat-log'), histLines = $('chat-lines');
  const hhmm = t => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  async function loadHistory() {
    try {
      const r = await fetch(`${CHAT_FEED}?history=1`, { cache: 'no-store' });
      if (!r.ok) throw new Error(r.status);
      const j = await r.json();
      histLines.replaceChildren();
      for (const l of j.lines) {
        const li = html('li', l.note ? 'note' : l.web ? 'web' : '', histLines);
        const tm = html('time', '', li, hhmm(l.t)); tm.dateTime = new Date(l.t * 1000).toISOString();
        html('b', '', li, l.from); html('span', '', li, l.text);
      }
      $('chat-none').hidden = j.lines.length > 0;
      histLog.scrollTop = histLog.scrollHeight;
    } catch { $('chat-none').hidden = false; $('chat-none').textContent = "Couldn't load the history."; }
  }
  hist.addEventListener('click', () => {
    const open = histLog.hidden;
    histLog.hidden = !open;
    hist.setAttribute('aria-expanded', String(open));
    if (open) loadHistory();
  });
  function chatOpen(on) {
    input.disabled = !on;
    send.disabled = !on;
    $('chat-state').textContent = on ? 'Open channel' : 'Receive only';
    input.placeholder = on ? 'Hail every pilot in the system' : 'Web chat is off on this server';
  }
  async function loadChat() {
    clearTimeout(chatTimer);
    if (!document.hidden) {
      try {
        const r = await fetch(`${CHAT_FEED}?after=${Math.max(0, chatLast)}`, { cache: 'no-store' });
        if (r.ok) {
          const j = await r.json();
          $('comms').hidden = false;
          chatOpen(!!j.enabled);
          if (j.last < chatLast) chatLast = j.last;          // the server restarted
          else if (chatLast >= 0) j.lines.forEach(bubble);   // (not what was said before we came)
          if (!histLog.hidden && j.last !== chatLast) loadHistory();   // keep an open history current
          chatLast = j.last;
        }
      } catch { /* next poll */ }
    }
    chatTimer = setTimeout(loadChat, CHAT_POLL);
  }
  // what a calculator can show: printable ASCII (curly quotes and dashes straightened)
  const STRAIGHT = { '‘': "'", '’': "'", '“': '"', '”': '"', '–': '-', '—': '-', '…': '...' };
  const tidy = t => t.replace(/[‘’“”–—…]/g, c => STRAIGHT[c]).replace(/[^\x20-\x7e]/g, '');
  function counted() {
    count.textContent = `${input.value.length}/${CHAT_MAX}`;
    count.classList.toggle('full', input.value.length >= CHAT_MAX);
  }
  function say(msg, err, text) {
    sent.replaceChildren(msg);
    if (text) { sent.append(' '); html('q', '', sent, text); }
    sent.className = 'chat-sent on' + (err ? ' err' : '');
    clearTimeout(sentTimer);
    sentTimer = setTimeout(() => sent.classList.remove('on'), err ? 5000 : 3500);
  }
  input.addEventListener('input', () => {
    const t = tidy(input.value).slice(0, CHAT_MAX);
    if (t !== input.value) input.value = t;
    counted();
  });
  const callMe = name => { $('chat-prompt').textContent = `${name}>`; };
  fetch(`${CHAT_FEED}?me=1`, { cache: 'no-store' }).then(r => r.ok ? r.json() : {})
    .then(j => { if (j.as) callMe(j.as); }).catch(() => {});
  $('chat-form').addEventListener('submit', async e => {
    e.preventDefault();
    const text = tidy(input.value).trim();
    if (!text || send.disabled) { input.focus(); return; }
    send.disabled = true;
    try {
      const r = await fetch('/chat', { method: 'POST', headers: { 'X-Expance-Chat': '1' },
                                       body: new URLSearchParams({ text }) });
      const j = await r.json().catch(() => ({}));
      if (j.as) callMe(j.as);
      if (r.ok && j.ok) { say(j.note || 'Sent to every pilot:', false, j.text); input.value = ''; counted(); }
      else say(j.error || "Couldn't send that. Try again.", true);
    } catch { say("Can't reach the server.", true); }
    setTimeout(() => { send.disabled = input.disabled; }, 340);       // (3 a second at most)
  });

  // --------------------------------------------------------------- driving
  function draw() {
    if (!data) return;
    const s = selected();
    if (sel.kind !== 'home' && sel.kind !== 'sector' && !s) { sel = { kind: 'home' }; zoom = HOME_ZOOM; manualZoom = false; setHash(); }
    if (sel.kind === 'sector') {
      sector = data.sectors.find(q => q.sx === sel.sx && q.sy === sel.sy) || homeSector();
    } else {
      sector = (s && data.sectors.find(q => q.sx === s.sx && q.sy === s.sy)) || homeSector();
    }
    $('title').textContent = data.world === 'alpha' ? 'The Sol system' : `Sector ${sector.sx}.${sector.sy}`;
    $('kicker').textContent = `World map // ${data.world} // live`;
    $('sys-sector').textContent = `Sector ${sector.sx}.${sector.sy}`;
    drawSystem(); drawLocal(); drawRoster(); drawPosts(); drawGalaxy(); placeBubbles();
  }
  function animate() {
    draw();
    if (performance.now() - t0 < TWEEN) requestAnimationFrame(animate); else { tweening = false; draw(); }
  }
  function choose(next, keepZoom) {
    sel = next;
    const s = selected();
    if (!s) { zoom = HOME_ZOOM; manualZoom = false; }
    else if (!keepZoom || !manualZoom) { sector = data.sectors.find(q => q.sx === s.sx && q.sy === s.sy) || sector; zoom = fit(s); manualZoom = false; }
    setHash(); draw();
  }
  function setHash() {
    const h = sel.kind === 'pilot' ? '#pilot=' + encodeURIComponent(sel.name)
            : sel.kind === 'sector' ? `#sector=${sel.sx},${sel.sy}` : '';
    if (location.hash !== h) history.replaceState(null, '', h || location.pathname + location.search);
  }
  function fromHash() {
    const m = /^#pilot=(.+)$/.exec(location.hash);
    if (m) { sel = { kind: 'pilot', name: decodeURIComponent(m[1]) }; return; }
    const m2 = /^#sector=(\d+),(\d+)$/.exec(location.hash);
    if (m2) sel = { kind: 'sector', sx: +m2[1], sy: +m2[2] };
  }

  // ------------------------------------------------------------- the feed
  const live = $('live'), liveText = $('live-text');
  function status() {
    if (!data) return;
    const ago = Math.max(0, Math.round(Date.now() / 1000 - data.updated));
    live.classList.toggle('stale', failures > 0);
    const min = Math.round((data.delay || 0) / 60);
    live.classList.toggle('wait', !!data.pending && !failures);
    live.title = data.pending ? '' : `Positions as of ${new Date(data.updated * 1000).toLocaleTimeString()}`;
    liveText.textContent = failures ? 'Server unreachable · retrying'
      : data.pending ? `Map starting · ships appear after ${min} min`
      : data.delay ? `Live · ${min} min delay` : `Live · updated ${ago < 2 ? 'just now' : ago + 's ago'}`;
  }
  async function load() {
    clearTimeout(timer);
    if (document.hidden && data) return;                     // resumes on visibilitychange
    try {
      const r = await fetch(FEED, { cache: 'no-store' });
      if (!r.ok) throw new Error(r.status);
      const next = await r.json();
      const first = !data;
      prev = new Map();
      if (data) for (const s of data.ships) prev.set(s.id, pos(s));
      data = next; failures = 0;
      if (first) fromHash();
      const s = selected();                                  // keep the view on what is around them
      if (s && (first || !manualZoom)) { sector = data.sectors.find(q => q.sx === s.sx && q.sy === s.sy) || homeSector(); zoom = fit(s); }
      t0 = performance.now(); tweening = !first && !matchMedia('(prefers-reduced-motion: reduce)').matches;
      if (tweening) animate(); else draw();
      live.classList.remove('pulse'); void live.offsetWidth; live.classList.add('pulse');
    } catch {
      failures++;
      if (!data) { live.className = 'live stale'; liveText.textContent = "Can't reach the server · retrying"; }
    }
    status();
    timer = setTimeout(load, ((data && data.poll) || 15) * 1000 * (failures ? Math.min(4, failures) : 1));
  }

  $('zoom-in').addEventListener('click', () => { zoom = Math.max(0, zoom - 1); manualZoom = true; draw(); });
  $('zoom-out').addEventListener('click', () => { zoom = Math.min(ZOOM.length - 1, zoom + 1); manualZoom = true; draw(); });
  $('home').addEventListener('click', () => choose({ kind: 'home' }));
  addEventListener('hashchange', () => { fromHash(); if (data) choose(sel); });
  phone.addEventListener('change', draw);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') { load(); loadChat(); }
  });
  setInterval(status, 1000);
  setInterval(placeBubbles, 400);
  loadChat();
  window.expanceMap = { choose, reload: () => load(), zoomTo: i => { zoom = i; manualZoom = true; draw(); } };   // for tools/cdp-shoot.mjs
  load();
})();
