// LittleBot's deep sleep (littlebot/app/deep_sleep.py): everything is off but this dashboard, which wakes it up again.
// While it lasts this page takes the place of all the others (app.js), also while LittleBot is on its way there or back.

import { post } from './api.js';
import { append, button, clear, confirmDialog, fmtDuration, h, icon, miniFace, setText } from './ui.js';

const LONG_S = 90; // on its way for this long: something may be wrong
const ANSWER_S = 12; // LittleBot has this long to begin with what it was asked for

/** Ask first, then send LittleBot into deep sleep. */
export async function askDeepSleep(app) {
  const ok = await confirmDialog({
    title: 'Send LittleBot into deep sleep?', confirm: 'Deep sleep',
    body: [
      'Everything goes off except this dashboard. The battery lasts much longer, and fills up even with a weak charger.',
      'Until you wake it up there is no “Hey LittleBot”, no reminders or timers, no doorbell, no cameras and no recordings.',
      'You wake it up right here, also when you are away from home. Nothing else does (except switching it off and on).',
    ],
  });
  if (!ok) return;
  const res = await app.act(() => post('/deep-sleep', { confirm: true }));
  if (res?.ok) app.deepSleep(res.deep_sleep);
}

/** What the charger gives and LittleBot uses, in a few words ("" when nothing measures it). */
export function powerWords(p) {
  const watts = (v) => `${Number(v).toFixed(1)} W`;
  if (p?.uses_watts == null) return '';
  return p.power_in && p.input_watts != null
    ? `Uses ${watts(p.uses_watts)} · the charger gives ${watts(p.input_watts)}` : `Uses ${watts(p.uses_watts)}`;
}

/**
 * The page. ``update(state, status)``: LittleBot's own word (deep_sleep_view() in littlebot/app/robot.py; null: it says
 * it is awake) and the last status. Returns 'awake' once it is, 'failed' when it never fell asleep, else ''.
 */
export function deepSleepPage(app) {
  let phase = '';
  let since = 0;
  const seconds = () => (Date.now() - since) / 1000;
  const face = miniFace({ expression: 'sleepy', size: 148, closed: true, label: 'LittleBot is asleep' });
  const title = h('h1');
  const text = h('p', { class: 'muted' });
  const battery = h('div', { class: 'card stack-sm', hidden: true });
  const notes = h('div', { class: 'stack-sm' });
  const busy = h('div', { class: 'busy-dots', 'aria-hidden': 'true' }, h('span'), h('span'), h('span'));
  const wake = button('Wake up', { kind: 'primary block big', iconName: 'sun', onClick: async () => {
    wake.disabled = true;
    const res = await app.act(() => post('/deep-sleep/wake', {}));
    wake.disabled = false;
    if (res?.ok) { enter('waking'); app.refresh(); }
  } });
  const small = h('p', { class: 'footnote', text: 'Only this dashboard wakes LittleBot up (or switching it off and on). “Hey LittleBot”, reminders, timers, the doorbell and the cameras wait until then.' });
  const offline = h('div', { class: 'offline-bar', role: 'alert', hidden: true, text: "Can't reach LittleBot right now - retrying…" });
  const el = h('main', { class: 'auth deep-sleep' }, offline, h('div', { class: 'auth-card' },
    h('div', { class: 'logo', 'aria-live': 'polite' }, face, title, text), busy, battery, notes, wake, small));
  let last = null;

  function enter(next) {
    if (next === phase) return;
    phase = next;
    since = Date.now();
    draw();
  }

  function draw() {
    const name = app.session?.robot_name || 'LittleBot';
    const asleep = phase === 'asleep';
    const opening = phase === 'waking';
    face.update(opening ? 'happy' : 'sleepy', null, !opening);
    setText(title, asleep ? `${name} is in deep sleep` : opening ? `${name} is waking up…` : `${name} is falling asleep…`);
    const at = last?.since ? new Date(last.since * 1000) : null;
    const when = at && `since ${at.toDateString() === new Date().toDateString() ? '' : `${at.toLocaleDateString([], { weekday: 'long' })}, `}${at.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`;
    setText(text, asleep ? (when ? `${when[0].toUpperCase()}${when.slice(1)}` : '') : 'This takes about half a minute.');
    busy.hidden = asleep;
    wake.hidden = !asleep;
    small.hidden = opening;
    document.title = `${asleep ? 'Deep sleep' : opening ? 'Waking up' : 'Falling asleep'} · LittleBot`;
    drawBattery();
    clear(notes);
    if (asleep && last?.why === 'battery') note('The battery was empty and the charger is too weak, so LittleBot went into deep sleep by itself.');
    if (asleep && last?.usb_why_on) note(`Its speaker, microphone, camera and screen still have power: ${last.usb_why_on}.`);
    if (!asleep && seconds() > LONG_S) note(`This takes longer than it should. ${name} may be out of reach: look at its Wi-Fi, or switch it off and on.`);
  }

  function note(words) { notes.append(h('p', { class: 'muted center', text: words })); }

  function drawBattery() {
    const p = app.status?.power || {};
    battery.hidden = phase !== 'asleep' || !p.fitted || p.percent == null;
    if (battery.hidden) return;
    const low = p.percent <= (p.settings?.low_percent ?? 20) && !p.plugged_in;
    const state = p.charged ? 'Charged' : p.weak_charger ? 'Charger too weak' : p.charging ? 'Charging' : p.power_in ? 'Plugged in' : 'On battery';
    const when = p.charging && p.time_to_full_minutes != null ? `Full in about ${fmtDuration(p.time_to_full_minutes * 60)}`
      : !p.plugged_in && p.time_left_minutes != null ? `About ${fmtDuration(p.time_left_minutes * 60)} left` : '';
    const words = powerWords(p);
    const bar = h('span');
    bar.style.width = `${Math.max(0, Math.min(100, p.percent))}%`;
    append(clear(battery), [
      h('div', { class: 'row between' }, h('div', { class: 'battery-big tnum', text: `${p.percent}%` }),
        h('span', { class: `badge ${p.plugged_in ? 'ok' : low || p.weak_charger ? 'warn' : ''}` }, icon(p.charging ? 'batteryCharging' : 'battery'), state)),
      h('div', { class: `progress ${low ? 'warn' : ''}`, role: 'progressbar', 'aria-label': 'Battery level', 'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': p.percent }, bar),
      when ? h('p', { class: 'muted', text: when }) : null,
      words ? h('p', { class: 'muted', text: `${words}${last?.watts_before != null ? ` (awake it used ${Number(last.watts_before).toFixed(1)} W)` : ''}` }) : null,
      low && !p.power_in ? h('p', { class: 'muted', text: 'It switches itself off when the battery is empty. Then the dashboard can’t wake it up any more.' }) : null]);
  }

  return {
    el,
    get asleep() { return phase === 'asleep'; },
    setOnline(ok) { offline.hidden = ok || phase !== 'asleep'; },
    tick() { if (phase !== 'asleep') draw(); }, // no answer yet: it is starting again
    update(now) {
      if (!now) {
        if (phase === 'falling_asleep') return seconds() > ANSWER_S ? 'failed' : ''; // (it hasn't begun yet)
        return 'awake';
      }
      last = now;
      // Just asked to wake up, and it says it is asleep: it begins in a moment.
      if (!(phase === 'waking' && now.state === 'asleep' && seconds() < ANSWER_S)) enter(now.state);
      draw();
      return '';
    },
  };
}
