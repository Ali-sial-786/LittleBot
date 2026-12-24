// Home cameras (littlebot/homecams, docs/HOME_CAMERAS.md): cameras that stream on the home network (RTSP, like the
// garage's Eufy) shown full screen on LittleBot's screen. Set up? (the one command to run on the robot), Show (one
// button per camera), Close, the parent's switch and the sound switch. A camera's password never comes here.

import { get, post, put } from '../api.js';
import { append, banner, button, clear, h, icon, switchRow, toast } from '../ui.js';

export function homecamsPanel(app) {
  const body = h('div', { class: 'stack-sm' });
  let data = null;
  let shownKey = '';

  const enabled = switchRow({
    title: 'Allow the home cameras',
    text: 'A camera’s live picture on LittleBot’s screen when someone asks (“show me the garage camera”).',
    onChange: async (v) => {
      const r = await app.act(() => put('/homecams/settings', { enabled: v }), v ? 'Home cameras allowed.' : 'Home cameras switched off.');
      if (r) { data = r; render(true); }
      return r !== null;
    },
  });

  const sound = switchRow({
    title: 'Camera sound',
    text: 'The camera’s sound through LittleBot’s speaker while it shows (starts with the next view).',
    onChange: async (v) => {
      const r = await app.act(() => put('/homecams/settings', { sound: v }), v ? 'Sound on.' : 'Sound off.');
      if (r) { data = r; render(true); }
      return r !== null;
    },
  });

  async function act(fn, done) {
    const r = await app.act(fn, done);
    if (r) { data = r.status || r; render(true); }
    return r;
  }

  async function show(camera) {
    const r = await app.act(() => post('/homecams/show', camera ? { camera } : {}));
    if (!r) return;
    data = r.status || data;
    if (r.ok) toast(`${r.camera || 'The camera'} is coming up on LittleBot’s screen.`, 'ok');
    else toast(r.detail || 'The camera didn’t open.', 'error');
    render(true);
  }

  function setupBox() {
    const cmd = data.setup_command || 'cd ~/LittleBot && .venv/bin/python scripts/setup_camera.py';
    return h('div', { class: 'stack-sm' },
      banner(data.problem ? 'warn' : 'info', data.problem ? 'alert' : 'info', data.problem ? 'The cameras file has a problem' : 'No camera yet',
        data.problem ? `${data.problem}.` : 'Run this once in a terminal on LittleBot. It asks for the camera’s address, the stream’s username and password, and tries the picture before it saves:'),
      h('pre', { class: 'json', text: cmd }),
      button('Copy the command', { kind: 'soft', small: true, onClick: async () => {
        try { await navigator.clipboard.writeText(cmd); toast('Copied.', 'ok'); } catch { toast('Select the command and copy it.', 'info'); }
      } }),
      h('p', { class: 'muted small', text: 'Eufy: in the Eufy Security app, the camera’s Settings, Storage, NAS (RTSP): on, Continuous, Digest. The address it shows (rtsp://…) goes into the command above.' }));
  }

  function nowBox() {
    if (!data.active) {
      const last = data.last;
      return last ? h('p', { class: 'muted small', text: `Last: ${last.camera}, ${Math.round(last.seconds || 0)} s, closed: ${last.reason}.` }) : null;
    }
    const text = data.state === 'starting'
      ? `Waiting for the picture from ${data.camera}…`
      : `Showing ${data.camera} on LittleBot’s screen${data.minutes_left != null ? ` (closes by itself in about ${Math.max(1, Math.round(data.minutes_left))} min)` : ''}.`;
    return h('div', { class: 'stack-sm' }, banner('info', 'camera', 'A camera is on', text),
      h('div', { class: 'btn-row' }, button('Close the camera', { kind: 'danger-outline', iconName: 'square', onClick: () => act(() => post('/homecams/close'), 'Closed; the face is back.') })));
  }

  function camerasBox() {
    const cams = data.cameras || [];
    if (!cams.length) return null;
    return h('div', { class: 'stack-sm' },
      h('div', { class: 'btn-row' }, cams.map((c) => button(`Show ${c.name}`, { kind: 'primary', iconName: 'play', onClick: () => show(c.name) }))),
      h('p', { class: 'muted small', text: `Cameras: ${cams.map((c) => `${c.name}${c.host ? ` (${c.host})` : ''}`).join(', ')}. To add or change one, run the command again: ${data.setup_command || ''}` }));
  }

  function render(force) {
    const key = JSON.stringify(data);
    if (key === shownKey && !force) return;
    shownKey = key;
    clear(body);
    if (!data || data.error) {
      body.append(h('p', { class: 'muted', text: (data && data.error) || 'Loading…' }));
      return;
    }
    enabled.el.querySelector('input').checked = !!data.enabled;
    sound.el.querySelector('input').checked = !!data.sound;
    const names = (data.cameras || []).map((c) => c.name.toLowerCase());
    append(body, [
      enabled.el,
      data.available === false ? banner('info', 'info', 'Not available on this robot', data.detail || '') : null,
      data.set_up === false ? setupBox() : null,
      data.set_up && data.player === false ? banner('warn', 'alert', 'ffplay is missing', 'Install it on LittleBot with: sudo apt install ffmpeg') : null,
      nowBox(),
      data.set_up ? camerasBox() : null,
      sound.el,
      h('p', { class: 'muted small', text: `Say “Hey LittleBot, show me the ${names[0] || 'garage'} camera” (or “close the camera”). It closes by itself after ${data.max_minutes ? `${data.max_minutes} minutes` : 'never (config homecams.max_minutes is 0)'}, and when a video, game or STOP comes. The picture comes straight from the camera over your home network.` }),
    ]);
  }

  async function refresh() {
    try { data = await get('/homecams'); } catch (e) { data = { error: e.message || 'The home cameras aren’t available.' }; }
    render();
  }

  const el = h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, icon('camera'), 'Home cameras')), body);
  refresh();
  const timer = setInterval(() => { if (!document.hidden && !el.contains(document.activeElement)) refresh(); }, 5000);
  return { el, destroy() { clearInterval(timer); } };
}
