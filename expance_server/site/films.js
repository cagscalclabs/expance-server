// ExpanCE battle films on the World Map page: the list from /battles.json
// (server/battles.py makes the films), refreshed every minute. A film plays
// in the player above the list. DOM calls only (the CSP allows no inline code).
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const FEED = '/battles.json';
  const POLL = 60e3;
  let shown = '', playing = '';

  const html = (tag, cls, parent, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    if (parent) parent.append(e);
    return e;
  };
  const ago = t => {
    const s = Math.max(0, Date.now() / 1000 - t);
    if (s < 90) return 'just now';
    if (s < 5400) return `${Math.round(s / 60)} min ago`;
    if (s < 129600) return `${Math.round(s / 3600)} h ago`;
    return new Date(t * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  };
  const len = s => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, '0')}`;
  const valid = id => /^[0-9a-f]{16}$/.test(id);

  function play(f) {
    const v = $('film');
    playing = f.id;
    $('player').hidden = false;
    v.poster = `/battles/${f.id}.jpg`;
    v.src = `/battles/${f.id}.mp4`;
    $('film-title').textContent = f.title || 'Battle';
    $('film-sub').textContent = f.subtitle || '';
    for (const b of $('reel').querySelectorAll('button')) {
      b.setAttribute('aria-pressed', String(b.dataset.id === f.id));
    }
    v.play().catch(() => {});                  // autoplay may be refused: the controls remain
    $('player').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }

  function draw(films) {
    const key = films.map(f => f.id).join();
    if (key === shown) {                       // same films: just refresh the times
      for (const t of $('reel').querySelectorAll('[data-time]')) t.textContent = ago(+t.dataset.time);
      return;
    }
    shown = key;
    const reel = $('reel');
    reel.replaceChildren();
    $('films-n').textContent = films.length ? `${films.length} film${films.length > 1 ? 's' : ''}` : '';
    $('films-none').hidden = films.length > 0;
    for (const f of films) {
      const li = html('li', '', reel);
      const b = html('button', 'card', li);
      b.type = 'button';
      b.dataset.id = f.id;
      b.setAttribute('aria-pressed', String(f.id === playing));
      b.setAttribute('aria-label', `Play: ${f.title || 'Battle'}, ${f.subtitle || ''}`);
      const pic = html('span', 'poster', b);
      const img = html('img', '', pic);
      img.src = `/battles/${f.id}.jpg`;
      img.alt = '';
      img.loading = 'lazy';
      img.width = 320;
      img.height = 180;
      html('span', 'dur', pic, len(f.seconds || 0));
      html('span', 'ttl', b, f.title || 'Battle');
      html('span', 'who', b, f.subtitle || '');
      const when = html('span', 'when', b, ago(f.time || 0));
      when.dataset.time = String(f.time || 0);
      b.addEventListener('click', () => play(f));
    }
  }

  async function load() {
    try {
      const r = await fetch(FEED, { cache: 'no-store' });
      if (r.ok) {
        const d = await r.json();
        draw((d.films || []).filter(f => f && valid(String(f.id))));
      }
    } catch (e) { /* next time */ }
    setTimeout(load, POLL);
  }
  load();
})();
