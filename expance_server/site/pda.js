// The pilot's PDA: chat, private messages and alerts (server/pda.py).
// Polls /pda/feed.json with the newest ids it has while it is on screen.
// No libraries; everything from the server is put in as text, never as HTML.
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const POLL = 3000, MAX_SHOWN = 500, SEEN = 'expance-pda-seen';
  const KIND = { map: 'The map', boss: 'Boss destroyed', tech: 'New blueprint', invasion: 'Invasion', server: 'Server notice', join: 'New pilot' };
  let last = { chat: 0, news: 0, mail: 0, alerts: 0 }, me, first = true, timer = 0, busy = false, again = false, gen = 0;
  let tab = 'chat', open = null, freshChat = 0, endgame = {}, skew = 0;
  let mail = [], unread = new Set(), news = [];
  let login = null;                               // the sign-in under way: {id, until}
  let seen = 0;
  try { seen = +localStorage.getItem(SEEN) || 0; } catch { /* private window */ }

  const el = (tag, cls, parent, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    if (parent) parent.append(e);
    return e;
  };
  const day = t => new Date(t * 1000).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric' });
  const clock = t => new Date(t * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  let toastTimer = 0;
  function toast(text) {
    $('toast').textContent = text;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { $('toast').textContent = ''; }, 5000);
  }
  async function post(path, form = {}) {
    try {
      const r = await fetch(path, { method: 'POST', headers: { 'X-Expance-Chat': '1' }, body: new URLSearchParams(form) });
      const j = await r.json().catch(() => ({ ok: false, error: `The server answered ${r.status}.` }));
      return { status: r.status, ...j };
    } catch { return { ok: false, status: 0, error: 'No signal. Try again.' }; }
  }

  // ---- lists
  const atEnd = box => box.scrollHeight - box.scrollTop - box.clientHeight < 60;
  function line(box, x, cls, from) {
    if (box.dataset.day !== day(x.t)) { box.dataset.day = day(x.t); el('li', 'day', box, day(x.t)); }
    const li = el('li', cls, box);
    if (from) el('b', '', li, from);
    li.append(x.text);
    el('time', '', li, clock(x.t));
    while (box.children.length > MAX_SHOWN) box.firstChild.remove();
  }
  // a command and its answer: on this screen only, never in the chat
  function answered(text, reply) {
    const box = $('chat'), t = Date.now() / 1000 + skew;
    line(box, { t, text }, 'own', 'You');
    line(box, { t, text: reply }, 'reply', 'Only you');
    show('chat');
  }
  function wipe(box) { box.replaceChildren(); delete box.dataset.day; }
  function chatLines(lines) {
    if (!lines.length) return;
    const box = $('chat'), stick = first || atEnd(box);
    for (const x of lines) {
      line(box, x, x.note ? 'note' : x.web ? 'web' : x.from === 'SERVER' ? 'server' : x.from === me ? 'own' : '', x.from);
      if (!first && tab !== 'chat' && x.from !== me && !x.note) freshChat++;
    }
    if (stick) box.scrollTop = box.scrollHeight;
  }
  function drawNews() {
    const box = $('news');
    wipe(box);
    for (const x of [...news].reverse().sort((a, b) => b.t - a.t).slice(0, MAX_SHOWN)) {
      const li = el('li', x.yours ? 'yours' : x.kind === 'invasion' ? 'invasion-item' : '', box);
      el('time', '', li, `${day(x.t)} ${clock(x.t)}`);
      el('b', '', li, x.yours ? 'Your station' : KIND[x.kind] || 'News');
      el('span', '', li, x.text);
    }
    $('news-none').hidden = news.length > 0;
  }
  function drawThreads() {
    const by = new Map();
    for (const x of mail) by.set(x.with, x);              // the newest of each
    const list = $('thread-list');
    list.replaceChildren();
    for (const [who, x] of [...by].sort((a, b) => b[1].id - a[1].id)) {
      const b = el('button', unread.has(who) ? 'new' : '', el('li', '', list));
      b.type = 'button';
      el('b', '', b, who); el('time', '', b, day(x.t));
      el('span', '', b, (x.mine ? 'You: ' : '') + x.text);
      b.addEventListener('click', () => openThread(who));
    }
    $('mail-none').hidden = by.size > 0;
    $('mail-none').textContent = me ? 'No messages yet. Write to a pilot by callsign: they get it in the game, or the next time they launch.'
      : 'Sign in to read and send private messages.';
    $('new-form').hidden = !me;
  }
  function openThread(who) {
    open = who;
    $('threads').hidden = !!who; $('thread').hidden = !who;
    if (!who) return drawThreads();
    $('with').textContent = who;
    const box = $('mail');
    wipe(box);
    for (const x of mail) if (x.with === who) line(box, x, x.mine ? 'own' : '');
    box.scrollTop = box.scrollHeight;
    readThread();
  }
  function readThread() {
    if (open && tab === 'mail' && unread.delete(open)) { post('/pda/read', { from: open }); badges(); }
  }
  function badge(id, n) { $(id).hidden = !n; $(id).textContent = n > 99 ? '99+' : n; }
  function badges() {
    if (tab === 'chat') freshChat = 0;
    if (tab === 'news' && news.length) {
      seen = Math.max(seen, ...news.map(x => x.t));
      try { localStorage.setItem(SEEN, seen); } catch { /* private window */ }
    }
    badge('n-chat', freshChat); badge('n-mail', unread.size);
    badge('n-news', news.filter(x => x.t > seen).length);
  }

  // ---- tabs
  const TABS = ['chat', 'mail', 'news'];
  function show(name) {
    tab = name;
    for (const t of TABS) {
      $(`p-${t}`).hidden = t !== name;
      $(`t-${t}`).setAttribute('aria-selected', t === name);
      $(`t-${t}`).tabIndex = t === name ? 0 : -1;
    }
    if (name === 'chat') $('chat').scrollTop = $('chat').scrollHeight;
    if (name === 'mail') openThread(open);
    badges();
  }
  TABS.forEach((t, i) => {
    $(`t-${t}`).addEventListener('click', () => { if (t === 'mail' && tab === 'mail') open = null; show(t); });
    $(`t-${t}`).addEventListener('keydown', e => {
      const d = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (d) { const n = TABS[(i + d + 3) % 3]; show(n); $(`t-${n}`).focus(); }
    });
  });

  // ---- the invasion
  function drawInvasion() {
    const e = endgame, box = $('invasion');
    box.hidden = !['countdown', 'open', 'won'].includes(e.phase);
    if (box.hidden) return;
    const left = at => {
      const s = Math.max(0, Math.round(at - (Date.now() / 1000 + skew))), p = n => String(n).padStart(2, '0');
      const d = Math.floor(s / 86400);
      return `${d ? `${d}d ` : ''}${p(Math.floor(s / 3600) % 24)}:${p(Math.floor(s / 60) % 60)}:${p(s % 60)}`;
    };
    if (e.phase === 'countdown') {
      $('inv-title').textContent = `Invasion in ${left(e.opens)}`;
      $('inv-text').textContent = 'Something is coming from beyond the map. Prepare!';
    } else if (e.phase === 'open') {
      $('inv-title').textContent = e.supply ? `The invasion is on. Their next supply: ${left(e.supply)}` : 'The invasion is on';
      $('inv-text').textContent = 'You may find that former enemies may now share a common goal.';
    } else {
      $('inv-title').textContent = e.resets ? `New reality in ${left(e.resets)}` : 'Victory!';
      $('inv-text').textContent = 'The Time-shifters are beaten. Congratulations, pilots!'
        + (e.resets ? ' A white hole is forming at the center of the map. It will overwrite this reality with a new one.' : '');
    }
  }
  setInterval(() => { if (!document.hidden && ['countdown', 'open', 'won'].includes(endgame.phase)) drawInvasion(); }, 1000);

  // ---- the feed
  function reset() {
    last = { chat: 0, news: 0, mail: 0, alerts: 0 };
    first = true; mail = []; news = []; unread = new Set(); freshChat = 0; open = null;
    wipe($('chat'));
  }
  function signal(ok, text) { $('signal').className = `signal${ok ? '' : ' off'}`; $('signal').textContent = text; }
  async function poll() {
    if (busy) { again = true; return; }
    busy = true;
    clearTimeout(timer);
    const g = gen;
    try {
      const r = await fetch(`/pda/feed.json?${new URLSearchParams(last)}`, { cache: 'no-store' });
      if (!r.ok) throw new Error(r.status);
      const j = await r.json();
      if (g === gen) take(j);
    } catch { signal(false, 'No signal'); }
    busy = false;
    if (again) { again = false; return poll(); }
    if (!document.hidden) timer = setTimeout(poll, POLL);
  }
  function take(j) {
    const who = j.me || null;
    // someone else (or nobody) is signed in now, or the server lost its records: from the start
    if (me !== undefined && who !== me || Object.keys(j.last).some(k => j.last[k] < last[k])) {
      me = who; reset(); again = true;
      return;
    }
    me = who;
    skew = j.now - Date.now() / 1000;
    signal(!j.closed, j.closed ? 'Server restarting' : `${j.online}/${j.seats} online`);
    chatLines(j.chat);
    if (j.mail && j.mail.length) {
      mail.push(...j.mail);
      if (open) {
        const box = $('mail'), stick = atEnd(box);
        for (const x of j.mail) if (x.with === open) line(box, x, x.mine ? 'own' : '');
        if (stick) box.scrollTop = box.scrollHeight;
      }
    }
    unread = new Set(j.unread || []);
    const alerts = (j.alerts || []).map(x => ({ ...x, yours: true }));
    if (j.news.length || alerts.length || first) { news.push(...j.news, ...alerts); drawNews(); }
    if (first && !seen && news.length) seen = Math.max(...news.map(x => x.t));   // a new device: nothing is new
    if (!open) drawThreads(); else readThread();
    last = { ...last, ...j.last };
    endgame = j.endgame || {};
    drawInvasion();
    drawAccount(j);
    first = false;
    badges();
  }

  // ---- the account
  function drawAccount(j) {
    $('account').hidden = false;
    $('account').textContent = me || (j.signin ? 'Sign in' : 'Listening');
    $('sheet-h').textContent = me ? 'Your account' : j.signin ? 'Sign in' : 'Listening only';
    $('sign-start').hidden = !!me || !!login || !j.signin;
    $('sign-code').hidden = !!me || !login;
    $('signed').hidden = !me;
    if (me) {
      $('me-name').textContent = me;
      $('aboard').textContent = j.pilots.length ? `In the game now: ${j.pilots.join(', ')}` : 'Nobody is in the game now.';
    }
    const may = me && !j.muted;
    for (const id of ['chat', 'mail']) {
      $(`${id}-text`).disabled = !may;
      $(`${id}-form`).querySelector('button').disabled = !may;
    }
    $('chat-text').placeholder = may ? 'Hail every pilot, or /help' : me ? 'You are muted' : j.signin ? 'Sign in to talk' : 'Receive only';
  }
  function sheet(on) { $('sheet').hidden = !on; $('account').setAttribute('aria-expanded', on); }
  $('account').addEventListener('click', () => sheet($('sheet').hidden));
  $('sign-go').addEventListener('click', async () => {
    $('sign-go').disabled = true; $('sign-err').textContent = '';
    const j = await post('/pda/login');
    $('sign-go').disabled = false;
    if (!j.ok) { $('sign-err').textContent = j.error; return; }
    login = { id: j.id, until: Date.now() + j.expires * 1000 };
    $('code').textContent = j.code;
    $('code-link').href = j.url;
    $('sign-start').hidden = true; $('sign-code').hidden = false;
    setTimeout(check, 3000);
  });
  let checking = false;
  async function check() {
    if (!login || checking) return;
    checking = true;
    const j = await post('/pda/login/check', { id: login.id });
    checking = false;
    if (j.ok && j.waiting || j.status === 0 && Date.now() < login.until) { setTimeout(check, 3000); return; }
    login = null;
    $('sign-code').hidden = true;
    if (j.ok) { sheet(false); gen++; me = j.me; reset(); poll(); return; }
    $('sign-err').textContent = j.error; $('sign-start').hidden = false;
  }
  $('sign-out').addEventListener('click', async () => {
    const j = await post('/pda/logout');
    if (!j.ok) return toast(j.error);
    sheet(false); gen++; me = null; reset(); poll();
  });

  // ---- writing
  function sender(form, input, path, extra) {
    $(form).addEventListener('submit', async e => {
      e.preventDefault();
      const text = $(input).value.trim();
      if (!text) return;
      $(input).value = '';
      const command = text.startsWith('/');       // (from Messages too: it is no message)
      const j = await post(command ? '/pda/chat' : path, command ? { text } : { text, ...extra() });
      if (!j.ok) { toast(j.error); if (!$(input).value) $(input).value = text; }
      else if (command) answered(text, j.reply);
      else if (j.to && open && j.to.toLowerCase() === open.toLowerCase()) { open = j.to; $('with').textContent = open; }
      poll();
    });
  }
  sender('chat-form', 'chat-text', '/pda/chat', () => ({}));
  sender('mail-form', 'mail-text', '/pda/msg', () => ({ to: open }));
  $('new-form').addEventListener('submit', e => {
    e.preventDefault();
    const to = $('new-to').value.trim();
    if (!to) return;
    $('new-to').value = '';
    openThread([...new Set(mail.map(x => x.with))].find(w => w.toLowerCase() === to.toLowerCase()) || to);
    $('mail-text').focus();
  });
  $('back').addEventListener('click', () => openThread(null));

  // ---- the app
  let prompt = null;
  addEventListener('beforeinstallprompt', e => { e.preventDefault(); prompt = e; $('install').hidden = false; });
  $('install').addEventListener('click', () => { if (prompt) prompt.prompt(); prompt = null; $('install').hidden = true; });
  if (navigator.standalone === false) $('install-hint').hidden = false;          // (Safari on iOS, not installed)
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { poll(); check(); } });
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/pda-sw.js', { scope: '/pda' }).catch(() => {});
  poll();
})();
