// The Aosu door camera (littlebot/doorcam, docs/DOORBELL.md): its live view on LittleBot's screen, opened on the
// Android phone with the Aosu app and mirrored. The parent's switch (off to start: LittleBot works that phone), by
// itself on a door alert and for which kinds, which paired phone has the app, the camera's name, Show and Close.

import { get, post, put } from '../api.js';
import { append, banner, button, clear, h, icon, switchRow, toast } from '../ui.js';

const KIND_LABELS = { doorbell: 'Doorbell presses', person: 'A person seen', package: 'A package seen', motion: 'Movement', vehicle: 'Cars', animal: 'Animals', other: 'Anything else' };
const AUTO_WHY = {
  auto_off: 'opening by itself is off', kind_off: 'that kind doesn’t open it', not_said: 'the alert wasn’t said (quiet hours, asleep or switched off)',
  talking: 'someone was talking to LittleBot', screen_busy: 'a video, game or another view had the screen', phone_in_use: 'someone was using the phone',
  locked: 'the phone was locked', no_phone: 'the phone didn’t answer on the Wi-Fi', asleep: 'LittleBot was asleep',
};
const OPENED = { camera: 'the camera’s live view', taps: 'the app, with your taps', app: 'the Aosu app (no camera name found)', as_it_was: 'Aosu as the phone showed it' };

export function doorcamPanel(app) {
  const body = h('div', { class: 'stack-sm' });
  let data = null;
  let shownKey = '';

  async function save(change, done) {
    const r = await app.act(() => put('/doorcam/settings', change), done || 'Saved.');
    if (r) { data = r; render(true); }
    return r !== null;
  }

  const enabled = switchRow({
    title: 'Allow the door camera',
    text: 'LittleBot opens the Aosu app’s live view on the phone below and shows that phone’s screen. Off until you switch it on.',
    onChange: (v) => save({ enabled: v }, v ? 'Door camera allowed.' : 'Door camera switched off.'),
  });
  const auto = switchRow({
    title: 'Show it by itself on a door alert',
    text: 'Only when the alert is said out loud, nobody is talking to LittleBot, nothing more important is on its screen, and nobody is using the phone.',
    onChange: (v) => save({ auto: v }),
  });
  const kindRows = {};
  const kindsBox = h('div', { class: 'stack-sm' });
  for (const [kind, label] of Object.entries(KIND_LABELS)) {
    kindRows[kind] = switchRow({ title: label, onChange: (v) => save({ auto_events: (data.auto_events || []).filter((k) => k !== kind).concat(v ? [kind] : []) }) });
    kindsBox.append(kindRows[kind].el);
  }
  const phoneSelect = h('select', { id: 'doorcam-phone' });
  phoneSelect.addEventListener('change', () => save({ phone: phoneSelect.value }));
  const cameraInput = h('input', { class: 'input', id: 'doorcam-camera', type: 'text', autocomplete: 'off', spellcheck: 'false', maxlength: 40, placeholder: 'e.g. Front Door (as named in the Aosu app)' });
  const saveCamera = button('Save', { kind: 'soft small', onClick: () => save({ camera: cameraInput.value.trim() }) });

  async function show() {
    const r = await app.act(() => post('/doorcam/show', {}));
    if (!r) return;
    data = r.status || data;
    if (r.ok) toast(r.already ? 'The door camera is on already.' : `On LittleBot’s screen: ${OPENED[r.opened] || 'the door camera'}.`, 'ok');
    else toast(r.detail || 'The door camera didn’t open.', 'error');
    render(true);
  }

  function nowBox() {
    if (!data.active) {
      const last = data.last;
      return last ? h('p', { class: 'muted small', text: `Last: ${Math.round(last.seconds || 0)} s (${last.source === 'auto' ? 'by itself' : `from the ${last.source}`}), closed: ${last.reason}.` }) : null;
    }
    const text = data.state === 'opening'
      ? 'The phone is opening the Aosu app…'
      : `Showing ${OPENED[data.opened] || 'the door camera'}${data.seconds_left != null ? ` (closes by itself in about ${Math.max(1, Math.round(data.seconds_left))} s)` : ''}.`;
    return h('div', { class: 'stack-sm' }, banner('info', 'camera', 'The door camera is on', text),
      h('div', { class: 'btn-row' }, button('Close the camera', { kind: 'danger-outline', iconName: 'square', onClick: async () => {
        const r = await app.act(() => post('/doorcam/close'), 'Closed; the face is back.');
        if (r) { data = r; render(true); }
      } })));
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
    enabled.set(data.enabled);
    auto.set(data.auto);
    for (const [kind, row] of Object.entries(kindRows)) row.set((data.auto_events || []).includes(kind));
    clear(phoneSelect);
    phoneSelect.append(h('option', { value: '', text: 'The paired phone that answers' }));
    for (const p of data.phones || []) phoneSelect.append(h('option', { value: p.guid || p.address, text: p.name || p.address }));
    phoneSelect.value = data.phone || '';
    if (document.activeElement !== cameraInput) cameraInput.value = data.camera || '';
    const la = data.last_auto;
    const problem = data.problem && data.problem !== 'disabled' ? data.problem_detail : null;
    append(body, [
      h('p', { class: 'muted', text: 'Aosu has no video stream LittleBot can read, so the Android phone that has the Aosu app opens the live view and LittleBot shows that phone’s screen (phone mirroring). The video stays on your Wi-Fi between the phone and LittleBot. Set-up: docs/DOORBELL.md.' }),
      data.available === false ? banner('info', 'info', 'Not available on this robot', data.detail || '') : null,
      enabled.el,
      problem ? banner('warn', 'alert', 'Not ready yet', problem) : null,
      nowBox(),
      data.enabled && !data.active ? h('div', { class: 'btn-row' }, button('Show the door camera now', { kind: 'primary', iconName: 'play', onClick: show })) : null,
      h('div', { class: 'field' }, h('label', { for: phoneSelect.id, text: 'The phone with the Aosu app' }), phoneSelect,
        h('span', { class: 'hint', text: 'Pair it first under Phone mirroring. Best: a phone that stays at home, plugged in, with no screen lock (LittleBot can’t unlock a PIN or fingerprint).' })),
      h('div', { class: 'field' }, h('label', { for: cameraInput.id, text: 'Camera to open' }), h('div', { class: 'row gap' }, cameraInput, saveCamera),
        h('span', { class: 'hint', text: 'Its name exactly as the Aosu app shows it. LittleBot taps that name on the app’s screen; empty: the app as it opens. A door alert opens the camera it names.' })),
      auto.el,
      h('h3', { class: 'small-head', text: 'Opened by itself for' }), kindsBox,
      la ? h('p', { class: 'muted small', text: `Last door alert: ${KIND_LABELS[la.kind] || la.kind}${la.camera ? ` · ${la.camera}` : ''}: ${la.why ? `not shown, ${AUTO_WHY[la.why] || la.why}` : 'shown'}.` }) : null,
      h('p', { class: 'muted small', text: `Say “Hey LittleBot, show me the front door” (or “close the door camera”). A view opened by an alert closes after ${Math.round(data.auto_seconds || 45)} s, one you asked for after ${data.max_minutes || 5} min (battery cameras run down while watched), and both when a video, game or STOP comes.` }),
    ]);
  }

  async function refresh() {
    try { data = await get('/doorcam'); } catch (e) { data = { error: e.message || 'The door camera isn’t available.' }; }
    render();
  }

  const el = h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, icon('camera'), 'Door camera (Aosu)')), body);
  refresh();
  const timer = setInterval(() => { if (!document.hidden && !el.contains(document.activeElement)) refresh(); }, 5000);
  return { el, destroy() { clearInterval(timer); } };
}
