// Drive: LittleBot's motors from the dashboard, beside the live camera (pages/camera.js).
// * Motors: are the wheels and the arms & head live or simulated (and why), arming (typed "ARM MOTORS"), disarming,
//   the emergency stop and its reset. Nothing real moves until a parent arms the motors; any e-stop disarms them.
// * Drive: hold an arrow (or W A S D / the arrow keys): the page re-sends the command every 250 ms and the robot
//   stops by itself within a second when it stops coming (a closed tab, a lost Wi-Fi, a locked phone). Letting go
//   sends Stop at once. Quick moves drive a set distance or turn a set angle.
// * Arms & head: hold a button to move a joint (re-sent every 300 ms the same way; letting go stops it where
//   it is), a neutral pose, and a few gestures. Until the servos are wired (motion.servo_output: rp2040) they move
//   in the simulation only.

import { ApiError, get, post } from '../api.js';
import { button, clear, confirmDialog, h, icon, setText, titleCase, toast } from '../ui.js';

const RESEND_MS = 250;
const HOLD_RESEND_MS = 300;
const STATUS_MS = 2000;
// [linear, angular] for each direction: + forwards, + turning left (the robot's own left)
const DIRS = {
  up: [1, 0], down: [-1, 0], left: [0, 1], right: [0, -1],
  upleft: [1, 0.6], upright: [1, -0.6], downleft: [-1, -0.6], downright: [-1, 0.6],
};
const KEYS = { ArrowUp: 'up', KeyW: 'up', ArrowDown: 'down', KeyS: 'down', ArrowLeft: 'left', KeyA: 'left', ArrowRight: 'right', KeyD: 'right' };
// The v5 servos, with their two hold buttons: [direction, label, icon] (+1 = raise / the robot's own left)
const JOINTS = [
  ['left_arm', 'Left arm', [[-1, 'Lower', 'arrowDown'], [1, 'Raise', 'arrowUp']]],
  ['right_arm', 'Right arm', [[-1, 'Lower', 'arrowDown'], [1, 'Raise', 'arrowUp']]],
  ['head', 'Head', [[1, 'Left', 'rotateLeft'], [-1, 'Right', 'rotateRight']]],
];
const GESTURES = ['wave', 'raise_arms', 'look_left', 'look_right', 'celebrate', 'dance'];
const sentence = (t) => { t = String(t || '').trim(); return t ? (/[.!?]$/.test(t) ? t : `${t}.`).replace(/^./, (c) => c.toUpperCase()) : ''; };

export function drivePanel(app) {
  let speed = 0.6; // share of the speed limit
  let held = null; // the direction held now
  let timer = null;
  let warned = false; // one toast per hold, not one every 250 ms
  let jointHeld = null; // [joint, direction] held now
  let jointTimer = null;
  const keys = new Set();

  // ----------------------------------------------------------- motors: live or simulated, arming, e-stop
  const wheelsBadge = h('span', { class: 'badge' });
  const wheelsText = h('span', { class: 'muted small' });
  const servosBadge = h('span', { class: 'badge' });
  const servosText = h('span', { class: 'muted small' });
  const packBadge = h('span', { class: 'badge' });
  const packText = h('span', { class: 'muted small' });
  const packLine = h('div', { class: 'motor-line', hidden: true }, h('strong', { text: 'Motor batteries' }), packBadge, packText);
  const armBox = h('div', { class: 'stack-sm' });
  const resetBox = h('div', { class: 'stack-sm' });
  const estop = h('button', { type: 'button', class: 'estop-big' }, icon('stop'), 'EMERGENCY STOP');
  estop.addEventListener('click', () => {
    held = null; halt(); releaseJoint();
    app.act(() => post('/motion/estop'), 'Emergency stop: motors off.').then((r) => { if (r && r.status) fill(r); else refresh(); });
  });
  const motors = h('section', { class: 'card' },
    h('div', { class: 'card-head' }, h('h2', {}, icon('lock'), 'Motors')),
    h('div', { class: 'motor-line' }, h('strong', { text: 'Wheels' }), wheelsBadge, wheelsText),
    h('div', { class: 'motor-line' }, h('strong', { text: 'Arms & head' }), servosBadge, servosText),
    packLine,
    h('div', { class: 'mt-2' }, armBox),
    h('div', { class: 'mt-2' }, estop),
    h('div', { class: 'mt-1' }, resetBox));

  // ----------------------------------------------------------- the wheels
  const badge = h('span', { class: 'badge' });
  const note = h('p', { class: 'muted small' });
  const pose = h('p', { class: 'muted small tnum' });

  const pad = h('div', { class: 'drive-pad', role: 'group', 'aria-label': 'Drive LittleBot: hold a button' });
  const padBtn = (dir, ico, label) => {
    const b = h('button', { type: 'button', class: `drive-btn drive-${dir}`, 'aria-label': label }, icon(ico));
    b.addEventListener('pointerdown', (e) => { e.preventDefault(); b.setPointerCapture?.(e.pointerId); hold(dir); });
    for (const ev of ['pointerup', 'pointercancel', 'lostpointercapture']) b.addEventListener(ev, () => release(dir));
    b.addEventListener('contextmenu', (e) => e.preventDefault()); // a long press on a phone isn't a menu
    return b;
  };
  const stopBtn = h('button', { type: 'button', class: 'drive-btn drive-stop', 'aria-label': 'Stop' }, icon('square'));
  stopBtn.addEventListener('click', () => { held = null; halt(); });
  pad.append(
    padBtn('upleft', 'arrowUpLeft', 'Forward and left'), padBtn('up', 'arrowUp', 'Forward'), padBtn('upright', 'arrowUpRight', 'Forward and right'),
    padBtn('left', 'rotateLeft', 'Turn left'), stopBtn, padBtn('right', 'rotateRight', 'Turn right'),
    padBtn('downleft', 'arrowDownLeft', 'Back and left'), padBtn('down', 'arrowDown', 'Back'), padBtn('downright', 'arrowDownRight', 'Back and right'));

  const speedOut = h('output', { class: 'tnum' });
  const speedIn = h('input', { type: 'range', min: 20, max: 100, step: 5, value: speed * 100, 'aria-label': 'Speed' });
  const showSpeed = () => setText(speedOut, `${Math.round(speed * 100)}%`);
  speedIn.addEventListener('input', () => { speed = Number(speedIn.value) / 100; showSpeed(); });
  showSpeed();

  const cmIn = h('input', { type: 'number', min: 1, max: 200, step: 1, value: 50, class: 'drive-cm', 'aria-label': 'Distance in centimetres' });
  const move = (m) => app.act(() => post('/motion/drive/move', { meters: m }));
  const turn = (d) => app.act(() => post('/motion/drive/turn', { degrees: d }));
  const quick = h('div', { class: 'stack-sm' },
    h('div', { class: 'btn-row' },
      button('Forward', { kind: 'soft', iconName: 'arrowUp', onClick: () => move(Math.min(200, Math.max(1, Number(cmIn.value) || 50)) / 100) }),
      button('Back', { kind: 'soft', iconName: 'arrowDown', onClick: () => move(-Math.min(200, Math.max(1, Number(cmIn.value) || 50)) / 100) }),
      h('label', { class: 'drive-cm-wrap' }, cmIn, ' cm')),
    h('div', { class: 'btn-row' },
      button('Left 90°', { kind: 'soft', iconName: 'rotateLeft', onClick: () => turn(90) }),
      button('Right 90°', { kind: 'soft', iconName: 'rotateRight', onClick: () => turn(-90) }),
      button('Turn around', { kind: 'soft', iconName: 'refresh', onClick: () => turn(180) })));

  const driveCard = h('section', { class: 'card drive-card' },
    h('div', { class: 'card-head' }, h('h2', {}, icon('robot'), 'Drive'), badge),
    note,
    pad,
    h('div', { class: 'field mt-2' }, h('label', {}, 'Speed ', speedOut), speedIn),
    h('p', { class: 'muted small', text: 'Hold a button (or W A S D / the arrow keys) to drive; let go to stop.' }),
    h('div', { class: 'divider mt-2' }),
    h('h3', { class: 'mt-2', text: 'Move a set amount' }), quick,
    pose);

  // ----------------------------------------------------------- the arms and head
  const armsBadge = h('span', { class: 'badge' });
  const armsNote = h('p', { class: 'muted small' });
  const jointRows = h('div', { class: 'stack-sm' });
  const angleOut = {};
  for (const [joint, label, btns] of JOINTS) {
    const out = h('span', { class: 'muted small tnum' });
    angleOut[joint] = out;
    const row = h('div', { class: 'arm-row', 'data-joint': joint },
      h('span', { class: 'arm-name' }, h('strong', { text: label }), ' ', out),
      ...btns.map(([dir, text, ico]) => {
        const b = h('button', { type: 'button', class: 'arm-btn', 'aria-label': `${label}: ${text} (hold)` }, icon(ico), h('span', { text }));
        b.addEventListener('pointerdown', (e) => { e.preventDefault(); b.setPointerCapture?.(e.pointerId); holdJoint(joint, dir); });
        for (const ev of ['pointerup', 'pointercancel', 'lostpointercapture']) b.addEventListener(ev, () => releaseJoint(joint, dir));
        b.addEventListener('contextmenu', (e) => e.preventDefault());
        return b;
      }));
    jointRows.append(row);
  }
  const gestureRow = h('div', { class: 'btn-row' });
  const armsCard = h('section', { class: 'card' },
    h('div', { class: 'card-head' }, h('h2', {}, icon('wave'), 'Arms & head'), armsBadge),
    armsNote,
    jointRows,
    h('p', { class: 'muted small', text: 'Hold a button to move; let go to stop.' }),
    h('div', { class: 'btn-row mt-2' },
      button('Neutral pose', { kind: 'soft', iconName: 'refresh', onClick: () => { releaseJoint(); app.act(() => post('/motion/neutral')); } })),
    h('h3', { class: 'mt-2', text: 'Gestures' }), gestureRow);

  const el = h('div', { class: 'stack' }, motors, driveCard, armsCard);

  // ----------------------------------------------------------- holding (wheels)
  async function send() {
    if (!held) return;
    const [lin, ang] = DIRS[held];
    try {
      await post('/motion/drive', { linear: lin * speed, angular: ang * speed });
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 401) && !warned) toast(e.message || 'LittleBot can’t drive right now.', 'error');
      warned = true;
      held = null;
      stopTimer();
      refresh();
    }
  }
  function hold(dir) {
    if (held === dir) return;
    held = dir;
    warned = false;
    stopTimer();
    send();
    timer = setInterval(send, RESEND_MS);
  }
  function release(dir) {
    if (held !== dir) return;
    held = null;
    halt();
  }
  function stopTimer() { if (timer) { clearInterval(timer); timer = null; } }
  function halt() {
    stopTimer();
    post('/motion/drive/stop').catch(() => {});
  }

  // ----------------------------------------------------------- holding (arms and head)
  async function sendJoint() {
    if (!jointHeld) return;
    const [joint, direction] = jointHeld;
    try {
      await post('/motion/hold', { joint, direction });
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 401) && !warned) toast(e.message || 'LittleBot can’t move its arms right now.', 'error');
      warned = true;
      jointHeld = null;
      stopJointTimer();
      refresh();
    }
  }
  function holdJoint(joint, direction) {
    if (jointHeld && jointHeld[0] === joint && jointHeld[1] === direction) return;
    jointHeld = [joint, direction];
    warned = false;
    stopJointTimer();
    sendJoint();
    jointTimer = setInterval(sendJoint, HOLD_RESEND_MS);
  }
  function releaseJoint(joint, direction) {
    if (!jointHeld) return;
    if (joint !== undefined && !(jointHeld[0] === joint && jointHeld[1] === direction)) return;
    const [was] = jointHeld;
    jointHeld = null;
    stopJointTimer();
    post('/motion/hold', { joint: was, direction: 0 }).catch(() => {});
  }
  function stopJointTimer() { if (jointTimer) { clearInterval(jointTimer); jointTimer = null; } }

  // keyboard: arrows / W A S D (two at once: an arc)
  const keyDir = () => {
    const up = keys.has('up'), down = keys.has('down'), left = keys.has('left'), right = keys.has('right');
    if (up && left) return 'upleft'; if (up && right) return 'upright';
    if (down && left) return 'downleft'; if (down && right) return 'downright';
    return up ? 'up' : down ? 'down' : left ? 'left' : right ? 'right' : null;
  };
  function onKey(e) {
    const dir = KEYS[e.code];
    if (!dir || e.target?.closest?.('input, textarea, select')) return;
    e.preventDefault();
    if (e.type === 'keydown') keys.add(dir); else keys.delete(dir);
    const next = keyDir();
    if (next) hold(next); else if (held) { held = null; halt(); }
  }
  document.addEventListener('keydown', onKey);
  document.addEventListener('keyup', onKey);
  const onBlur = () => { keys.clear(); if (held) { held = null; halt(); } if (jointHeld) releaseJoint(); };
  window.addEventListener('blur', onBlur);
  const onVisibility = () => { if (document.hidden) onBlur(); else refresh(); };
  document.addEventListener('visibilitychange', onVisibility);

  // ----------------------------------------------------------- status
  function setBadge(b, cls, label) { b.className = `badge ${cls}`; setText(b, label); }

  function fillMotors(d) {
    const st = d.drive;
    if (!st) { setBadge(wheelsBadge, '', 'None'); setText(wheelsText, 'No wheels.'); }
    else if (!st.enabled) { setBadge(wheelsBadge, '', 'Off'); setText(wheelsText, 'Switched off (motion.drive.enabled).'); }
    else if (st.physical) { setBadge(wheelsBadge, 'ok', 'Live'); setText(wheelsText, 'The real wheels on the RP2040 base.'); }
    else { setBadge(wheelsBadge, 'warn', 'Simulated'); setText(wheelsText, sentence(st.note || 'Nothing really moves')); }
    if (!d.available) { setBadge(servosBadge, '', 'Unavailable'); setText(servosText, 'The motion system isn’t running.'); }
    else if (!d.simulation_only) { setBadge(servosBadge, 'ok', 'Live'); setText(servosText, 'The real servos on the RP2040 base.'); }
    else if (d.servo_output !== 'rp2040') { setBadge(servosBadge, 'warn', 'Simulated'); setText(servosText, 'Not wired yet (motion.servo_output: off).'); }
    else { setBadge(servosBadge, 'warn', 'Simulated'); setText(servosText, sentence(String(d.reason || '').replace(/^simulation only:?\s*/i, ''))); }

    // The 6 x AA pack that feeds the wheels and the servos, read by the base (littlebot/motion/pack.py).
    const pack = d.status?.pack;
    packLine.hidden = !pack;
    if (pack) {
      const v = typeof pack.volts === 'number' ? `${pack.volts.toFixed(2)} V` : 'no reading';
      const lvl = { ok: ['ok', 'OK'], low: ['warn', 'Low'], empty: ['danger', 'Empty'] }[pack.level] || ['', 'No reading'];
      setBadge(packBadge, lvl[0], lvl[1]);
      let t = pack.level === 'empty' ? `${v}: charge the AAs (the wheels stop under 5.8 V).`
        : pack.level === 'low' ? `${v}: charge the AAs soon.` : (typeof pack.volts === 'number' ? `${v}.` : 'Is the motor switch on?');
      const ws = pack.while_stopped;
      if (ws && ws.drained) t += ` Lost ${ws.lost.toFixed(2)} V in ${ws.hours} h while LittleBot was stopped.`;
      setText(packText, t);
    }

    clear(armBox);
    const anyLive = (st && st.physical) || !d.simulation_only;
    if (!d.physical_enabled) {
      armBox.append(h('p', { class: 'muted small', text: 'Everything is simulated: real motors are switched off in the configuration (motion.physical_enabled: false). See docs/MOTION_SAFETY.md.' }));
    } else if (d.armed || d.arm_requested) {
      armBox.append(
        h('p', { text: d.armed ? 'Motors are ARMED: keep the floor clear, fingers and faces away, and stay close.' : 'Arming requested - waiting for the motion system.' }),
        button('Disarm motors', { kind: 'primary', iconName: 'lock', onClick: () => app.act(() => post('/motion/arm', { armed: false }), 'Motors disarmed.').then((r) => r && fill(r)) }));
    } else {
      armBox.append(
        h('p', { class: 'muted small', text: anyLive ? 'Locked: real motors move only once you arm them (again after every restart or emergency stop).' : 'Nothing real can move right now; arming only matters once a motor is live.' }),
        button('Arm motors…', {
          kind: 'danger-outline', iconName: 'zap',
          onClick: async () => {
            const typed = await confirmDialog({
              title: 'Arm the motors?', danger: true,
              body: ['LittleBot’s wheels (and its arms and head, once they are live) will really move.', 'Only arm the motors while an adult is watching. The emergency stop disarms them instantly.'],
              phrase: d.arm_phrase || 'ARM MOTORS', confirm: 'Arm motors',
            });
            if (!typed) return;
            const r = await app.act(() => post('/motion/arm', { armed: true, confirmation: typed }), 'Motors armed.');
            if (r) fill(r);
          },
        }));
    }
    clear(resetBox);
    if (d.status?.estop) {
      resetBox.append(h('p', { class: 'small', text: 'Emergency stop is active: the wheels are stopped and the servos limp.' }),
        button('Reset emergency stop', { kind: 'primary', iconName: 'refresh', onClick: () => app.act(() => post('/motion/estop/reset'), 'Emergency stop reset.').then((r) => r && fill(r)) }));
    }
  }

  function fillWheels(d) {
    const st = d.drive || {};
    const why = d.drive_refusal || '';
    let cls = 'ok', label = 'Ready';
    if (!d.drive) { cls = ''; label = 'Unavailable'; }
    else if (!st.enabled) { cls = ''; label = 'Off'; }
    else if (st.estop) { cls = 'danger'; label = 'Emergency stop'; }
    else if (why.includes('not armed')) { cls = 'warn'; label = 'Locked'; }
    else if (why) { cls = 'warn'; label = 'Can’t move'; }
    else if (!st.physical) { cls = 'warn'; label = st.moving ? 'Moving (simulated)' : 'Simulated'; }
    else if (st.moving) { cls = 'ok'; label = 'Moving'; }
    setBadge(badge, cls, label);
    let text = '';
    if (!d.drive) text = 'LittleBot has no wheels.';
    else if (!st.enabled) text = 'The wheels are switched off (motion.drive.enabled).';
    else if (why.includes('not armed')) text = 'Locked: arm the motors above first.';
    else if (why) text = sentence(why);
    else if (!st.physical) text = 'Simulated wheels: nothing really moves.';
    else text = 'Real wheels: keep the floor clear and stay close.';
    setText(note, text);
    const p = st.pose || {};
    setText(pose, st.enabled ? `Since start: ${((p.x || 0) * 100).toFixed(0)} cm forward, ${((p.y || 0) * 100).toFixed(0)} cm left, facing ${Math.round(p.heading || 0)}°` : '');
    pad.classList.toggle('disabled', !st.enabled);
  }

  function fillArms(d) {
    const ms = d.status || {};
    const why = d.refusal || '';
    let cls = 'warn', label = 'Simulated';
    if (!d.available) { cls = ''; label = 'Unavailable'; }
    else if (ms.estop) { cls = 'danger'; label = 'Emergency stop'; }
    else if (why.includes('not armed')) { cls = 'warn'; label = 'Locked'; }
    else if (why) { cls = 'warn'; label = 'Can’t move'; }
    else if (!d.simulation_only) { cls = 'ok'; label = ms.moving ? 'Moving' : 'Live'; }
    else if (ms.moving) label = 'Moving (simulated)';
    setBadge(armsBadge, cls, label);
    let text = '';
    if (why.includes('not armed')) text = 'Locked: arm the motors above first.';
    else if (why) text = sentence(why);
    else if (d.servo_hint) text = d.servo_hint;
    else if (d.simulation_only) text = sentence(String(d.reason || 'Simulated').replace(/^simulation only:?\s*/i, 'Simulated: '));
    else text = 'Real servos: keep fingers and faces clear.';
    setText(armsNote, text);
    for (const [joint] of JOINTS) {
      const row = jointRows.querySelector(`[data-joint="${joint}"]`);
      const known = !!(d.servos && d.servos[joint]);
      if (row) row.hidden = !known;
      const a = ms.joints?.[joint]?.angle;
      setText(angleOut[joint], typeof a === 'number' ? `${Math.round(a)}°` : '');
    }
    const names = GESTURES.filter((g) => (d.gestures || []).includes(g));
    if (gestureRow.dataset.names !== names.join()) {
      gestureRow.dataset.names = names.join();
      clear(gestureRow);
      for (const g of names) gestureRow.append(button(titleCase(g), { kind: 'soft', small: true, onClick: () => { releaseJoint(); app.act(() => post('/motion/gesture', { name: g })); } }));
    }
  }

  function fill(d) {
    fillMotors(d);
    fillWheels(d);
    fillArms(d);
  }
  async function refresh() {
    if (document.hidden) return;
    try { fill(await get('/motion', { timeout: 6000 })); } catch (e) {
      if (e instanceof ApiError && e.status === 503) { setBadge(badge, '', 'Unavailable'); setText(note, 'LittleBot has no wheels (motion system unavailable).'); }
    }
  }
  const statusTimer = setInterval(refresh, STATUS_MS);
  refresh();

  return {
    el,
    destroy() {
      clearInterval(statusTimer);
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('keyup', onKey);
      window.removeEventListener('blur', onBlur);
      document.removeEventListener('visibilitychange', onVisibility);
      if (held || timer) { held = null; halt(); }
      if (jointHeld || jointTimer) releaseJoint();
    },
  };
}
