'use strict';
// Pseudospacedesk — client tablette : affiche l'écran du PC et renvoie le tactile / le stylet.

const $ = (id) => document.getElementById(id);
const canvas = $('screen');
const ctx = canvas.getContext('2d', { alpha: false, desynchronized: true });
const startOv = $('start'), menu = $('menu'), badge = $('badge'), statsEl = $('stats');

let ws = null;
let remoteW = 0, remoteH = 0;
let serverInfo = { touch: true, pen: true };
let inputMode = localStorage.getItem('psd.input') || 'touch';   // 'touch' | 'mouse'
let showStats = localStorage.getItem('psd.stats') === '1';
let drawChain = Promise.resolve();
let view = { x: 0, y: 0, w: 1, h: 1 };
const st = { frames: 0, bytes: 0, decode: 0, t: performance.now() };

function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); }
function setBadge(text) {
  if (text) { badge.textContent = text; badge.classList.remove('hidden'); }
  else badge.classList.add('hidden');
  $('startStatus').textContent = text || 'Connecté au PC';
}

// ------------------------------------------------------------------ connexion
function connect() {
  setBadge('Connexion au PC…');
  const sock = new WebSocket(`ws://${location.host}/ws`);
  sock.binaryType = 'arraybuffer';
  sock.onopen = () => {
    ws = sock;
    setBadge(null);
    const dpr = window.devicePixelRatio || 1;
    send({ t: 'hello', sw: Math.round(screen.width * dpr), sh: Math.round(screen.height * dpr), dpr });
  };
  sock.onmessage = (ev) => {
    if (typeof ev.data === 'string') return onJSON(JSON.parse(ev.data));
    const buf = ev.data;
    drawChain = drawChain.then(() => drawFrame(buf)).catch((e) => console.error(e));
  };
  sock.onclose = () => {
    if (ws === sock) ws = null;
    setBadge('PC déconnecté — nouvelle tentative…');
    setTimeout(connect, 1500);
  };
}

function onJSON(m) {
  if (m.t === 'info') {
    serverInfo = m;
    if (!m.touch && inputMode === 'touch') setMode('mouse', false);
  } else if (m.t === 'status') {
    setBadge(m.msg);
  }
}

// ------------------------------------------------------------------ affichage
async function drawFrame(buf) {
  const dv = new DataView(buf);
  if (dv.getUint8(0) !== 1) return;
  const flags = dv.getUint8(1), id = dv.getUint32(2, true);
  const W = dv.getUint16(6, true), H = dv.getUint16(8, true), n = dv.getUint16(10, true);
  const t0 = performance.now();
  try {
    let off = 12;
    const rects = [];
    for (let i = 0; i < n; i++) {
      const x = dv.getUint16(off, true), y = dv.getUint16(off + 2, true), len = dv.getUint32(off + 8, true);
      off += 12;
      rects.push({ x, y, blob: new Blob([new Uint8Array(buf, off, len)], { type: 'image/jpeg' }) });
      off += len;
    }
    const bmps = await Promise.all(rects.map((r) => createImageBitmap(r.blob)));
    if (W !== remoteW || H !== remoteH) {
      remoteW = W; remoteH = H;
      canvas.width = W; canvas.height = H;
      layout();
    }
    for (let i = 0; i < n; i++) { ctx.drawImage(bmps[i], rects[i].x, rects[i].y); bmps[i].close(); }
  } finally {
    send({ t: 'ack', id });
  }
  if (!(flags & 1)) st.frames++;
  st.bytes += buf.byteLength;
  st.decode = st.decode * 0.9 + (performance.now() - t0) * 0.1;
}

function layout() {
  const vw = window.innerWidth, vh = window.innerHeight, dpr = window.devicePixelRatio || 1;
  if (!remoteW) return;
  const s = Math.min(vw / remoteW, vh / remoteH);
  const w = remoteW * s, h = remoteH * s;
  const x = Math.round(((vw - w) / 2) * dpr) / dpr, y = Math.round(((vh - h) / 2) * dpr) / dpr;
  view = { x, y, w, h };
  Object.assign(canvas.style, { left: x + 'px', top: y + 'px', width: w + 'px', height: h + 'px' });
}
window.addEventListener('resize', layout);

setInterval(() => {
  const now = performance.now(), dt = (now - st.t) / 1000;
  if (showStats) {
    statsEl.textContent = `${(st.frames / dt).toFixed(0)} img/s  ${(st.bytes / dt / 1e6).toFixed(2)} Mo/s\n` +
      `${remoteW}×${remoteH}  décodage ${st.decode.toFixed(1)} ms`;
  }
  st.frames = 0; st.bytes = 0; st.t = now;
}, 1000);

// ------------------------------------------------------------------ entrées
const norm = (e) => [(e.clientX - view.x) / view.w, (e.clientY - view.y) / view.h];
const r4 = (v) => Math.round(v * 1e5) / 1e5;

function ptrEvent(kind, e) {
  const [x, y] = norm(e);
  return [kind, e.pointerId, e.pointerType, r4(x), r4(y),
    r4(e.pressure || 0), Math.round(e.tiltX || 0), Math.round(e.tiltY || 0), e.buttons | 0];
}
function sendPtr(list) { if (list.length) send({ t: 'p', e: list }); }
function mouse(a, e, extra) {
  const o = Object.assign({ t: 'm', a }, extra || {});
  if (e) { const [x, y] = norm(e); o.x = r4(x); o.y = r4(y); }
  send(o);
}
function coalesced(e) {
  const l = e.getCoalescedEvents ? e.getCoalescedEvents() : [];
  return l.length ? l : [e];
}

// Mode « souris » : gestes à un ou deux doigts traduits en souris.
const g = { pts: new Map(), mode: null, start: null, timer: 0, lastTap: null, last: null, acc: { x: 0, y: 0 } };
function mid() {
  let x = 0, y = 0;
  for (const p of g.pts.values()) { x += p.x; y += p.y; }
  return { x: x / g.pts.size, y: y / g.pts.size };
}
function mouseDown(e) {
  g.pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
  if (g.pts.size === 1) {
    g.mode = 'pending';
    g.start = { e: { clientX: e.clientX, clientY: e.clientY }, t: performance.now() };
    mouse('move', e);
    clearTimeout(g.timer);
    g.timer = setTimeout(() => {
      if (g.mode !== 'pending') return;
      g.mode = 'done';
      mouse('click', g.start.e, { b: 'right' });
      if (navigator.vibrate) navigator.vibrate(25);
    }, 550);
  } else if (g.pts.size === 2) {
    clearTimeout(g.timer);
    if (g.mode === 'drag') mouse('up', null, { b: 'left' });
    g.mode = 'scroll'; g.last = mid(); g.acc = { x: 0, y: 0 };
  }
}
function mouseMove(e) {
  const p = g.pts.get(e.pointerId);
  if (!p) return;
  p.x = e.clientX; p.y = e.clientY;
  if (g.mode === 'pending') {
    if (Math.hypot(e.clientX - g.start.e.clientX, e.clientY - g.start.e.clientY) > 10) {
      clearTimeout(g.timer);
      g.mode = 'drag';
      mouse('down', g.start.e, { b: 'left' });
      mouse('move', e);
    }
  } else if (g.mode === 'drag') {
    mouse('move', e);
  } else if (g.mode === 'scroll' && g.pts.size >= 2) {
    const m = mid();
    g.acc.y += (m.y - g.last.y) * 4; g.acc.x += (g.last.x - m.x) * 4;
    g.last = m;
    const dy = Math.trunc(g.acc.y), dx = Math.trunc(g.acc.x);
    if (dy || dx) { g.acc.y -= dy; g.acc.x -= dx; mouse('wheel', null, { dx, dy }); }
  }
}
function mouseUp(e, cancel) {
  if (!g.pts.has(e.pointerId)) return;
  g.pts.delete(e.pointerId);
  if (g.mode === 'pending' && !cancel) {
    clearTimeout(g.timer);
    let pos = g.start.e;
    const now = performance.now();
    if (g.lastTap && now - g.lastTap.t < 450 &&
      Math.hypot(pos.clientX - g.lastTap.e.clientX, pos.clientY - g.lastTap.e.clientY) < 30) pos = g.lastTap.e;
    mouse('click', pos, { b: 'left' });
    g.lastTap = { e: pos, t: now };
    g.mode = 'done';
  } else if (g.mode === 'drag') {
    mouse('up', e, { b: 'left' });
    g.mode = 'done';
  }
  if (g.pts.size === 0) { g.mode = null; clearTimeout(g.timer); }
}

const penActive = () => serverInfo.pen !== false;

canvas.addEventListener('pointerdown', (e) => {
  e.preventDefault();
  try { canvas.setPointerCapture(e.pointerId); } catch (_) { /* rien */ }
  if (e.pointerType === 'mouse') { mouse('down', e, { b: e.button === 2 ? 'right' : e.button === 1 ? 'middle' : 'left' }); return; }
  if (e.pointerType === 'pen' && penActive()) { sendPtr([ptrEvent('d', e)]); return; }
  if (inputMode === 'mouse' || e.pointerType === 'pen') { mouseDown(e); return; }
  sendPtr([ptrEvent('d', e)]);
});
canvas.addEventListener('pointermove', (e) => {
  if (e.pointerType === 'mouse') { mouse('move', e); return; }
  if (e.pointerType === 'pen' && penActive()) {
    const contact = (e.buttons & 1) || e.pressure > 0;
    sendPtr(coalesced(e).map((c) => ptrEvent(contact ? 'm' : 'h', c)));
    return;
  }
  if (inputMode === 'mouse' || e.pointerType === 'pen') { mouseMove(e); return; }
  sendPtr(coalesced(e).map((c) => ptrEvent('m', c)));
});
function end(kind) {
  return (e) => {
    if (e.pointerType === 'mouse') { if (kind === 'u') mouse('up', e, { b: e.button === 2 ? 'right' : e.button === 1 ? 'middle' : 'left' }); return; }
    if (e.pointerType === 'pen' && penActive()) { sendPtr([ptrEvent(kind, e)]); return; }
    if (inputMode === 'mouse' || e.pointerType === 'pen') { mouseUp(e, kind === 'c'); return; }
    sendPtr([ptrEvent(kind, e)]);
  };
}
canvas.addEventListener('pointerup', end('u'));
canvas.addEventListener('pointercancel', end('c'));
canvas.addEventListener('pointerleave', (e) => { if (e.pointerType === 'pen' && penActive()) sendPtr([ptrEvent('l', e)]); });
canvas.addEventListener('wheel', (e) => { e.preventDefault(); mouse('wheel', e, { dy: Math.round(-e.deltaY), dx: Math.round(e.deltaX) }); }, { passive: false });
document.addEventListener('contextmenu', (e) => e.preventDefault());

// ------------------------------------------------------------------ menu, plein écran, veille
const HELP = {
  touch: 'Comme un vrai écran tactile Windows : toucher = clic, glisser = défiler, appui long = clic droit, pincer = zoom.',
  mouse: 'Toucher = clic, glisser = glisser-déposer, deux doigts = molette, appui long = clic droit.',
};
function setMode(m, save = true) {
  inputMode = m;
  if (save) localStorage.setItem('psd.input', m);
  for (const b of $('modeSeg').children) b.classList.toggle('on', b.dataset.mode === m);
  $('modeHelp').textContent = HELP[m];
}
for (const b of $('modeSeg').children) b.addEventListener('click', () => setMode(b.dataset.mode));
setMode(inputMode, false);

let wakeLock = null;
async function keepAwake() {
  try { if ('wakeLock' in navigator && document.visibilityState === 'visible') wakeLock = await navigator.wakeLock.request('screen'); } catch (_) { /* refus */ }
}
async function goFullscreen() {
  try {
    if (!document.fullscreenElement) await document.documentElement.requestFullscreen({ navigationUI: 'hide' });
    if (screen.orientation && screen.orientation.lock) await screen.orientation.lock('landscape').catch(() => {});
  } catch (_) { /* refus */ }
  keepAwake();
}
$('go').addEventListener('click', () => { startOv.classList.add('hidden'); goFullscreen(); send({ t: 'refresh' }); });
$('handle').addEventListener('click', () => menu.classList.remove('hidden'));
$('btnClose').addEventListener('click', () => menu.classList.add('hidden'));
$('btnFull').addEventListener('click', () => {
  if (document.fullscreenElement) document.exitFullscreen(); else goFullscreen();
  menu.classList.add('hidden');
});
$('btnRefresh').addEventListener('click', () => { send({ t: 'refresh' }); menu.classList.add('hidden'); });
$('btnStats').addEventListener('click', () => {
  showStats = !showStats;
  localStorage.setItem('psd.stats', showStats ? '1' : '0');
  statsEl.classList.toggle('hidden', !showStats);
});
statsEl.classList.toggle('hidden', !showStats);

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') { keepAwake(); send({ t: 'refresh' }); }
});
// Empêche le geste « retour » d'Android de quitter la page.
history.pushState(null, '', location.href);
window.addEventListener('popstate', () => history.pushState(null, '', location.href));

connect();
