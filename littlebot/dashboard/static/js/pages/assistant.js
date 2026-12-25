// Assistant: type to LittleBot (the same brain as its voice), intercom, notes to its screen, which voice pipeline
// is on and why, its voices and models (voice_setup_panel.js), Spotify (connect, what plays, where music plays
// from), and what its skills hold right now (lists, reminders, memories, games ...). The AI cards (what the AI may
// know, the ChatGPT account, GPT-Live and the wake word, camera looks, the decider) come from ai_panel.js.

import { get, post, upload, uploadStream } from '../api.js';
import { append, banner, button, clear, h, icon, pageHead, setText, switchRow, toast } from '../ui.js';
import { aiPanel } from './ai_panel.js';
import { androidPanel } from './android_panel.js';
import { callsPanel } from './calls_panel.js';
import { calendarPanel } from './calendar_panel.js';
import { doorbellPanel } from './doorbell_panel.js';
import { doorcamPanel } from './doorcam_panel.js';
import { mirrorPanel } from './mirror_panel.js';
import { nanitPanel } from './nanit_panel.js';
import { screenPanel } from './screen_panel.js';
import { homecamsPanel } from './homecams_panel.js';
import { voiceSetupPanel } from './voice_setup_panel.js';
import { wakeClipsPanel } from './wake_clips_panel.js';

const SPEAK_KEY = 'littlebot.assistant.speak';
const ANSWER_KEY = 'littlebot.assistant.answer';
// where an answer is spoken: [value, label]
const ANSWER_FROM = [['robot', 'LittleBot speaks the answer'], ['phone', 'This phone speaks the answer (LittleBot’s voice)'], ['both', 'Both speak the answer'], ['none', 'No voice: text only']];
const KEY_HELP = {
  assemblyai: 'ASSEMBLYAI_API_KEY: speech-to-text that knows when you have finished talking',
  cartesia: 'CARTESIA_API_KEY: the main natural voice',
  elevenlabs: 'ELEVENLABS_API_KEY: the backup speech-to-text (Scribe) and a voice to compare',
  fish: 'FISH_API_KEY: Fish Audio, a voice to compare',
  dashscope: 'DASHSCOPE_API_KEY: Qwen, a voice to compare',
  anthropic: 'ANTHROPIC_API_KEY: Claude, the brain',
};

const SPOTIFY_DEVELOPER = 'https://developer.spotify.com/dashboard'; // a link the owner opens (nothing is loaded)
const MUSIC_FROM = [
  ['auto', 'Spotify when it’s ready, else YouTube (recommended)'],
  ['spotify', 'Always Spotify'],
  ['youtube', 'Always YouTube'],
];

// Spotify (littlebot/skills/spotify.py, docs/SPOTIFY.md): connect with PKCE (the Client ID, Spotify's page in a new
// tab, then the address it lands on pasted back), whether the robot's Spotify speaker is visible, what it plays.
function spotifySection(app) {
  const body = h('div', { class: 'stack-sm' });
  const cidInput = h('input', { class: 'input', id: 'spotify-client-id', maxlength: 80, autocomplete: 'off', spellcheck: 'false', placeholder: '32 letters and numbers' });
  const pasteInput = h('textarea', { class: 'input', id: 'spotify-paste', rows: 2, maxlength: 4000, spellcheck: 'false', placeholder: 'http://127.0.0.1:8888/callback?code=…&state=…' });
  const provider = h('select', { id: 'music-provider' }, MUSIC_FROM.map(([value, text]) => h('option', { value, text })));
  provider.addEventListener('change', () => app.act(() => post('/assistant/music/provider', { provider: provider.value }), 'Saved.'));
  const linkBox = h('p', { class: 'muted small' });
  let shownKey = '';

  const saveBtn = button('Save', { kind: 'soft small', onClick: async () => {
    const cid = cidInput.value.trim();
    if (cid && await app.act(() => post('/assistant/spotify/client_id', { client_id: cid }), 'Client ID saved.')) refresh(true);
  } });
  const connectBtn = button('Connect Spotify', { kind: 'primary', iconName: 'external', onClick: async () => {
    const tab = window.open('about:blank', '_blank'); // opened now: a tab opened after the request is often blocked
    const cid = cidInput.value.trim();
    const res = await app.act(() => post('/assistant/spotify/connect', cid ? { client_id: cid } : {}));
    if (!res || !res.url) { if (tab) tab.close(); return; }
    if (tab) { try { tab.opener = null; } catch { /* other origin */ } tab.location.href = res.url; }
    clear(linkBox);
    linkBox.append('No new tab? ', h('a', { href: res.url, target: '_blank', rel: 'noopener noreferrer', text: 'Open Spotify’s sign-in page' }), '.');
    refresh(true);
  } });
  const finishBtn = button('Finish connecting', { kind: 'primary', iconName: 'check', onClick: async () => {
    const url = pasteInput.value.trim();
    if (!url) { toast('Paste the address from the address bar first.', 'error'); return; }
    if (await app.act(() => post('/assistant/spotify/finish', { url }), 'Spotify is connected.')) {
      pasteInput.value = '';
      clear(linkBox);
      refresh(true);
    }
  } });
  const disconnectBtn = button('Disconnect Spotify', { kind: 'soft small', iconName: 'logout', onClick: async () => {
    if (await app.act(() => post('/assistant/spotify/disconnect'), 'Spotify is disconnected.')) refresh(true);
  } });
  const ctl = (action, label, iconName) => button(label, { kind: 'soft small', iconName, onClick: async () => {
    if (await app.act(() => post('/assistant/spotify/control', { action }))) refresh(true);
  } });
  const dot = (on, text) => h('li', {}, h('span', { class: on ? 'ok-dot' : 'off-dot', text: on ? '● ' : '○ ' }), text);

  function render(s) {
    const now = s.now && s.now.on_littlebot && s.now.title ? s.now : null;
    const key = JSON.stringify([s.error, s.connected, s.pending, s.device, s.receiver, s.blocked, s.client_id, s.provider, s.last_error, now && [now.title, now.artist, now.playing]]);
    if (key === shownKey) return; // unchanged: keep what is being typed (and its focus)
    shownKey = key;
    clear(body);
    if (s.error) { body.append(h('p', { class: 'muted', text: s.error })); return; }
    if (document.activeElement !== cidInput) cidInput.value = s.client_id || '';
    provider.value = s.provider || 'auto';
    const dev = s.device;
    const name = `“${s.device_name || 'LittleBot'}”`;
    let speaker = `LittleBot’s Spotify speaker (${name}): connect first.`;
    const rcv = s.receiver; // what the robot's own receiver (Soloist) says about itself: a hint only
    if (s.connected && s.available && dev) {
      speaker = dev.visible ? `LittleBot’s Spotify speaker (${name}) is ready${dev.volume != null ? `, volume ${dev.volume}%` : ''}.`
        : rcv && rcv.running === false ? `LittleBot’s Spotify speaker (${name}) isn’t running on the robot: run scripts/setup_spotify.sh --check on the robot.`
        : rcv && rcv.signed_in === false ? `LittleBot’s Spotify speaker (${name}) is running but isn’t signed in: pick ${name} once in the Spotify app on the same Wi-Fi (or run scripts/setup_spotify.sh --pair on the robot).`
        : `LittleBot’s Spotify speaker (${name}) isn’t visible: run scripts/setup_spotify.sh on the robot, then pick ${name} once in the Spotify app on the same Wi-Fi.`;
    } else if (s.connected) speaker = `LittleBot’s Spotify speaker (${name}): not checked.`;
    append(body, [
      h('p', { class: 'muted', text: 'LittleBot plays your Spotify on its own speaker, and it is the default for music (“play some jazz”, “play my liked songs”). It needs Spotify Premium. How to set it up: docs/SPOTIFY.md.' }),
      h('ul', { class: 'plain-list' }, dot(s.connected, s.connected ? 'Connected to Spotify.' : 'Not connected yet.'), dot(!!(dev && dev.visible), speaker)),
      s.connected && s.blocked ? banner('info', 'lock', 'Spotify is off right now', s.blocked_text || '') : null,
      s.last_error ? h('p', { class: 'muted small', text: `Last problem: ${s.last_error}` }) : null,
    ]);
    if (s.connected) {
      append(body, [
        now ? h('p', {}, h('strong', { text: now.playing ? 'Playing: ' : 'Paused: ' }), `${now.title}${now.artist ? ` · ${now.artist}` : ''}`)
          : h('p', { class: 'muted', text: 'Nothing is playing on LittleBot. Say “play some jazz”.' }),
        now ? h('div', { class: 'btn-row' }, now.playing ? ctl('pause', 'Pause', 'pause') : ctl('resume', 'Play', 'play'), ctl('next', 'Next', 'skip')) : null,
        h('div', { class: 'field mt-2' }, h('label', { for: 'music-provider', text: 'Music plays from' }), provider),
        h('div', { class: 'btn-row mt-2' }, disconnectBtn),
      ]);
      return;
    }
    append(body, [
      h('ol', {},
        h('li', {}, 'On ', h('a', { href: SPOTIFY_DEVELOPER, target: '_blank', rel: 'noopener noreferrer', text: 'developer.spotify.com' }),
          ', create an app for the Web API, with this Redirect URI exactly: ', h('code', { text: s.redirect_uri || 'http://127.0.0.1:8888/callback' })),
        h('li', {}, 'Copy the app’s Client ID below and press Connect Spotify; approve on Spotify’s page.'),
        h('li', {}, 'You land on a page that doesn’t load (127.0.0.1): that’s expected. Copy the whole address from its address bar and paste it below.')),
      h('div', { class: 'field' }, h('label', { for: 'spotify-client-id', text: 'Client ID' }), h('div', { class: 'row gap' }, cidInput, saveBtn)),
      h('div', { class: 'btn-row mt-2' }, connectBtn), linkBox,
      s.pending ? h('div', { class: 'field mt-2' }, h('label', { for: 'spotify-paste', text: 'The address you landed on' }), pasteInput, h('div', { class: 'btn-row mt-2' }, finishBtn)) : null,
    ]);
  }

  async function refresh(force) {
    if (force) shownKey = '';
    try { render(await get('/assistant/spotify')); } catch (e) { render({ error: e.message || 'Spotify isn’t available.' }); }
  }

  const el = h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, icon('music'), 'Spotify')), body);
  return { el, refresh };
}

function loadSpeak() {
  try { return localStorage.getItem(SPEAK_KEY) === '1'; } catch { return false; }
}
function loadAnswer() {
  try {
    const v = localStorage.getItem(ANSWER_KEY);
    if (ANSWER_FROM.some(([k]) => k === v)) return v;
  } catch { /* private mode */ }
  return loadSpeak() ? 'robot' : 'none';
}
function saveAnswer(v) {
  try { localStorage.setItem(ANSWER_KEY, v); } catch { /* private mode */ }
}
// This phone (or computer) says a reply: in LittleBot's own voice (the robot makes the sound, the phone plays it),
// or, when that isn't available, with the phone's built-in voice.
// One <audio> for the page: phones only let a page play sound after a tap, so every tap on Talk / Send "unlocks"
// it with a moment of silence, and the answer then plays on the same element.
const SILENCE = 'data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=';
let player = null;
function unlockPhoneVoice() {
  try {
    if (!player) player = new Audio();
    if (!player.paused && player.src !== SILENCE) return; // an answer is playing: leave it
    player.src = SILENCE;
    const p = player.play();
    if (p && p.catch) p.catch(() => {});
  } catch { /* no audio on this browser */ }
}
function builtInSay(text) {
  try {
    if (!('speechSynthesis' in window) || !text) return;
    const synth = window.speechSynthesis;
    if (synth.speaking || synth.pending) synth.cancel();
    // Android drops a speak() that comes straight after cancel(): give it a moment
    setTimeout(() => { try { synth.resume(); synth.speak(new SpeechSynthesisUtterance(text)); } catch { /* no voice */ } }, 150);
  } catch { /* no voice */ }
}
// Sounds for this phone, one after another (an answer comes sentence by sentence). `onIdle` runs when the last
// one has finished.
const sounds = [];
let sounding = false;
let onSoundsIdle = null;
function playNext() {
  const src = sounds.shift();
  if (!src) { sounding = false; if (onSoundsIdle) onSoundsIdle(); return; }
  sounding = true;
  try {
    if (!player) player = new Audio();
    player.onended = playNext;
    player.onerror = playNext;
    player.src = src;
    const p = player.play();
    if (p && p.catch) p.catch(() => playNext());
  } catch { playNext(); }
}
function queueSound(base64, type) {
  sounds.push(`data:${type || 'audio/wav'};base64,${base64}`);
  if (!sounding) playNext();
}
function stopSounds() {
  sounds.length = 0;
  sounding = false;
  try { if (player) { player.onended = null; player.onerror = null; player.pause(); } } catch { /* nothing playing */ }
}
async function phoneSay(text) {
  if (!text) return;
  try {
    const res = await post('/assistant/voice', { text: text.slice(0, 1500) }, { timeout: 30000 });
    queueSound(res.audio, res.type);
  } catch {
    builtInSay(text);
  }
}

export default {
  mount(view, app) {
    let answer = loadAnswer(); // robot | phone | both | none
    let recorder = null; // the microphone while a spoken message is being recorded
    let busy = false;
    let timer = null;

    // ---------- chat
    const log = h('div', { class: 'chat-log', 'aria-live': 'polite' });
    const input = h('textarea', { class: 'input', rows: 2, maxlength: 2000, placeholder: 'Ask LittleBot anything… (Enter to send)' });
    const sendBtn = button('Send', { kind: 'primary', iconName: 'sparkles', onClick: () => send() });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
    });
    const answerSel = h('select', { class: 'input', 'aria-label': 'Where the answer is spoken' }, ANSWER_FROM.map(([v, label]) => h('option', { value: v, text: label })));
    answerSel.value = answer;
    answerSel.addEventListener('change', () => { answer = answerSel.value; saveAnswer(answer); });
    const speakRow = h('div', { class: 'field mt-2' }, h('label', { text: 'Spoken answer' }), answerSel);
    const robotSpeaks = () => answer === 'robot' || answer === 'both';
    const phoneSpeaks = () => answer === 'phone' || answer === 'both';

    // Talk: one tap starts a conversation through this phone's microphone. Each time you stop talking, what you
    // said goes to LittleBot (which turns it into words and answers, sentence by sentence), and the phone goes
    // back to listening when the answer is over. Stop (or two minutes of quiet) ends it. Browsers only give a
    // page the microphone on a secure address (https or this computer itself); on plain http the phone's own
    // recorder opens instead (a file picker that records).
    const QUIET_MS = 700; // this long quiet after speech: the turn is over
    const RESTART_MS = 6000; // nothing said for this long: the recording starts afresh (no long silences sent)
    const GIVE_UP_MS = 120000; // nothing said for this long: the conversation ends
    const BARGE_TICKS = 4; // this many loud moments in a row (about 0.3 s) while it answers: you are talking over it
    let talkAbort = null; // stops waiting for the answer being given
    const micLive = !!(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
    const fileIn = h('input', { type: 'file', accept: 'audio/*', capture: 'microphone', hidden: true });
    fileIn.addEventListener('change', () => { const f = fileIn.files && fileIn.files[0]; fileIn.value = ''; if (f) talk(f); });
    const micBtn = button('Talk', { iconName: 'mic', ariaLabel: 'Talk to LittleBot', onClick: () => toggleMic() });
    const micHelp = h('p', { class: 'muted small', text: micLive ? 'Talk: tap once and just talk. It answers each time you stop, and keeps listening until you tap Stop.' : 'Talk: your phone’s recorder opens; record what you want to say and pick it. (Or use the microphone key on your phone’s keyboard to dictate into the box.)' });
    let convo = null; // the open conversation: { stream, actx, watch, rec, state: 'listening' | 'answering' }

    function showMic(on, note) {
      micBtn.classList.toggle('danger', on);
      const label = micBtn.querySelector('span:last-child');
      if (label) setText(label, on ? 'Stop' : 'Talk');
      micBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
      micBtn.dataset.state = on ? (note || 'listening') : 'off';
    }

    function endConvo() {
      const c = convo;
      convo = null;
      recorder = null;
      if (c) {
        if (c.watch) clearInterval(c.watch);
        try { if (c.rec && c.rec.state !== 'inactive') { c.rec.ondataavailable = null; c.rec.onstop = null; c.rec.stop(); } } catch { /* already stopped */ }
        if (c.actx) c.actx.close().catch(() => {});
        c.stream.getTracks().forEach((t) => t.stop());
      }
      onSoundsIdle = null;
      stopSounds();
      if (talkAbort) talkAbort.abort();
      showMic(false);
    }

    async function toggleMic() {
      if (!micLive) { if (!busy) { if (phoneSpeaks()) unlockPhoneVoice(); fileIn.click(); } return; }
      if (convo) { endConvo(); return; }
      if (busy) return;
      if (phoneSpeaks()) unlockPhoneVoice(); // phones only let a page play sound after a tap: this is the tap
      let stream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      } catch {
        toast('The microphone isn’t allowed for this page: allow it in your browser, or type instead.', 'error');
        return;
      }
      const c = { stream, actx: null, watch: null, rec: null, state: 'listening', spoke: false, quietSince: Date.now(), startedAt: Date.now(), lastHeard: Date.now() };
      convo = c;
      let an = null;
      let buf = null;
      try {
        c.actx = new (window.AudioContext || window.webkitAudioContext)();
        an = c.actx.createAnalyser();
        an.fftSize = 1024;
        c.actx.createMediaStreamSource(stream).connect(an);
        buf = new Float32Array(an.fftSize);
      } catch { an = null; }
      let floor = null; // the room's own noise, from the quietest moments
      if (an) {
        c.watch = setInterval(() => {
          if (convo !== c || !c.rec) return;
          an.getFloatTimeDomainData(buf);
          let sum = 0;
          for (let i = 0; i < buf.length; i += 1) sum += buf[i] * buf[i];
          const rms = Math.sqrt(sum / buf.length);
          const now = Date.now();
          if (c.state === 'answering') {
            // Talking over the answer: it stops (here and on LittleBot) and what you are saying is the next turn.
            // The bar is higher than when listening: the phone's own voice leaks into its microphone a little.
            c.loud = rms > Math.max(0.05, (floor || 0) * 5) ? (c.loud || 0) + 1 : 0;
            if (c.loud >= BARGE_TICKS) bargeIn(c);
            else if (!c.loud && now - c.startedAt > 3000) record(c); // no long stretch of the answer's quiet in the next turn
            return;
          }
          floor = floor === null ? rms : Math.min(floor * 1.05 + 0.0002, Math.max(rms, 0.0005));
          if (rms > Math.max(0.015, floor * 3)) { c.spoke = true; c.quietSince = now; c.lastHeard = now; }
          if (c.spoke && now - c.quietSince > QUIET_MS) sendTurn(c);
          else if (!c.spoke && now - c.lastHeard > GIVE_UP_MS) { endConvo(); toast('Talk stopped: nobody spoke for a while.'); }
          else if (!c.spoke && now - c.startedAt > RESTART_MS) listen(c);
        }, 80);
      }
      listen(c);
    }

    // A fresh recording (the one before is dropped).
    function record(c) {
      try { if (c.rec && c.rec.state !== 'inactive') { c.rec.ondataavailable = null; c.rec.onstop = null; c.rec.stop(); } } catch { /* already stopped */ }
      const rec = new MediaRecorder(c.stream);
      c.rec = rec;
      recorder = rec;
      c.chunks = [];
      c.startedAt = Date.now();
      const chunks = c.chunks;
      rec.ondataavailable = (e) => { if (e.data && e.data.size) chunks.push(e.data); };
      rec.start();
    }

    // Listening for the next thing said.
    function listen(c) {
      if (convo !== c) return;
      record(c);
      c.spoke = false;
      c.loud = 0;
      c.quietSince = Date.now();
      c.state = 'listening';
      showMic(true, 'listening');
    }

    // They talked over the answer: quiet at once, and the recording already running (it has their first words)
    // becomes their turn.
    function bargeIn(c) {
      if (convo !== c || c.state !== 'answering') return;
      c.turn = (c.turn || 0) + 1;
      onSoundsIdle = null;
      stopSounds();
      if (talkAbort) talkAbort.abort();
      if (robotSpeaks()) post('/assistant/hush').catch(() => {});
      c.loud = 0;
      c.spoke = true;
      c.quietSince = Date.now();
      c.lastHeard = Date.now();
      c.state = 'listening';
      showMic(true, 'listening');
    }

    // The turn is over: send it, and listen again once the answer has been given.
    function sendTurn(c) {
      if (convo !== c || c.state !== 'listening') return;
      c.state = 'answering';
      c.loud = 0;
      c.turn = (c.turn || 0) + 1;
      const turn = c.turn;
      showMic(true, 'answering');
      const rec = c.rec;
      const chunks = c.chunks;
      rec.onstop = async () => {
        if (convo !== c) return;
        record(c); // listening on while it answers: talking over it interrupts (bargeIn)
        const reply = chunks.length ? await talk(new Blob(chunks, { type: rec.mimeType || 'audio/webm' })) : null;
        if (convo !== c || c.turn !== turn) return; // they talked over it: that turn is already under way
        const again = () => { onSoundsIdle = null; if (convo === c) { c.lastHeard = Date.now(); listen(c); } };
        if (phoneSpeaks() && (sounding || sounds.length)) onSoundsIdle = again; // after the phone has said it
        else if (robotSpeaks() && reply) setTimeout(again, Math.min(20000, 600 + reply.split(/\s+/).length * 330)); // about as long as LittleBot takes to say it
        else again();
      };
      c.rec = null; // nothing is watched until the next recording has started
      try { rec.stop(); } catch { endConvo(); }
    }

    // One recording to LittleBot. The words it heard, then its answer sentence by sentence (and, for the phone's
    // voice, each sentence's sound) arrive as they are ready. Returns the whole answer ('' for none).
    async function talk(file) {
      if (busy) return '';
      busy = true;
      const abort = new AbortController();
      talkAbort = abort;
      sendBtn.disabled = true;
      const mine = bubble('user', '🎤 …');
      let pending = bubble('robot', '…');
      let answer = null;
      let said = '';
      let reply = '';
      let spokenHere = false;
      const onEvent = (ev) => {
        if (ev.heard !== undefined && !ev.done) setText(mine.querySelector('.chat-text'), ev.heard);
        if (ev.sentence) {
          said = said ? `${said} ${ev.sentence}` : ev.sentence;
          if (pending) { pending.remove(); pending = null; }
          if (!answer) answer = bubble('robot', said); else setText(answer.querySelector('.chat-text'), said);
          log.scrollTop = log.scrollHeight;
        }
        if (ev.audio) { spokenHere = true; queueSound(ev.audio, 'audio/wav'); }
        if (ev.no_audio) { spokenHere = true; builtInSay(ev.no_audio); }
        if (ev.done) {
          reply = ev.silent ? '' : (ev.reply || said);
          const secs = (ms) => `${(ms / 1000).toFixed(1)} s`;
          const meta = [ev.model || ev.provider, ev.heard_ms != null ? `heard in ${secs(ev.heard_ms)}` : '', ev.first_ms != null ? `first words +${secs(ev.first_ms)}` : '', ev.sound_ms != null ? `sound +${secs(ev.sound_ms)}` : '', ev.ms != null ? `all ${secs(ev.ms)}` : '', (ev.tools || []).length ? `tools: ${ev.tools.join(', ')}` : ''].filter(Boolean).join(' · ');
          if (answer) { answer.remove(); answer = null; }
          bubble('robot', reply || '(no answer)', meta);
          if (phoneSpeaks() && reply && !spokenHere) phoneSay(reply);
        }
        if (ev.error === 'nothing_heard') mine.remove();
      };
      try {
        await uploadStream(`/assistant/talk?stream=true&speak=${robotSpeaks() ? 'true' : 'false'}&voice=${phoneSpeaks() ? 'true' : 'false'}`, file, (ev) => { if (!abort.signal.aborted) onEvent(ev); }, { signal: abort.signal });
      } catch (e) {
        if (mine.isConnected && mine.querySelector('.chat-text').textContent === '🎤 …') mine.remove();
        if (abort.signal.aborted) { if (answer) { const t = answer.querySelector('.chat-text'); setText(t, `${t.textContent} …`); answer = null; } } // talked over: what was said so far stays
        else if (!(convo && e && e.status === 422)) toast(e.message || 'LittleBot could not answer.', 'error'); // a cough mid-conversation: no fuss
      } finally {
        if (pending) pending.remove();
        if (talkAbort === abort) talkAbort = null;
        busy = false;
        sendBtn.disabled = false;
      }
      return reply;
    }

    function shown(res) {
      const meta = [res.model || res.provider, res.ms != null ? `${(res.ms / 1000).toFixed(1)} s` : '', (res.tools || []).length ? `tools: ${res.tools.join(', ')}` : ''].filter(Boolean).join(' · ');
      bubble('robot', res.silent ? '(no answer)' : (res.reply || '(no answer)'), meta);
      if (phoneSpeaks() && res.reply && !res.silent) phoneSay(res.reply);
    }

    function bubble(who, text, meta) {
      const el = h('div', { class: `chat-msg ${who}` }, h('div', { class: 'chat-text', text }), meta ? h('div', { class: 'muted small', text: meta }) : null);
      log.append(el);
      log.scrollTop = log.scrollHeight;
      return el;
    }

    async function send() {
      const text = input.value.trim();
      if (!text || busy) return;
      busy = true;
      sendBtn.disabled = true;
      input.value = '';
      bubble('user', text);
      const pending = bubble('robot', '…');
      try {
        if (phoneSpeaks()) unlockPhoneVoice();
        const res = await post('/assistant/chat', { text, speak: robotSpeaks() });
        pending.remove();
        shown(res);
      } catch (e) {
        pending.remove();
        toast(e.message || 'LittleBot could not answer.', 'error');
      } finally {
        busy = false;
        sendBtn.disabled = false;
        input.focus();
      }
    }

    // ---------- intercom + note
    const sayInput = h('input', { class: 'input', maxlength: 400, placeholder: 'e.g. Dinner is ready!' });
    const sayBtn = button('Say it', { iconName: 'speaker', onClick: async () => {
      const text = sayInput.value.trim();
      if (!text) return;
      if (await app.act(() => post('/assistant/say', { text }), 'LittleBot is saying it.')) sayInput.value = '';
    } });
    const noteBtn = button('Show on screen', { kind: 'soft', iconName: 'eye', onClick: async () => {
      const text = sayInput.value.trim();
      if (!text) return;
      if (await app.act(() => post('/assistant/note', { text, title: 'Message', say: false }), 'On LittleBot’s screen.')) sayInput.value = '';
    } });
    const glanceBtn = button('Show today at a glance', { kind: 'soft', iconName: 'sun', onClick: () => app.act(() => post('/assistant/glance'), 'Shown on LittleBot.') });

    // ---------- pipeline
    const pipeBody = h('div', { class: 'stack-sm' });
    const talkBtn = button('Start talking', { kind: 'primary', iconName: 'mic', onClick: () => app.act(() => post('/assistant/session/start'), 'LittleBot is listening.') });
    const stopBtn = button('Stop', { kind: 'soft', iconName: 'stop', onClick: () => app.act(() => post('/assistant/session/stop'), 'Stopped.') });

    // ---------- Spotify
    const screen = screenPanel(); // LittleBot's own screen, live, above the chat (screen_panel.js)
    const setup = voiceSetupPanel(app); // what listens, compares, thinks and speaks; the Cartesia voice
    const ai = aiPanel(app); // what the AI may know, ChatGPT, GPT-Live and the wake word, camera looks (ai_panel.js)
    const spotify = spotifySection(app);
    const doorbell = doorbellPanel(app); // doorbell and camera alerts (doorbell_panel.js)
    const doorcam = doorcamPanel(app); // the Aosu door camera's live view through a mirrored phone (doorcam_panel.js)
    const calendars = calendarPanel(app); // each person's calendar and phone (calendar_panel.js)
    const mirror = mirrorPanel(app); // a phone's screen on LittleBot's screen (mirror_panel.js)
    const nanit = nanitPanel(app); // the Nanit baby camera on LittleBot's screen (nanit_panel.js)
    const homecams = homecamsPanel(app); // home cameras (RTSP: the garage) on LittleBot's screen (homecams_panel.js)
    const android = androidPanel(app); // Android on LittleBot's screen, only while it's on it (android_panel.js)
    const calls = callsPanel(app); // WhatsApp video calls on LittleBot's screen (calls_panel.js)
    const wakeClips = wakeClipsPanel(app); // the family's own "hey little bot" clips (wake_clips_panel.js)
    let spotifyTick = 0;

    // ---------- skills
    const skillsBody = h('div', { class: 'stack-sm' });

    // ---------- what it keeps: lists, reminders, memories
    const listsBody = h('div', { class: 'stack-sm' });
    const remindersBody = h('div', { class: 'stack-sm' });
    const memoriesBody = h('div', { class: 'stack-sm' });
    let dataKey = '';

    function row(text, actionLabel, onAction, sub) {
      return h('div', { class: 'row between skill-row' },
        h('div', {}, h('span', { text }), sub ? h('div', { class: 'muted small', text: sub }) : null),
        button(actionLabel, { kind: 'soft small', onClick: onAction }));
    }

    function renderData(d) {
      const key = JSON.stringify(d);
      if (key === dataKey) return;
      dataKey = key;
      clear(listsBody);
      if (!(d.lists || []).length) listsBody.append(h('p', { class: 'muted', text: 'No lists yet. Say “add milk to the shopping list”.' }));
      for (const l of d.lists || []) {
        listsBody.append(h('h3', { class: 'small-head', text: `${l.name} (${l.items.length})` }));
        for (const it of l.items) listsBody.append(row(it.item, 'Done', () => app.act(() => post('/assistant/lists/tick', { list: l.name, id: it.id })).then(refreshData)));
      }
      clear(remindersBody);
      if (!(d.reminders || []).length) remindersBody.append(h('p', { class: 'muted', text: 'Nothing coming up. Say “remind me at 6 to call mom”.' }));
      for (const r of d.reminders || []) {
        const when = new Date(r.at * 1000).toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' });
        remindersBody.append(row(`${r.kind === 'alarm' ? '⏰ ' : ''}${r.label}`, 'Cancel', () => app.act(() => post('/assistant/reminders/cancel', { id: r.id })).then(refreshData),
          `${when}${r.repeat ? ` · ${r.repeat}` : ''}${r.state === 'ringing' ? ' · ringing now' : ''}`));
      }
      clear(memoriesBody);
      if (!(d.memories || []).length) memoriesBody.append(h('p', { class: 'muted', text: 'Nothing yet. Say “remember that…”.' }));
      for (const m of d.memories || []) memoriesBody.append(row(m.text, 'Forget', () => app.act(() => post('/assistant/memories/forget', { id: m.id })).then(refreshData)));
    }

    async function refreshData() {
      try { renderData(await get('/assistant/data')); } catch { /* shown by the poll */ }
    }

    view.append(
      pageHead('Assistant', 'Talk to LittleBot from here, send it messages, and see what it remembers.'),
      h('div', { class: 'stack' },
        screen.el,
        h('section', { class: 'card' },
          h('div', { class: 'card-head' }, h('h2', {}, icon('sparkles'), 'Ask LittleBot')),
          log, h('div', { class: 'row gap ask-row' }, input, micBtn, sendBtn), fileIn, micHelp, speakRow,
          h('div', { class: 'btn-row mt-2' }, button('Forget this conversation', { kind: 'soft small', onClick: async () => {
            if (await app.act(() => post('/assistant/history/clear'), 'Forgotten.')) clear(log);
          } }))),
        h('section', { class: 'card' },
          h('div', { class: 'card-head' }, h('h2', {}, icon('speaker'), 'Intercom')),
          h('p', { class: 'muted', text: 'LittleBot says your message out loud, or shows it big on its screen.' }),
          h('div', { class: 'row gap' }, sayInput), h('div', { class: 'btn-row mt-2' }, sayBtn, noteBtn, glanceBtn)),
        h('section', { class: 'card' },
          h('div', { class: 'card-head' }, h('h2', {}, icon('mic'), 'Voice'), h('div', { class: 'btn-row' }, talkBtn, stopBtn)),
          pipeBody),
        setup.el,
        ai.el,
        wakeClips.el,
        spotify.el,
        calendars.el,
        doorbell.el,
        doorcam.el,
        mirror.el,
        nanit.el,
        homecams.el,
        android.el,
        calls.el,
        h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, icon('star'), 'Lists')), listsBody),
        h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, icon('sun'), 'Reminders and alarms')), remindersBody),
        h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('h2', {}, icon('sparkles'), 'What LittleBot remembers')), memoriesBody),
        h('section', { class: 'card' },
          h('div', { class: 'card-head' }, h('h2', {}, icon('star'), 'Skills right now')),
          skillsBody)));

    function render(data) {
      const a = data.assistant || {};
      clear(pipeBody);
      const using = a.pipeline === 'assistant' ? 'The fast assistant voice (speech-to-text → Claude → natural voice).' : 'GPT-Live (ChatGPT’s voice), as before.';
      append(pipeBody, [
        h('p', {}, h('strong', { text: 'Wake word starts: ' }), using),
        h('p', { class: 'muted', text: a.pipeline_reason || '' }),
        a.active ? banner('info', 'mic', `Listening now: ${a.phase || ''}`, a.detail || '') : null,
        h('ul', { class: 'plain-list' }, Object.entries(a.keys || {}).map(([k, on]) =>
          h('li', {}, h('span', { class: on ? 'ok-dot' : 'off-dot', text: on ? '● ' : '○ ' }), KEY_HELP[k] || k, on ? ' (set)' : ' (not set)'))),
        h('p', { class: 'muted small' }, 'Add or change these on the ', h('a', { href: '#/keys', text: 'Keys page' }), '.'),
        a.last_call ? h('p', { class: 'muted small', text: `Last conversation: ${a.last_call.turns || 0} turn(s), ${a.last_call.seconds || 0} s, ended: ${a.last_call.ended_reason || '–'}${a.last_call.error ? ` (error: ${a.last_call.error})` : ''}` }) : null,
      ]);
      talkBtn.hidden = !!a.active;
      stopBtn.hidden = !a.active;
      clear(skillsBody);
      const skills = data.skills || [];
      if (!skills.length) skillsBody.append(h('p', { class: 'muted', text: 'No skills loaded.' }));
      for (const sk of skills) {
        skillsBody.append(h('div', { class: 'skill-row' },
          h('strong', { text: sk.name || '?' }), sk.available === false ? h('span', { class: 'muted', text: ' (not set up)' }) : null,
          sk.now ? h('pre', { class: 'skill-now', text: sk.now }) : null));
      }
    }

    async function refresh() {
      try { render(await get('/assistant')); } catch { /* the poll shows offline */ }
      refreshData();
      if (spotifyTick++ % 3 === 0) spotify.refresh(); // every 12 s: it asks Spotify itself
    }
    refresh();
    timer = setInterval(refresh, 4000);
    return { destroy() { endConvo(); clearInterval(timer); screen.destroy(); setup.destroy(); ai.destroy(); doorbell.destroy(); doorcam.destroy(); calendars.destroy(); mirror.destroy(); nanit.destroy(); homecams.destroy(); android.destroy(); calls.destroy(); wakeClips.destroy(); } };
  },
};
