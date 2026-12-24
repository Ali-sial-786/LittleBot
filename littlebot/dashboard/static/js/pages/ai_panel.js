// The AI cards on the Assistant page: what the AI may know (the child's nickname, the longest answer for a child,
// the cloud voice for activities, the brain's requests today), the ChatGPT account, the GPT-Live call (the
// assistant's fallback) and the wake word, asking what LittleBot sees, and the fast decision models.
// Moved here from the old AI page when its push-to-talk voice was removed. Keys and ChatGPT sign-in tokens are
// never shown - only whether one is set up.

import { get, post, put } from '../api.js';
import { banner, button, clear, fmtDuration, h, icon, switchRow, titleCase, toast } from '../ui.js';
import { decidePanel } from './decide_panel.js';

const LIVE_PHASES = { connecting: 'Connecting…', listening: 'Listening', speaking: 'Talking', thinking: 'Looking something up…', ended: 'Ended' };

function fmtClock(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

export function aiPanel(app) {
  const notices = h('div', { class: 'stack-sm' });
  const setFlag = (key, on, off) => async (v) => {
    const r = await app.act(() => put('/ai/settings', { [key]: v }), v ? on : off);
    if (r) fill(r);
    return r !== null;
  };
  const shareName = switchRow({
    title: "Share your child's nickname",
    text: 'Lets the AI voice use the nickname from the child profile. Off: the name is replaced by “[name]” before anything is sent.',
    onChange: setFlag('share_child_name', 'The nickname will be shared with the AI.', 'The nickname is no longer shared.'),
  });
  const cloudVoice = switchRow({
    title: 'Cloud voice for activities',
    text: 'Activities and other fixed lines may use a natural cloud voice (and cloud speech-to-text) instead of the robot’s own. Also needs cloud communication on in Privacy.',
    onChange: setFlag('enabled', 'Cloud voice on for activities.', 'Cloud voice off for activities.'),
  });
  const maxWords = h('input', { type: 'number', id: 'ai-words', min: 3, max: 150, step: 1, inputmode: 'numeric' });
  const saveWords = button('Save', {
    kind: 'soft small',
    onClick: async () => {
      const n = parseInt(maxWords.value, 10);
      if (Number.isNaN(n)) { toast('Please fill in the number of words.', 'error'); return; }
      const r = await app.act(() => put('/ai/settings', { max_words: n }), 'Saved.');
      if (r) fill(r);
    },
  });
  const usage = h('p', { class: 'muted small' });

  const account = h('div', { class: 'stack-sm' }, h('p', { class: 'muted', text: 'Loading…' }));
  const live = h('div', { class: 'stack-sm' });
  const present = h('input', { type: 'checkbox', id: 'live-present' });
  const wakeSwitch = switchRow({
    title: 'Wake word: say “Hey LittleBot” to talk',
    text: 'LittleBot listens for “Hey LittleBot” or “Hey Bot” on the robot itself, offline - nothing is sent anywhere until it hears one. Then it plays a short “listening” sound and the AI voice answers (GPT-Live when the assistant’s keys aren’t set).',
    onChange: async (v) => {
      const r = await app.act(() => put('/chatgpt/wake', { enabled: v }), v ? 'Wake word on.' : 'Wake word off.');
      if (r) { fillChatGPT(r); schedule(1500); } // the listener needs a moment to start / stop
      return r !== null;
    },
  });
  const wakeState = h('div', { class: 'stack-sm', 'aria-live': 'polite' });
  const lookQuestion = h('input', { type: 'text', id: 'look-question', maxlength: 300, autocomplete: 'off', placeholder: 'How many fingers am I holding up?' });
  const lookSpeak = h('input', { type: 'checkbox', id: 'look-speak' });
  const lookState = h('div', { class: 'stack-sm' });
  const lookResult = h('div', { class: 'stack-sm', 'aria-live': 'polite' });
  const lookButton = button('Look and answer', { kind: 'primary', iconName: 'camera', onClick: runLook });
  const decide = decidePanel(app);
  lookQuestion.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); lookButton.click(); } });

  const el = h('div', { class: 'stack' },
    notices,
    h('section', { class: 'card' },
      h('div', { class: 'card-head' }, h('h2', {}, icon('shield'), 'What the AI may know')),
      h('p', { class: 'muted', text: 'Before anything goes to the cloud, LittleBot takes out phone numbers, e-mail and home addresses, long numbers and (unless you share it) your child’s nickname. Worrying words (“help”, “he swallowed a coin”) send you an alert here and get a calm, grown-up answer.' }),
      shareName.el,
      h('div', { class: 'field mt-1' }, h('label', { for: 'ai-words', text: 'Longest answer to a child (words)' }),
        h('div', { class: 'row gap' }, maxWords, saveWords),
        h('span', { class: 'hint', text: 'When a child talks to LittleBot it answers simply and at most this long. Grown-ups get answers as usual.' })),
      h('div', { class: 'divider mt-2' }),
      h('div', { class: 'mt-1' }, cloudVoice.el),
      usage),
    h('div', { class: 'grid two' },
      h('section', { class: 'card' },
        h('div', { class: 'card-head' }, h('h2', {}, icon('key'), 'ChatGPT account')),
        account),
      h('section', { class: 'card' },
        h('div', { class: 'card-head' }, h('h2', {}, icon('wave'), 'Live voice (GPT-Live)')),
        h('p', { class: 'muted', text: 'ChatGPT’s real-time voice on your plan: the wake word starts it when the assistant voice isn’t set up. You can also start and stop it here; it ends by itself after the time limit or when nobody talks. Everything it says is checked against LittleBot’s safety rules while it talks: a rule break cuts the voice, ends the call and alerts you. Your voices go to OpenAI; nothing is recorded on LittleBot.' }),
        live,
        h('div', { class: 'divider mt-2' }),
        h('div', { class: 'mt-1' }, wakeSwitch.el, wakeState))),
    h('section', { class: 'card' },
      h('div', { class: 'card-head' }, h('h2', {}, icon('camera'), 'Ask what LittleBot sees')),
      h('p', { class: 'muted', text: 'LittleBot takes one photo with its camera and sends it with your question to ChatGPT - only when you press the button, or when someone asks it by voice (for example “how many fingers am I holding up?”). The photo is kept in memory just long enough to send, never stored on LittleBot and never shown here; you only see the answer. Needs “Let the AI look through the camera when asked” on in Privacy (off by default).' }),
      h('div', { class: 'stack-sm mt-1' },
        h('div', { class: 'field' }, h('label', { for: 'look-question', text: 'Your question' }), lookQuestion),
        h('label', { class: 'check-row' }, lookSpeak, h('span', { text: 'Say the answer out loud' })),
        h('div', { class: 'btn-row' }, lookButton),
        lookResult,
        lookState)),
    decide.el);

  function renderAccount(d) {
    const a = d.account || {};
    clear(account);
    if (a.signed_in) {
      account.append(
        h('p', {}, 'Signed in as ', h('strong', { text: a.email || 'your ChatGPT account' }), a.plan ? ` (${titleCase(a.plan)} plan)` : ''),
        h('p', { class: 'muted', text: 'The sign-in is stored only on LittleBot and is never sent to this page.' }),
        h('div', { class: 'btn-row' }, button('Sign out', { kind: 'soft', iconName: 'logout', onClick: () => act(() => post('/chatgpt/sign-out', {}), 'Signed out of ChatGPT.') })));
    } else if (a.pending) {
      const url = a.pending.verification_url;
      account.append(
        h('p', { text: 'On your phone or computer, open this page, log in to ChatGPT and enter the code:' }),
        h('p', {}, h('a', { href: url, target: '_blank', rel: 'noopener noreferrer', text: url.replace(/^https:\/\//, '') })),
        h('p', { class: 'sign-in-code', text: a.pending.user_code }),
        h('p', { class: 'muted', text: `Waiting for your approval… the code expires in ${fmtDuration(a.pending.expires_in)}.` }),
        h('div', { class: 'btn-row' }, button('Cancel', { kind: 'soft', iconName: 'x', onClick: () => act(() => post('/chatgpt/sign-in/cancel', {})) })));
    } else {
      account.append(
        h('p', { class: 'muted', text: 'Uses your own ChatGPT plan, no API key: GPT-Live, camera looks and the AI voice’s last fallback. LittleBot shows a code; you approve it on OpenAI’s website with your ChatGPT login.' }),
        h('div', { class: 'btn-row' }, button('Sign in with ChatGPT', { kind: 'primary', iconName: 'key', onClick: () => act(() => post('/chatgpt/sign-in', {})) })));
      if (d.privacy && !d.privacy.cloud_enabled) account.append(banner('info', 'lock', 'Cloud communication is off', 'Turn it on in Privacy before signing in.'));
    }
    if (a.error) account.append(banner('warn', 'alert', 'Sign-in did not finish', a.error));
  }

  function renderLive(d) {
    const l = d.live || {};
    clear(live);
    if (l.active) {
      live.append(
        h('dl', { class: 'kv' },
          h('dt', { text: 'Now' }), h('dd', { text: LIVE_PHASES[l.phase] || l.phase || '–' }),
          h('dt', { text: 'Time left' }), h('dd', { text: fmtClock(l.remaining_s) }),
          l.voice_in_use ? [h('dt', { text: 'Voice' }), h('dd', { text: titleCase(l.voice_in_use) })] : null,
          l.photos != null ? [h('dt', { text: 'Photos this call' }), h('dd', { text: String(l.photos) })] : null),
        l.captions?.length
          ? h('div', { class: 'captions', 'aria-live': 'polite' }, l.captions.map((c) => (c.who === 'note'
            ? h('p', { class: 'caption-note', text: c.text })
            : h('p', {}, h('strong', { text: c.who === 'heard' ? 'Heard: ' : 'LittleBot: ' }), c.text))))
          : null,
        h('div', { class: 'btn-row' }, button('Stop live voice', { kind: 'danger', iconName: 'stop', onClick: () => act(() => post('/chatgpt/live/stop', {}), 'Live voice stopped.') })));
      return;
    }
    if (!l.available) live.append(banner('info', 'info', 'Not installed on this robot yet', 'Live voice needs the “live” extra (aiortc). See docs/CHATGPT.md.'));
    live.append(
      h('label', { class: 'check-row' }, present, h('span', { text: 'I am with my child and will stay for the whole conversation.' })),
      h('div', { class: 'btn-row' }, button('Start live voice', {
        kind: 'primary', iconName: 'mic',
        onClick: () => {
          if (!present.checked) { toast('Please confirm you are with your child.', 'error'); return null; }
          return act(() => post('/chatgpt/live/start', { parent_present: true }, { timeout: 30000 }), 'Live voice starting…');
        },
      })));
    if (l.blocked && !['parent_not_present', 'already_running'].includes(l.blocked) && l.blocked_detail) live.append(h('p', { class: 'muted', text: l.blocked_detail }));
    const last = l.last_call;
    if (last) {
      if (last.safety_stop) live.append(banner('danger', 'shield', 'Last call was stopped by the safety rules', `It broke the “${last.safety_stop}” rule, so LittleBot cut it off.`));
      else if (last.error) live.append(banner('warn', 'alert', 'Last call', last.error));
      else {
        const extra = [last.voice ? `voice: ${titleCase(last.voice)}` : '', last.photos ? `${last.photos} photo${last.photos === 1 ? '' : 's'}` : ''].filter(Boolean).join(', ');
        live.append(h('p', { class: 'muted', text: `Last call: ${last.ended_reason} after ${fmtDuration(last.duration_s)}${extra ? ` (${extra})` : ''}.` }));
      }
    }
  }

  async function act(fn, ok) {
    const r = await app.act(fn, ok);
    if (r && (r.account || r.live)) fillChatGPT(r);
    schedule(300);
    return r;
  }

  const LOOK_FIX = { ai_camera_off: true, camera_off: true, cloud_off: true };
  function renderLook(st) {
    clear(lookState);
    if (!st) return;
    if (st.blocked) {
      const why = st.blocked_detail || 'LittleBot can’t look right now.';
      lookState.append(LOOK_FIX[st.blocked]
        ? h('div', { class: 'banner info' }, icon('lock'), h('div', {}, h('strong', { text: 'Can’t look right now' }), h('span', {}, `${why} `, h('a', { href: '#/privacy', text: 'Open Privacy' }))))
        : banner('info', 'info', 'Can’t look right now', why));
    }
    lookState.append(h('p', { class: 'muted look-count', text: `Photos sent today: ${Number(st.photos_today) || 0}` }));
  }

  async function runLook() {
    const question = lookQuestion.value.trim();
    clear(lookResult).append(h('p', { class: 'muted', text: 'Taking one photo and asking ChatGPT…' }));
    let r;
    try {
      r = await post('/chatgpt/look', { ...(question ? { question } : {}), speak: lookSpeak.checked }, { timeout: 90000 });
    } catch (e) {
      clear(lookResult);
      if (e.status !== 401) lookResult.append(banner('warn', 'alert', 'No answer', e.message || 'Something went wrong.'));
      schedule(300);
      return;
    }
    const res = r.result || {};
    clear(lookResult).append(h('div', { class: 'look-answer' },
      h('span', { class: 'muted', text: question ? `“${question}”` : 'What LittleBot sees' }),
      h('p', { text: res.answer || '(no answer)' }),
      res.latency_ms != null ? h('span', { class: 'muted', text: `Answered in ${(res.latency_ms / 1000).toFixed(1)} s${r.spoken ? ', and said out loud' : ''}.` }) : null));
    if (r.look) renderLook(r.look);
    schedule(300);
  }

  const STOPPED = { timer: 'the timer', video: 'the video', sound: 'what it was saying or singing', game: 'the game' };
  const WAKE_RESULTS = { starting: 'starting the voice…', started: 'the voice started', connected: 'the voice started', blocked: 'the voice could not start', failed: 'the voice did not start' };
  function renderWake(w) {
    clear(wakeState);
    if (!w) return;
    wakeSwitch.set(w.enabled);
    if (w.enabled && w.state === 'unavailable') {
      wakeState.append(banner('info', 'info', w.model_missing ? 'The wake-word model is missing' : 'The wake word isn’t available', w.detail || ''));
    } else if (w.enabled) {
      wakeState.append(h('p', { class: `muted wake-state ${w.listening ? 'listening' : ''}` }, w.listening ? [icon('mic'), ' '] : null, w.detail || ''));
    } else if (w.unavailable_detail) {
      wakeState.append(h('p', { class: 'muted', text: `Not ready on this robot yet: ${w.unavailable_detail}` }));
    }
    const last = w.last_heard;
    if (last && last.phrase) {
      const ago = last.at ? ` ${fmtDuration(Date.now() / 1000 - last.at)} ago` : '';
      const why = ['blocked', 'failed'].includes(last.result) && last.detail ? ` (${last.detail})` : '';
      wakeState.append(h('p', { class: 'muted', text: `Last heard “${last.phrase}”${ago}: ${WAKE_RESULTS[last.result] || last.result}${why}.` }));
    }
    const stop = w.last_stop;
    if (stop && stop.said) {
      const ago = stop.at ? ` ${fmtDuration(Date.now() / 1000 - stop.at)} ago` : '';
      wakeState.append(h('p', { class: 'muted', text: `Last told “${stop.said}”${ago}: stopped ${STOPPED[stop.what] || 'what it was doing'}.` }));
    }
  }

  function fillChatGPT(d) {
    const fast = Boolean(d.account?.pending || d.live?.active);
    renderAccount(d);
    renderLive(d);
    renderLook(d.look);
    renderWake(d.wake);
    if (fast !== wasFast) { wasFast = fast; schedule(fast ? 1000 : 10000); }
  }

  let pollTimer = null;
  let wasFast = false;
  function schedule(ms) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      if (!document.hidden) {
        try { fillChatGPT(await get('/chatgpt')); } catch { /* shown on the next successful poll */ }
      }
      schedule(wasFast ? 1000 : 10000);
    }, ms);
  }

  function fill(d) {
    const st = d.settings || {};
    shareName.set(st.share_child_name);
    cloudVoice.set(st.enabled);
    if (document.activeElement !== maxWords) maxWords.value = st.max_words ?? '';
    const u = d.usage || {};
    usage.textContent = u.limit
      ? `The AI voice’s brain today: ${u.requests_today ?? 0} of ${u.limit} requests (assistant.max_requests_per_day).`
      : `The AI voice’s brain today: ${u.requests_today ?? 0} requests (no daily cap).`;
    clear(notices);
    if (d.privacy?.offline_mode) notices.append(banner('info', 'info', 'Offline mode', 'LittleBot is running in offline mode, so the AI voice is not available.'));
    if (!d.policy?.cloud_ai_age_ok) notices.append(banner('info', 'shield', 'The AI voice is off for your child’s age', `Your child is under the minimum age set for the cloud brain (${d.policy?.min_age_months_for_cloud ?? 0} months, ai.min_age_months_for_cloud), or no age is set.`));
  }

  get('/ai').then(fill).catch((e) => notices.append(banner('danger', 'alert', 'Could not load the AI settings', e.message)));
  get('/chatgpt').then(fillChatGPT).catch((e) => { clear(account).append(banner('danger', 'alert', 'Could not load the ChatGPT account', e.message)); });
  schedule(10000);
  return { el, destroy() { clearTimeout(pollTimer); decide.destroy(); } };
}
