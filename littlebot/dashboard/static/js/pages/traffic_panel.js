// Traffic (littlebot/info/traffic.py, docs/TRAFFIC.md): which traffic service answers "how long to get to work?"
// (only whether each key is set comes here, never a key), the saved places (home, work, daycare: a name and an
// address each, kept on the robot), and a "check the traffic now" box.

import { get, post, put } from '../api.js';
import { append, banner, button, clear, h, icon } from '../ui.js';

const MAX_NAME = 30;
const MAX_ADDRESS = 160;

export function trafficPanel(app) {
  const body = h('div', { class: 'stack' });
  const result = h('p', { class: 'muted', 'aria-live': 'polite', hidden: true });
  let data = null;
  let rows = null; // the places being edited: [{name, address}] (null: not edited, follows the robot)
  let check = { origin: '', destination: '' };

  const take = (r) => { if (r) { data = r; render(); } return r; };

  function statusBox() {
    if (data.blocked === 'switched_off') return banner('info', 'info', 'Traffic is switched off', 'traffic.enabled is off in LittleBot’s config.');
    if (data.blocked) return banner('warn', 'cloud', 'LittleBot can’t check the traffic right now', data.blocked === 'cloud_off' ? 'Cloud communication is off in Privacy.' : 'LittleBot is in offline mode.');
    const names = { google: 'Google Maps', tomtom: 'TomTom' };
    if (names[data.answers_with]) {
      const others = (data.providers || []).filter((p) => p.key_set && p.name !== data.answers_with).map((p) => p.label);
      return banner('ok', 'check', `${names[data.answers_with]} answers`, `LittleBot reads out the driving time with traffic.${others.length ? ` If it can’t be reached, ${others.join(' or ')} is asked.` : ''}`);
    }
    if (data.answers_with === 'map') return banner('info', 'info', 'No traffic key yet', 'LittleBot shows Google Maps’ directions on its screen instead, and can’t read the time out. Add a TomTom key (free) or a Google Maps key to hear the time.');
    return banner('warn', 'alert', 'No traffic key yet', 'Add a TomTom key (free) or a Google Maps key so LittleBot can answer.');
  }

  function keysBox() {
    const line = (p) => h('span', { class: ['chip', p.key_set ? 'ok' : ''], text: `${p.label}: ${p.key_set ? 'key set' : 'no key'}` });
    return h('div', { class: 'btn-row', style: { alignItems: 'center' } },
      h('div', { class: 'chips' }, (data.providers || []).map(line)),
      h('a', { class: 'btn soft small', href: '#/keys' }, icon('key'), h('span', { text: 'Open the Keys page' })));
  }

  function placesBox() {
    const list = rows || (data.places || []).map((p) => ({ name: p.name, address: p.address }));
    const edit = (i, key) => (e) => { if (!rows) rows = list.map((p) => ({ ...p })); rows[i][key] = e.target.value; };
    const line = (p, i) => h('div', { class: 'btn-row' },
      h('input', { type: 'text', maxlength: MAX_NAME, value: p.name, placeholder: 'Name (work)', 'aria-label': 'The place’s name', autocomplete: 'off', style: { maxWidth: '11rem' }, oninput: edit(i, 'name') }),
      h('input', { type: 'text', maxlength: MAX_ADDRESS, value: p.address, placeholder: 'Address, with the town', 'aria-label': 'The place’s address', autocomplete: 'off', style: { flex: '1 1 16rem' }, oninput: edit(i, 'address') }),
      button('Remove', { kind: 'soft', small: true, onClick: () => { rows = list.filter((_, j) => j !== i); render(); } }));
    const full = list.length >= (data.max_places || 12);
    return h('div', { class: 'stack-sm' },
      h('h3', { text: 'Saved places' }),
      h('p', { class: 'muted small', text: 'Say the name (“how long to get to work?”) and LittleBot uses the address. A drive starts at “home” unless you say where from. The addresses stay on the robot: they go only to the traffic service when you ask, and the voice only ever knows the names.' }),
      data.home_saved || rows ? null : h('p', { class: 'muted small', text: 'No home address is saved, so a drive starts from the weather’s home town (the middle of it). Save a place called “home” for the real time from your door.' }),
      list.length ? list.map(line) : h('p', { class: 'muted', text: 'No places yet.' }),
      h('div', { class: 'btn-row' },
        full ? null : button('Add a place', { kind: 'soft', iconName: 'plus', onClick: () => { rows = [...list, { name: list.some((p) => p.name.trim().toLowerCase() === 'home') ? '' : 'home', address: '' }]; render(); } }),
        rows ? button('Save the places', { kind: 'primary', iconName: 'check', onClick: async () => {
          const r = await app.act(() => put('/traffic/places', { places: rows.filter((p) => p.name.trim() || p.address.trim()) }), 'Saved.');
          if (r) { rows = null; take(r); }
        } }) : null,
        rows ? button('Cancel', { kind: 'ghost', onClick: () => { rows = null; render(); } }) : null));
  }

  function checkBox() {
    const from = h('input', { type: 'text', maxlength: MAX_ADDRESS, value: check.origin, placeholder: 'From (empty: home)', 'aria-label': 'Where the drive starts', autocomplete: 'off', oninput: (e) => { check.origin = e.target.value; } });
    const to = h('input', { type: 'text', maxlength: MAX_ADDRESS, value: check.destination, placeholder: 'To (work, or a place’s name)', 'aria-label': 'Where the drive goes', autocomplete: 'off', oninput: (e) => { check.destination = e.target.value; } });
    return h('div', { class: 'stack-sm' },
      h('h3', { text: 'Check the traffic now' }),
      h('div', { class: 'btn-row' }, from, to,
        button('Check', { kind: 'soft', iconName: 'clock', onClick: async () => {
          if (!check.destination.trim()) { to.focus(); return; }
          result.hidden = false;
          result.textContent = 'Asking the traffic service…';
          try {
            const r = await post('/traffic/check', { origin: check.origin.trim(), destination: check.destination.trim() });
            result.textContent = `${r.summary} LittleBot would say: “${r.says}”`;
          } catch (e) { result.textContent = e.message; }
        } })),
      result);
  }

  function render() {
    clear(body);
    if (!data || data.error) {
      body.append(h('p', { class: 'muted', text: (data && data.error) || 'Loading…' }));
      return;
    }
    append(body, [
      h('p', { class: 'muted', text: 'Ask “Hey LittleBot, what’s the traffic like to work?” or “how long to get to the airport?” and it says the driving time right now, the delay and the main road.' }),
      statusBox(),
      keysBox(),
      placesBox(),
      data.blocked || !['google', 'tomtom'].includes(data.answers_with) ? null : checkBox(),
    ]);
  }

  async function refresh() {
    try { data = await get('/traffic'); } catch (e) { data = { error: e.message || 'Traffic isn’t available.' }; }
    render();
  }

  const el = h('section', { class: 'card span-2' }, h('div', { class: 'card-head' }, h('h2', {}, icon('crosshair'), 'Traffic')), body);
  refresh();
  return { el, refresh };
}
