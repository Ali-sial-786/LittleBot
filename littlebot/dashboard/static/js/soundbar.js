// Top-bar sound chips (every page): the robot's speaker volume and its microphone boost / level.
// Values come from `status.sound` in the regular status poll, so voice commands and the robot's own
// screen show up here too. Tapping a chip opens a small panel with a slider; slider writes are
// debounced and go to PUT /api/audio/settings (the same setting the Audio & devices page changes).

import { post, put } from './api.js';
import { button, h, s, setText, toast } from './ui.js';

const SEND_MS = 250;   // debounce for slider writes while dragging
const HOLD_MS = 2500;  // after a local change, ignore polled values this long (the poll may predate it)

const pct = (v) => `${Math.round((Number(v) || 0) * 100)}%`;
const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
let uid = 0;

/** Microphone RMS (0..1) -> meter fraction, on a dB scale (-60 dBFS .. -10 dBFS). */
function levelFraction(rms) {
  if (!(rms > 0)) return 0;
  const db = 20 * Math.log10(rms);
  return Math.max(0, Math.min(1, (db + 60) / 50));
}

const GLYPHS = {
  speaker: [['path', { d: 'M11 5 6.5 9H3.5v6h3L11 19z' }], ['path', { d: 'M15.5 9a4.5 4.5 0 0 1 0 6 M18.5 6a8.5 8.5 0 0 1 0 12' }]],
  speakerOff: [['path', { d: 'M11 5 6.5 9H3.5v6h3L11 19z' }], ['path', { d: 'M15.5 9.5l5 5 M20.5 9.5l-5 5' }]],
  mic: [['rect', { x: 9, y: 3, width: 6, height: 11, rx: 3 }], ['path', { d: 'M5.5 11a6.5 6.5 0 0 0 13 0 M12 17.5V21' }]],
  micOff: [['rect', { x: 9, y: 3, width: 6, height: 11, rx: 3 }], ['path', { d: 'M5.5 11a6.5 6.5 0 0 0 13 0 M12 17.5V21 M3.5 3.5l17 17' }]],
};

function glyph(name) {
  const el = s('svg', { viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true', focusable: 'false' });
  for (const [tag, attrs] of GLYPHS[name]) el.append(s(tag, attrs));
  return el;
}

function setGlyph(host, name) {
  if (host.dataset.glyph === name) return;
  host.dataset.glyph = name;
  host.replaceChildren(glyph(name));
}

/** Range input with a debounced writer; polled values never fight a finger that is still on it. */
function slider({ label, min, max, step, format, send }) {
  const id = `snd-${++uid}`;
  const input = h('input', { type: 'range', id, min, max, step, value: min });
  const out = h('output', { for: id, class: 'tnum' });
  let pressed = false, lastLocal = 0, timer = null, onLocal = null;
  const flush = () => { clearTimeout(timer); timer = null; send(Number(input.value)); };
  input.addEventListener('pointerdown', () => { pressed = true; });
  input.addEventListener('pointerup', () => { pressed = false; });
  input.addEventListener('pointercancel', () => { pressed = false; });
  input.addEventListener('input', () => {
    lastLocal = Date.now();
    out.textContent = format(Number(input.value));
    onLocal?.(Number(input.value));
    clearTimeout(timer);
    timer = setTimeout(flush, SEND_MS);
  });
  input.addEventListener('change', () => { lastLocal = Date.now(); pressed = false; flush(); });
  const el = h('div', { class: 'range' }, h('div', { class: 'range-head' }, h('label', { for: id, text: label }), out), input);
  return {
    el, input,
    onLocal(fn) { onLocal = fn; },
    held() { return pressed || timer !== null || Date.now() - lastLocal < HOLD_MS; },
    setMax(m) { if (String(input.max) !== String(m)) input.max = m; },
    set(v, { force = false } = {}) {
      if (v === null || v === undefined || (!force && this.held())) return;
      input.value = v;
      out.textContent = format(Number(v));
    },
    touch() { lastLocal = Date.now(); },
  };
}

export function soundBar(app) {
  let snd = null;          // last status.sound
  let lastAudible = null;  // volume to restore on unmute
  let open = null;         // 'speaker' | 'mic' | null

  // ---------------------------------------------------------------- chips
  const spkIcon = h('span', { class: 'chip-ico' });
  const spkNum = h('span', { class: 'chip-num', text: '–' });
  const micIcon = h('span', { class: 'chip-ico' });
  const micNum = h('span', { class: 'chip-num', text: '–' });
  const micBar = h('span');
  const micLevel = h('span', { class: 'chip-level', 'aria-hidden': 'true', hidden: true }, micBar);
  setGlyph(spkIcon, 'speaker');
  setGlyph(micIcon, 'mic');
  const spkPanelId = `snd-panel-${++uid}`;
  const micPanelId = `snd-panel-${++uid}`;
  const spkChip = h('button', { type: 'button', class: 'sound-chip', 'aria-haspopup': 'dialog', 'aria-expanded': 'false', 'aria-controls': spkPanelId, 'aria-label': 'Robot volume' }, spkIcon, spkNum);
  const micChip = h('button', { type: 'button', class: 'sound-chip', 'aria-haspopup': 'dialog', 'aria-expanded': 'false', 'aria-controls': micPanelId, 'aria-label': 'Microphone' }, micIcon, micNum, micLevel);
  const el = h('div', { class: 'sound-chips', role: 'group', 'aria-label': 'Sound', hidden: true }, spkChip, micChip);

  // One tap: LittleBot stops listening (the microphone off, as in Privacy: a voice chat ends, the wake word is
  // deaf), and one tap back. For talking near it without it answering, e.g. while filming a demo.
  const listenIcon = h('span', { class: 'chip-ico' });
  const listenText = h('span', { class: 'listen-text', text: 'Listening' });
  setGlyph(listenIcon, 'mic');
  const listenBtn = h('button', { type: 'button', class: 'listen-btn', hidden: true, 'aria-pressed': 'false', 'aria-label': 'LittleBot is listening. Tap to stop listening' }, listenIcon, listenText);
  listenBtn.addEventListener('click', () => setMic(snd?.mic_enabled === false));

  // ---------------------------------------------------------------- speaker panel
  const spkValue = h('span', { class: 'sound-pop-value tnum', 'aria-hidden': 'true' });
  const volume = slider({
    label: 'Speaker', min: 0, max: 1, step: 0.01, format: pct,
    send: (v) => write({ volume: v }),
  });
  volume.onLocal((v) => paintSpeaker(v));
  const muteBtn = button('Mute', { kind: 'soft small', iconName: 'speaker', onClick: () => toggleMute() });
  const capNote = h('p', { class: 'sound-note', hidden: true });
  const spkMissing = h('p', { class: 'sound-note', hidden: true, text: "LittleBot's speaker isn't available right now." });
  const video = slider({
    label: 'Videos', min: 0, max: 1, step: 0.05, format: pct,
    send: async (v) => { try { await post('/media/volume', { volume: v }); } catch (e) { toast(e.message, 'error'); } app.refresh(); },
  });
  video.el.hidden = true;
  const spkPanel = panel(spkPanelId, 'Robot volume', spkValue,
    volume.el, h('div', { class: 'sound-row' }, muteBtn), capNote, spkMissing, video.el,
    h('a', { class: 'sound-more', href: '#/devices', text: 'More in Audio & devices' }));

  // ---------------------------------------------------------------- microphone panel
  const micValue = h('span', { class: 'sound-pop-value tnum', 'aria-hidden': 'true' });
  const gain = slider({
    label: 'Microphone boost', min: 0.5, max: 4, step: 0.25, format: pct,
    send: (v) => write({ input_gain: v }),
  });
  gain.onLocal((v) => setText(micNum, pct(v)));
  const meterFill = h('span');
  const meter = h('div', { class: 'sound-meter', role: 'meter', 'aria-label': 'What the microphone hears', 'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': 0 }, meterFill);
  const meterNote = h('p', { class: 'sound-note' });
  const meterBox = h('div', { class: 'stack-sm' }, h('div', { class: 'range-head' }, h('span', { text: 'Hearing now' })), meter, meterNote);
  const micOffNote = h('p', { class: 'sound-off', hidden: true }, glyph('micOff'), h('span', { text: 'The microphone is off in Privacy. LittleBot cannot hear anything.' }));
  const micBtn = button('Turn microphone off', { kind: 'soft small', iconName: 'mic', onClick: () => setMic(!snd?.mic_enabled) });
  const micPanel = panel(micPanelId, 'Microphone', micValue,
    micOffNote, gain.el, meterBox, h('div', { class: 'sound-row' }, micBtn),
    h('p', { class: 'muted small', text: 'This is the microphone on LittleBot itself. To talk through this phone instead, use Talk on the Assistant page.' }),
    h('a', { class: 'sound-more', href: '#/assistant', text: 'Talk through this phone' }),
    h('a', { class: 'sound-more', href: '#/privacy', text: 'Microphone privacy' }));

  function panel(id, title, value, ...content) {
    const close = h('button', { type: 'button', class: 'btn ghost icon small', 'aria-label': 'Close' }, s('svg', { viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': 2, 'stroke-linecap': 'round', 'aria-hidden': 'true' }, s('path', { d: 'M6 6l12 12 M18 6 6 18' })));
    close.addEventListener('click', () => hide(true));
    const p = h('div', { class: 'sound-pop', id, role: 'dialog', 'aria-label': title, hidden: true },
      h('div', { class: 'sound-pop-head' }, h('h2', { text: title }), value, close), content);
    p.addEventListener('click', (e) => { if (e.target.closest('a.sound-more')) hide(false); });
    return p;
  }

  // ---------------------------------------------------------------- open / close
  function show(which) {
    if (open === which) { hide(true); return; }
    hide(false);
    open = which;
    const [chip, p, focusEl] = which === 'speaker' ? [spkChip, spkPanel, volume.input] : [micChip, micPanel, snd?.mic_enabled === false ? micBtn : gain.input];
    if (snd) render(snd, { force: true });
    p.hidden = false;
    chip.setAttribute('aria-expanded', 'true');
    focusEl.focus({ preventScroll: true });
  }
  function hide(returnFocus) {
    if (!open) return;
    const chip = open === 'speaker' ? spkChip : micChip;
    spkPanel.hidden = micPanel.hidden = true;
    spkChip.setAttribute('aria-expanded', 'false');
    micChip.setAttribute('aria-expanded', 'false');
    open = null;
    if (returnFocus) chip.focus({ preventScroll: true });
  }
  spkChip.addEventListener('click', () => show('speaker'));
  micChip.addEventListener('click', () => show('mic'));
  const onKey = (e) => { if (e.key === 'Escape' && open) { e.preventDefault(); hide(true); } };
  const onDown = (e) => {
    if (!open) return;
    const t = e.target;
    if (spkPanel.contains(t) || micPanel.contains(t) || spkChip.contains(t) || micChip.contains(t)) return;
    hide(false);
  };
  const onHash = () => hide(false);
  document.addEventListener('keydown', onKey);
  document.addEventListener('pointerdown', onDown);
  window.addEventListener('hashchange', onHash);

  // ---------------------------------------------------------------- writes
  async function write(body) {
    try {
      const r = await put('/audio/settings', body);
      if (r?.sound) render(r.sound);
    } catch (e) {
      toast(e.message || 'Could not change the sound.', 'error');
      volume.set(snd?.volume, { force: true });
      gain.set(snd?.input_gain, { force: true });
      if (snd) render(snd);
    }
    app.refresh();
  }
  function toggleMute() {
    const max = snd?.max_volume ?? 1;
    const muted = Number(volume.input.value) <= 0;
    const v = muted ? Math.min(max, lastAudible ?? max * 0.6) : 0;
    volume.set(v, { force: true });
    volume.touch();
    paintSpeaker(v);
    return write({ volume: v });
  }
  async function setMic(on) {
    try {
      listenBtn.disabled = true;
      await put('/privacy', { microphone_enabled: on });
      toast(on ? 'Listening again: say “Hey LittleBot”.' : 'Not listening: LittleBot can’t hear anything until you tap again.', 'ok');
    } catch (e) {
      toast(e.message || 'Could not change the microphone.', 'error');
    }
    listenBtn.disabled = false;
    app.refresh();
  }

  // ---------------------------------------------------------------- painting
  function paintSpeaker(v) {
    const avail = snd?.available !== false;
    const muted = avail && v <= 0;
    if (v > 0) lastAudible = v;
    setGlyph(spkIcon, muted || !avail ? 'speakerOff' : 'speaker');
    setText(spkNum, avail ? pct(v) : '–');
    setText(spkValue, avail ? (muted ? 'Muted' : pct(v)) : '–');
    spkChip.classList.toggle('off', muted || !avail);
    spkChip.setAttribute('aria-label', !avail ? 'Robot speaker not available' : muted ? 'Robot volume: muted. Change volume' : `Robot volume ${pct(v)}. Change volume`);
    const mb = muteBtn.querySelector('span');
    if (mb) setText(mb, muted ? 'Unmute' : 'Mute');
    muteBtn.setAttribute('aria-pressed', String(muted));
  }

  function render(d, { force = false } = {}) {
    snd = d;
    const avail = d.available !== false;
    const max = num(d.max_volume) ?? 1;
    volume.setMax(max);
    const vol = num(d.volume) ?? 0;
    volume.set(vol, { force });
    paintSpeaker(volume.held() && !force ? Number(volume.input.value) : vol);
    volume.input.disabled = !avail;
    muteBtn.disabled = !avail;
    spkMissing.hidden = avail;
    capNote.hidden = !(max < 1);
    setText(capNote, `Capped at ${pct(max)} for little ears.`);

    const micOn = d.mic_enabled !== false;
    const g = num(d.input_gain) ?? 1;
    gain.setMax(num(d.input_gain_max) ?? 4);
    gain.input.min = num(d.input_gain_min) ?? 0.5;
    gain.set(g, { force });
    const shownGain = gain.held() && !force ? Number(gain.input.value) : g;
    setGlyph(micIcon, micOn ? 'mic' : 'micOff');
    setGlyph(listenIcon, micOn ? 'mic' : 'micOff');
    setText(listenText, micOn ? 'Listening' : 'Not listening');
    listenBtn.classList.toggle('off', !micOn);
    listenBtn.setAttribute('aria-pressed', String(!micOn));
    listenBtn.setAttribute('aria-label', micOn ? 'LittleBot is listening. Tap to stop listening' : 'LittleBot is not listening. Tap to listen again');
    setText(micNum, micOn ? pct(shownGain) : 'Off');
    setText(micValue, micOn ? pct(shownGain) : 'Off');
    micChip.classList.toggle('off', !micOn);
    const level = num(d.mic_level);
    const live = micOn && !!d.listening && level !== null;
    const frac = live ? levelFraction(level) : 0;
    micLevel.hidden = !live;
    micBar.style.width = `${Math.round(frac * 100)}%`;
    meterFill.style.width = `${Math.round(frac * 100)}%`;
    meter.setAttribute('aria-valuenow', String(Math.round(frac * 100)));
    const idle = d.wake === 'listening' ? 'Waiting for “Hey LittleBot”. The bar moves once it is listening to someone.'
      : d.wake === 'disabled' ? 'The wake word is switched off: LittleBot only listens when you start a chat.'
        : d.wake === 'unavailable' ? 'The wake word isn’t working on this robot right now.'
          : 'LittleBot is not in a conversation right now.';
    setText(meterNote, !micOn ? '' : live ? 'LittleBot is listening.' : idle);
    micChip.setAttribute('aria-label', micOn ? `Microphone boost ${pct(shownGain)}${live ? ', listening' : ''}. Change microphone` : 'Microphone off (privacy). Change microphone');
    micOffNote.hidden = micOn;
    gain.el.hidden = !micOn;
    meterBox.hidden = !micOn;
    const mbt = micBtn.querySelector('span');
    if (mbt) setText(mbt, micOn ? 'Turn microphone off' : 'Turn microphone on');
    micBtn.classList.toggle('primary', !micOn);
    micBtn.classList.toggle('soft', micOn);
  }

  function renderVideo(st) {
    const mv = num(st?.media?.volume);
    const on = mv !== null && st?.settings?.media_enabled !== false;
    video.el.hidden = !on;
    if (on) video.set(mv);
  }

  return {
    el,
    listen: listenBtn,
    panels: [spkPanel, micPanel],
    update(st) {
      const d = st?.sound;
      el.hidden = !d;
      listenBtn.hidden = !d;
      if (!d) { hide(false); return; }
      render(d);
      renderVideo(st);
    },
    destroy() {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('pointerdown', onDown);
      window.removeEventListener('hashchange', onHash);
    },
  };
}
