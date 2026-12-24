// LittleBot's own screen, live (littlebot/face/screencast.py): what it is showing while you talk to it. One
// request per picture; the robot answers when the screen has changed (or after ~2 s with "nothing new"), so a
// still screen costs almost nothing. Pictures are only made while this panel is open and the tab is showing.
// Only what LittleBot draws is in it (face, cards, games): a video or the browser are other windows on its screen.

import { button, h, icon, setText } from '../ui.js';

const SHOW_KEY = 'littlebot.screen.show';
const TIMEOUT_MS = 8000;

export function screenPanel() {
  let on = false;
  let alive = true;
  let seq = 0;
  let inflight = null;
  let loop = null;

  // drawn on a canvas: the page's content policy doesn't let it show a picture from memory in an <img>
  const img = h('canvas', { class: 'screen-live-img', width: 1024, height: 600, role: 'img', 'aria-label': 'LittleBot’s screen, live', hidden: true });
  const note = h('p', { class: 'muted small', text: '' });
  const frame = h('div', { class: 'screen-live', hidden: true }, img, note);
  const toggle = button('Show LittleBot’s screen', { kind: 'soft', iconName: 'eye', onClick: () => set(!on) });
  const el = h('section', { class: 'card' },
    h('div', { class: 'card-head' }, h('h2', {}, icon('eye'), 'LittleBot’s screen')),
    frame, h('div', { class: 'btn-row' }, toggle));

  function label() {
    const span = toggle.querySelector('span:last-child');
    if (span) setText(span, on ? 'Hide the screen' : 'Show LittleBot’s screen');
    toggle.setAttribute('aria-pressed', on ? 'true' : 'false');
  }

  function say(text) { setText(note, text || ''); note.hidden = !text; }

  async function run() {
    let failures = 0;
    while (alive && on && !document.hidden) {
      inflight = new AbortController();
      const timer = setTimeout(() => inflight && inflight.abort(), TIMEOUT_MS);
      try {
        const res = await fetch(`/api/screencast/frame?after=${seq}`, { credentials: 'same-origin', cache: 'no-store', signal: inflight.signal });
        clearTimeout(timer);
        if (res.status === 401) { say('Sign in again to see the screen.'); break; }
        if (res.status === 404) { say('This LittleBot needs an update to show its screen here.'); break; }
        const n = Number(res.headers.get('X-Frame-Seq'));
        if (Number.isFinite(n)) seq = n;
        if (res.status === 200) {
          const blob = await res.blob();
          if (!alive || !on) break;
          const bmp = await createImageBitmap(blob);
          if (img.width !== bmp.width || img.height !== bmp.height) { img.width = bmp.width; img.height = bmp.height; }
          img.getContext('2d').drawImage(bmp, 0, 0);
          if (bmp.close) bmp.close();
          img.hidden = false;
          say('');
        } else if (res.headers.get('X-Screen') === 'off') {
          say('LittleBot’s screen is off (it is asleep).');
          await new Promise((r) => setTimeout(r, 1500));
        } else if (img.hidden) {
          say('Waiting for LittleBot’s screen… (it needs its own display running)');
        }
        failures = 0;
      } catch {
        clearTimeout(timer);
        if (!alive || !on) break;
        failures += 1;
        say('Can’t reach LittleBot right now; trying again.');
        await new Promise((r) => setTimeout(r, Math.min(5000, 500 * failures)));
      }
    }
    loop = null;
  }

  function start() { if (!loop && alive && on && !document.hidden) loop = run(); }

  function set(v) {
    on = !!v;
    try { localStorage.setItem(SHOW_KEY, on ? '1' : '0'); } catch { /* private mode */ }
    frame.hidden = !on;
    label();
    if (on) { seq = 0; start(); } else if (inflight) inflight.abort();
  }

  const onVisibility = () => { if (document.hidden) { if (inflight) inflight.abort(); } else start(); };
  document.addEventListener('visibilitychange', onVisibility);
  let remembered = false;
  try { remembered = localStorage.getItem(SHOW_KEY) === '1'; } catch { /* private mode */ }
  set(remembered);

  return {
    el,
    destroy() {
      alive = false;
      document.removeEventListener('visibilitychange', onVisibility);
      if (inflight) inflight.abort();
    },
  };
}
