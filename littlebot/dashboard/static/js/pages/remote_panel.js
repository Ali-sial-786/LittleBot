// Away from home (littlebot/dashboard/remote.py, docs/REMOTE.md): whether Tailscale passes the dashboard on to the
// family's own devices, the address to open on a phone, the next setup step to run on the robot, and Check now.
// It only reads Tailscale's state: setting it up needs the robot owner's sudo (scripts/setup_tailscale.sh).

import { get, post } from '../api.js';
import { append, banner, button, clear, h, icon, toast } from '../ui.js';

const STEP = {
  not_installed: 'install',
  not_running: 'up',
  no_permission: 'operator',
  not_serving: 'serve',
};

export function remotePanel(app) {
  const body = h('div', { class: 'stack-sm' });
  const badge = h('span', { class: 'badge' });
  let data = null;
  let shownKey = '';

  async function copy(text) {
    try { await navigator.clipboard.writeText(text); toast('Copied.', 'ok'); } catch { toast('Select it and copy it.', 'info'); }
  }

  function setBadge(cls, label) {
    badge.className = `badge ${cls}`;
    badge.textContent = label;
  }

  function stepBox() {
    const step = STEP[data.problem];
    if (!step) return null;
    const cmd = `${data.script || 'scripts/setup_tailscale.sh'} ${step}`;
    return h('div', { class: 'stack-sm' },
      h('p', { class: 'small', text: 'Run this in a terminal on LittleBot (in the LittleBot folder). It shows what it does and asks first:' }),
      h('pre', { class: 'json', text: cmd }),
      button('Copy the command', { kind: 'soft', small: true, onClick: () => copy(cmd) }));
  }

  function render(force) {
    const key = JSON.stringify(data);
    if (key === shownKey && !force) return;
    shownKey = key;
    clear(body);
    if (!data || data.error) {
      setBadge('', '…');
      body.append(h('p', { class: 'muted', text: (data && data.error) || 'Loading…' }));
      return;
    }
    const working = !!data.working;
    if (working) setBadge('ok', 'Working');
    else if (data.problem === 'funnel') setBadge('danger', 'Refused');
    else if (data.problem === 'off') setBadge('', 'Off');
    else setBadge('', 'Not set up');
    append(body, [
      working ? h('div', { class: 'stack-sm' },
        banner('ok', 'wifi', 'Open LittleBot from anywhere', data.here
          ? 'You are using it through Tailscale right now.'
          : 'On a phone with the Tailscale app switched on (signed in to the same account), open:'),
        h('pre', { class: 'json', text: data.url }),
        h('div', { class: 'btn-row' }, button('Copy the address', { kind: 'soft', small: true, onClick: () => copy(data.url) }))) : null,
      !working && data.problem === 'funnel' ? banner('danger', 'alert', 'Tailscale Funnel is on', data.problem_detail || '') : null,
      !working && data.problem !== 'funnel' ? h('p', { class: 'muted', text: data.problem_detail || '' }) : null,
      !working ? stepBox() : null,
      h('div', { class: 'btn-row' }, button('Check now', { kind: 'soft', small: true, iconName: 'refresh', onClick: check })),
      h('p', { class: 'muted small', text: 'Only phones and computers signed in to your own Tailscale account can reach it: nothing is opened on your router and nothing is on the public internet. The dashboard’s password still applies. LittleBot’s screen shows the camera sign whenever anyone watches, at home or away.' }),
    ]);
  }

  async function refresh() {
    try { data = await get('/remote'); } catch (e) { data = { error: e.message || 'Not available.' }; }
    render();
  }

  async function check() {
    const r = await app.act(() => post('/remote/check', {}));
    if (r) { data = r; render(true); toast(r.working ? 'Away from home works.' : 'Not working yet.', r.working ? 'ok' : 'info'); }
  }

  const el = h('section', { class: 'card' },
    h('div', { class: 'card-head' }, h('h2', {}, icon('wifi'), 'Away from home'), badge), body);
  refresh();
  const timer = setInterval(() => { if (!document.hidden && !el.contains(document.activeElement)) refresh(); }, 15000);
  return { el, destroy() { clearInterval(timer); } };
}
