// Home: live status, STOP, sleep/wake, caregiver prompt, current activity and video, battery, devices, system.

import { get, post, put } from '../api.js';
import {
  append, banner, button, cameraState, clear, deviceState, fmtAge, fmtClock, fmtDuration, h, heldText, icon, miniFace, setText,
  stateLabel, switchRow, titleCase,
} from '../ui.js';
import { askDeepSleep, powerWords } from '../deepsleep.js';

// The battery card's warnings (littlebot/power health flags), most serious first.
const BATTERY_WARNINGS = [
  ['too_hot', 'danger', 'Battery too hot', 'LittleBot is shutting down to cool off. Unplug the charger and let it cool down.'],
  ['critical', 'danger', 'Battery empty', 'LittleBot says goodbye and shuts down cleanly. Plug the charger in.'],
  ['weak_charger', 'warn', 'Plugged in, but the battery still goes down', 'The charger gives less power than LittleBot uses. It needs a USB-C fast charger (Power Delivery, 45 W or more), plugged into the socket of the battery board. Until then, a deep sleep lets the battery fill up.'],
  ['cold', 'danger', 'Charging in the cold', 'The battery is below 0 °C: unplug the charger and let LittleBot warm up first.'],
  ['hot', 'warn', 'Battery is hot', 'Check that LittleBot is not covered or in the sun. It shuts down by itself at 60 °C.'],
  ['low', 'warn', 'Battery low', 'Please plug the charger in soon.'],
  ['monitor_lost', 'warn', 'Battery monitor not answering', 'Check the battery monitor’s USB plug. LittleBot keeps looking for it.'],
  ['cell_imbalance', 'warn', 'Cells out of balance', 'The two cells differ by more than 0.15 V. Charge fully; if it stays, check the pack.'],
];

function stat(label, iconName) {
  const value = h('div', { class: 'value', text: '–' });
  return { el: h('div', { class: 'stat' }, h('div', { class: 'label' }, icon(iconName), label), value), value };
}

function device(name, iconName) {
  const state = h('div', { class: 'state', text: '…' });
  const el = h('div', { class: 'device off' }, h('div', { class: 'ico' }, icon(iconName)), h('div', { class: 'meta' }, h('div', { class: 'name', text: name }), state));
  return { el, set(cls, label) { el.className = `device ${cls}`; setText(state, label); } };
}

// Where a problem can be put right (littlebot/core/health.py, Problem.page).
const HELP_PAGES = { assistant: 'Assistant', camera: 'Camera & drive', devices: 'Audio & devices', keys: 'Keys', privacy: 'Privacy', settings: 'Settings' };

const STEP_KIND = { note: 'Tip for you', song: 'Sing along', sing: 'Sing along', say: 'LittleBot says', prompt: 'Your turn', wait: 'Waiting' };

export default {
  mount(view, app) {
    // ---------- prompt
    const promptText = h('p', { class: 'prompt-text' });
    const promptOpts = h('div', { class: 'btn-row fill' });
    const promptCard = h('section', { class: 'card prompt span-2', hidden: true, 'aria-live': 'assertive' },
      h('div', { class: 'prompt-label' }, icon('person'), 'LittleBot is asking you'), promptText, promptOpts);
    let promptKey = '';

    // ---------- hero
    const bigFace = miniFace({ expression: 'neutral', size: 120, label: 'LittleBot face' });
    const nameEl = h('h1');
    const stateEl = h('div', { class: 'state-big' });
    const sinceEl = h('p', { class: 'muted' });
    const sleepBtn = h('button', { type: 'button', class: 'btn soft' });
    sleepBtn.addEventListener('click', async () => {
      sleepBtn.disabled = true;
      const asleep = app.status?.state?.state === 'SLEEPING';
      await app.act(() => post(asleep ? '/wake' : '/sleep'), asleep ? 'Good morning, LittleBot!' : 'Night night, LittleBot.');
      sleepBtn.disabled = false;
    });
    const hero = h('section', { class: 'card' },
      h('div', { class: 'face-hero' }, bigFace, h('div', { class: 'who' }, nameEl, stateEl, sinceEl)),
      h('div', { class: 'btn-row mt-2' }, sleepBtn));

    // ---------- stop
    const stopCard = h('section', { class: 'card' },
      h('button', { type: 'button', class: 'stop-big', onclick: () => app.stopEverything() },
        icon('stop'), h('span', {}, 'STOP', h('small', { text: 'Activity, video, speech and motion' }))),
      h('p', { class: 'muted mt-2 center', text: 'The red STOP button at the top is always there too.' }));

    // ---------- activity
    const actBody = h('div', { class: 'running' });
    const actCard = h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, icon('shapes'), 'Activity')), actBody);
    let suggestions = null;
    let actKey = '';

    // ---------- media
    const mediaBody = h('div', { class: 'stack-sm' });
    const mediaCard = h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, icon('film'), 'Video')), mediaBody);
    let mediaKey = '';

    // ---------- battery
    const batBody = h('div', { class: 'stack-sm' });
    const batShow = button('Show on LittleBot', { kind: 'soft small', iconName: 'eye', onClick: () => app.act(() => post('/power/show'), 'LittleBot shows its battery for a moment.') });
    batShow.hidden = true;
    const batCard = h('section', { class: 'card battery-card' }, h('div', { class: 'card-head' }, h('h2', {}, icon('battery'), 'Battery'), batShow), batBody);
    let batKey = '';
    let batSettings = null;

    // ---------- devices
    const dev = {
      camera: device('Camera', 'camera'), mic: device('Microphone', 'mic'), speaker: device('Speaker', 'speaker'),
      cloud: device('Cloud AI', 'cloud'), motion: device('Motion', 'robot'), person: device('Presence', 'person'),
    };
    const devCard = h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, icon('shield'), 'Devices & privacy'),
      h('a', { href: '#/privacy', class: 'btn ghost small' }, 'Privacy', icon('chevron'))),
    h('div', { class: 'devices' }, Object.values(dev).map((d) => d.el)));

    // ---------- system
    const st = {
      cpu: stat('CPU', 'cpu'), mem: stat('Memory', 'memory'), temp: stat('Temperature', 'thermo'),
      up: stat('Running for', 'clock'), mode: stat('Mode', 'zap'), age: stat('Child age', 'user'),
    };
    const sysCard = h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, icon('cpu'), 'System')),
      h('div', { class: 'stats' }, Object.values(st).map((x) => x.el)));

    // ---------- something is wrong with LittleBot itself (littlebot/core/health.py)
    const helpBody = h('div', { class: 'stack-sm' });
    const helpCard = h('section', { class: 'card span-2', id: 'needs-help', hidden: true, 'aria-live': 'polite' },
      h('div', { class: 'card-head' }, h('h2', {}, icon('alert'), 'LittleBot needs your help')), helpBody);
    let helpKey = '';

    view.append(h('div', { class: 'grid two' }, promptCard, helpCard, hero, stopCard, actCard, mediaCard, batCard, devCard, sysCard));

    get(`/activities`).then((res) => { suggestions = res; actKey = ''; if (app.status) renderActivity(app.status); }).catch(() => { suggestions = { items: [] }; });

    function renderHelp(s) {
      const problems = s.health?.problems || [];
      const key = JSON.stringify(problems);
      if (key === helpKey) return;
      helpKey = key;
      helpCard.hidden = !problems.length;
      clear(helpBody);
      for (const p of problems) {
        const box = banner(p.level === 'bad' ? 'danger' : 'warn', 'alert', p.title, p.fix);
        append(box.lastChild, [
          p.detail ? h('span', { class: 'muted found', text: `Found: ${p.detail}` }) : null,
          HELP_PAGES[p.page] ? h('a', { href: `#/${p.page}`, class: 'btn soft small mt-2', text: `Open ${HELP_PAGES[p.page]}` }) : null]);
        helpBody.append(box);
      }
    }

    function renderPrompt(s) {
      const p = s.activities?.prompt;
      const key = p ? `${p.prompt_id}|${p.text}|${(p.options || []).join(',')}` : '';
      if (key === promptKey) return;
      promptKey = key;
      promptCard.hidden = !p;
      if (!p) return;
      setText(promptText, p.text || 'Please respond');
      clear(promptOpts);
      const opts = (p.options && p.options.length ? p.options : ['done', 'skip']).slice(0, 6);
      opts.forEach((opt, i) => {
        promptOpts.append(button(titleCase(opt), {
          kind: i === 0 ? 'primary big' : 'soft big',
          onClick: () => app.act(() => post('/activities/respond', { response: opt, prompt_id: p.prompt_id ?? null }), 'Thanks! LittleBot will carry on.'),
        }));
      });
    }

    function renderActivity(s) {
      const a = s.activities || {};
      const unavailable = a.status === 'unavailable';
      const key = unavailable ? 'na' : a.running ? `run|${a.id}|${a.paused}|${a.step_index}|${a.step_kind}|${a.step_text}` : `idle|${suggestions ? 1 : 0}`;
      if (key === actKey) return;
      actKey = key;
      clear(actBody);
      if (unavailable) {
        actBody.append(h('p', { class: 'muted', text: 'The activities engine is not available right now.' }));
        return;
      }
      if (a.running) {
        const total = Number(a.total_steps) || 0;
        const idx = Number(a.step_index) || 0;
        const bar = h('span');
        bar.style.width = total ? `${Math.min(100, ((idx + 1) / total) * 100)}%` : '0%';
        append(actBody, [
          h('div', { class: 'row between' }, h('h3', { text: a.name || 'Activity' }), a.paused ? h('span', { class: 'badge warn', text: 'Paused' }) : h('span', { class: 'badge ok', text: 'Playing' })),
          total ? h('div', { class: 'stack-sm' }, h('div', { class: 'progress' }, bar), h('span', { class: 'muted', text: `Step ${Math.min(idx + 1, total)} of ${total}` })) : null,
          a.step_text ? h('div', {}, STEP_KIND[a.step_kind] ? h('div', { class: 'muted', text: STEP_KIND[a.step_kind] }) : null, h('p', { class: 'step', text: a.step_text })) : null,
          h('div', { class: 'btn-row' },
            a.paused
              ? button('Resume', { kind: 'primary', iconName: 'play', onClick: () => app.act(() => post('/activities/resume')) })
              : button('Pause', { kind: 'soft', iconName: 'pause', onClick: () => app.act(() => post('/activities/pause')) }),
            button('Stop activity', { kind: 'danger-outline', iconName: 'square', onClick: () => app.act(() => post('/activities/stop'), 'Activity stopped.') }))]);
        return;
      }
      actBody.append(h('p', { class: 'muted', text: 'Nothing running. Pick something to play together:' }));
      const items = (suggestions?.items || []).filter((i) => i.enabled !== false);
      const picks = [...items.filter((i) => i.favourite), ...items.filter((i) => !i.favourite && i.suitable_now)].slice(0, 3);
      if (picks.length) {
        actBody.append(h('div', { class: 'stack-sm' }, picks.map((i) => h('div', { class: 'row between nowrap' },
          h('div', { class: 'grow' }, h('strong', { text: i.name }), h('div', { class: 'muted', text: [i.age_label, titleCase(i.category)].filter(Boolean).join(' · ') })),
          button('Start', { kind: 'primary small', iconName: 'play', onClick: () => app.act(() => post(`/activities/${encodeURIComponent(i.id)}/start`), `Starting ${i.name}`) })))));
      }
      actBody.append(h('a', { href: '#/activities', class: 'btn soft' }, 'Browse all activities', icon('chevron')));
    }

    function renderMedia(s) {
      const m = s.media || {};
      const unavailable = m.status === 'unavailable' || m.state === 'unavailable';
      const used = m.daily_used_seconds, limit = m.daily_limit_seconds;
      const held = m.held ? `${m.held.chat_active}|${Math.ceil((m.held.stops_in_seconds || 0) / 30)}` : '';
      const key = unavailable ? 'na' : `${m.state}|${m.item?.id}|${Math.floor((used || 0) / 30)}|${limit}|${held}`;
      if (key === mediaKey) return;
      mediaKey = key;
      clear(mediaBody);
      if (unavailable) {
        mediaBody.append(h('p', { class: 'muted', text: 'The video player is not available right now.' }));
        return;
      }
      const active = m.state === 'playing' || m.state === 'paused' || m.state === 'loading';
      if (active) {
        mediaBody.append(
          h('div', { class: 'row between' }, h('strong', { text: m.item?.title || 'Video' }), h('span', { class: `badge ${m.state === 'paused' ? 'warn' : 'ok'}`, text: titleCase(m.state) })),
          m.held ? h('p', { class: 'muted', text: heldText(m.held) }) : null,
          h('div', { class: 'btn-row' },
            m.state === 'paused'
              ? button('Resume', { kind: 'primary', iconName: 'play', onClick: () => app.act(() => post('/media/resume')) })
              : button('Pause', { kind: 'soft', iconName: 'pause', onClick: () => app.act(() => post('/media/pause')) }),
            button('Stop video', { kind: 'danger-outline', iconName: 'square', onClick: () => app.act(() => post('/media/stop'), 'Video stopped.') })));
      } else {
        mediaBody.append(h('p', { class: 'muted', text: m.state === 'error' ? 'The last video had a problem.' : 'No video playing.' }));
      }
      if (limit) {
        const bar = h('span');
        const pct = Math.min(100, ((used || 0) / limit) * 100);
        bar.style.width = `${pct}%`;
        mediaBody.append(h('div', { class: 'limit-line' },
          h('div', { class: 'row' }, h('span', { text: 'Screen time today' }), h('span', { class: 'tnum', text: `${fmtDuration(used || 0)} of ${fmtDuration(limit)}` })),
          h('div', { class: `progress ${pct > 85 ? 'warn' : ''}` }, bar)));
      }
      mediaBody.append(h('a', { href: '#/media', class: 'btn soft' }, 'Videos & limits', icon('chevron')));
    }

    function batterySettings() {
      const low = h('select', { id: 'battery-low', 'aria-label': 'Low battery warning at' }, [10, 15, 20, 25, 30, 40].map((v) => h('option', { value: v, text: `${v}%` })));
      const crit = h('select', { id: 'battery-critical', 'aria-label': 'Shut down at' }, [3, 5, 7, 10, 15].map((v) => h('option', { value: v, text: `${v}%` })));
      const save = async (body) => !!(await app.act(() => put('/power/settings', body), 'Battery settings saved.'));
      low.addEventListener('change', () => save({ low_percent: Number(low.value) }));
      crit.addEventListener('change', () => save({ critical_percent: Number(crit.value) }));
      const say = switchRow({ title: 'Say when the battery is low', text: 'Once, gently (“I’m getting sleepy…”). Never while LittleBot is asleep.', onChange: (v) => save({ announce_low: v }) });
      const off = switchRow({ title: 'Shut down when empty', text: 'Says goodbye, then shuts down cleanly (never while charging) so the SD card is safe. With a charger that is too weak it goes into deep sleep instead.', onChange: (v) => save({ shutdown_when_empty: v }) });
      const el = h('details', { class: 'disclosure' }, h('summary', { text: 'Battery settings' }),
        h('div', { class: 'stack-sm mt-1' },
          h('div', { class: 'form-grid two' },
            h('div', { class: 'field' }, h('label', { for: 'battery-low', text: 'Low battery warning at' }), low),
            h('div', { class: 'field' }, h('label', { for: 'battery-critical', text: 'Goodbye and shut down at' }), crit)),
          say.el, off.el));
      return {
        el,
        set(st) {
          const pick = (sel, v) => { if (document.activeElement !== sel && v != null) { if (![...sel.options].some((o) => Number(o.value) === v)) sel.append(h('option', { value: v, text: `${v}%` })); sel.value = String(v); } };
          pick(low, st.low_percent);
          pick(crit, st.critical_percent);
          say.set(st.announce_low);
          off.set(st.shutdown_when_empty);
        },
      };
    }

    function renderBattery(s) {
      const p = s.power || {};
      const fitted = !!p.fitted;
      const st = p.settings || {};
      const key = fitted
        ? `${p.connected}|${p.percent}|${p.charging}|${p.charged}|${p.power_in}|${p.voltage}|${p.temperature_c}|${p.time_left_minutes}|${p.time_to_full_minutes}|${p.input_watts}|${p.uses_watts}|${(p.health || []).join(',')}|${JSON.stringify(st)}`
        : `nf|${p.kind}`;
      if (key === batKey) return;
      batKey = key;
      batShow.hidden = !(fitted && p.connected);
      if (!fitted) {
        clear(batBody);
        batSettings = null;
        batBody.append(h('p', { class: 'muted', text: p.kind === 'none' || p.status === 'unavailable' ? 'Not fitted: LittleBot runs on mains power.' : 'Not fitted: LittleBot runs on mains power. (It keeps looking for a battery monitor on its USB ports.)' }));
        return;
      }
      clear(batBody);
      const health = p.health || [];
      for (const [flag, kind, title, text] of BATTERY_WARNINGS) {
        if (health.includes(flag)) batBody.append(banner(kind, 'alert', title, text));
      }
      const pct = p.percent;
      const bar = h('span');
      bar.style.width = pct != null ? `${Math.max(0, Math.min(100, pct))}%` : '0%';
      const low = pct != null && pct <= (st.low_percent ?? 20) && !p.plugged_in;
      const state = !p.connected ? 'Monitor not answering' : p.charged ? 'Charged' : p.weak_charger ? 'Charger too weak' : p.charging ? 'Charging' : p.power_in ? 'Plugged in' : 'On battery';
      let when = '';
      if (p.charging && p.time_to_full_minutes != null) when = `Full in about ${fmtDuration(p.time_to_full_minutes * 60)}`;
      else if (!p.plugged_in && p.time_left_minutes != null) when = `About ${fmtDuration(p.time_left_minutes * 60)} left`;
      else if (!p.plugged_in) when = 'Time left: working it out…';
      const cells = Array.isArray(p.cells) ? ` (${p.cells.map((c) => c.toFixed(2)).join(' + ')})` : '';
      append(batBody, [
        h('div', { class: 'row between' },
          h('div', { class: 'battery-big tnum', text: pct != null ? `${pct}%` : '–' }),
          h('span', { class: `badge ${p.charging || p.charged ? 'ok' : low || p.weak_charger ? 'warn' : ''}` }, icon(p.charging ? 'batteryCharging' : 'battery'), state)),
        h('div', { class: `progress ${low ? 'warn' : ''}`, role: 'progressbar', 'aria-label': 'Battery level', 'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': pct ?? 0 }, bar),
        when ? h('p', { class: 'muted', text: when }) : null,
        p.uses_watts != null ? h('p', { class: 'muted', text: powerWords(p) }) : null,
        h('dl', { class: 'kv' },
          h('dt', { text: 'Voltage' }), h('dd', { class: 'tnum', text: p.voltage != null ? `${p.voltage.toFixed(2)} V${cells}` : 'Unknown' }),
          h('dt', { text: 'Temperature' }), h('dd', { class: 'tnum', text: p.temperature_c != null ? `${p.temperature_c.toFixed(1)} °C` : 'Unknown' }))]);
      batBody.append(h('div', { class: 'btn-row' }, button('Deep sleep', { kind: 'soft', iconName: 'moon', onClick: () => askDeepSleep(app) })));
      if (!batSettings) batSettings = batterySettings();
      batSettings.set(st);
      batBody.append(batSettings.el);  // the same element each time: an open disclosure stays open
    }

    function renderDevices(s) {
      const priv = s.privacy || {};
      const cam = s.vision || {};
      const audio = s.audio || {};
      dev.camera.set(...Object.values(deviceState(cameraState(cam, priv))));
      dev.mic.set(...Object.values(priv.microphone_enabled === false ? deviceState('disabled') : deviceState(audio.microphone?.status ?? audio.status)));
      dev.speaker.set(...Object.values(deviceState(audio.speaker?.status ?? audio.status)));
      const cloudOn = priv.cloud_enabled && s.settings?.ai_enabled;
      dev.cloud.set(cloudOn ? 'ok' : 'off', priv.offline_mode ? 'Offline' : cloudOn ? 'On' : 'Off');
      const mo = s.motion || {};
      if (mo.status === 'unavailable') dev.motion.set('off', 'Not available');
      else if (mo.estop) dev.motion.set('bad', 'Emergency stop');
      else if (mo.physical_enabled && mo.armed) dev.motion.set('warn', 'Motors armed');
      else dev.motion.set('ok', 'Simulated');
      if (cam.status === 'unavailable' || priv.camera_enabled === false) dev.person.set('off', '–');
      else dev.person.set(cam.person_present ? 'ok' : 'off', cam.person_present ? 'Someone is here' : 'Nobody seen');
    }

    function renderSystem(s) {
      const sys = s.system || {};
      setText(st.cpu.value, sys.cpu_percent != null ? `${Math.round(sys.cpu_percent)}%` : '–');
      setText(st.mem.value, sys.memory_mb != null ? `${Math.round(sys.memory_mb)} MB` : '–');
      setText(st.temp.value, sys.temperature_c != null ? `${Math.round(sys.temperature_c)}°C` : '–');
      setText(st.up.value, fmtDuration(s.uptime_seconds));
      setText(st.mode.value, titleCase(s.mode || '–'));
      setText(st.age.value, s.age_months != null ? fmtAge(s.age_months) : 'Not set');
    }

    return {
      update(s) {
        const fs = s.face || {};
        const asleep = s.state?.state === 'SLEEPING';
        bigFace.update(asleep ? 'sleepy' : fs.expression || 'neutral', fs.gaze, !!fs.eyes_closed || asleep, `LittleBot looks ${fs.expression || 'neutral'}`);
        setText(nameEl, s.name || 'LittleBot');
        setText(stateEl, stateLabel(s));
        const since = s.state?.since_seconds;
        const night = s.night?.active ? `${since != null ? ' · ' : ''}night time until ${fmtClock(s.night.end)}` : '';
        setText(sinceEl, s.state?.state === 'ERROR' && s.state?.last_error ? `Problem: ${s.state.last_error}` : `${since != null ? `for ${fmtDuration(since)}` : ''}${night}`);
        const label = asleep ? 'Wake up' : 'Go to sleep';
        if (sleepBtn.dataset.label !== label) {
          sleepBtn.dataset.label = label;
          clear(sleepBtn).append(icon(asleep ? 'sun' : 'moon'), h('span', { text: label }));
        }
        renderPrompt(s);
        renderHelp(s);
        renderActivity(s);
        renderMedia(s);
        renderBattery(s);
        renderDevices(s);
        renderSystem(s);
      },
    };
  },
};
