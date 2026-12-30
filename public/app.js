const { Room, RoomEvent, Track, createLocalAudioTrack } = window.LivekitClient;
const $ = (id) => document.getElementById(id);

let room = null;
let mic = null;
let mode = 'ptt';
let wantLive = false; // what the user is asking for; the mic follows this
let syncing = false;
let session = 0; // goes up on every join/leave so stale work can tell it is stale
let wakeLock = null;

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/* ---------- joining ---------- */

class JoinError extends Error {}

async function requestToken(name, passcode) {
  const response = await fetch('/api/join', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, passcode }),
  });
  const body = await response.json();
  if (!response.ok) throw new JoinError(body.error);
  return body;
}

async function connect(credentials, mySession) {
  const { url, token } = await requestToken(credentials.name, credentials.passcode);
  const next = new Room();

  for (const event of [
    RoomEvent.ParticipantConnected, RoomEvent.ParticipantDisconnected,
    RoomEvent.ActiveSpeakersChanged, RoomEvent.TrackMuted, RoomEvent.TrackUnmuted,
    RoomEvent.TrackPublished, RoomEvent.TrackUnpublished, RoomEvent.LocalTrackPublished,
  ]) next.on(event, render);

  // We own one audio element per track: LiveKit recycles the ones it creates,
  // and may already have detached them by the time we hear about it.
  const players = new Map();
  next.on(RoomEvent.TrackSubscribed, (track) => {
    if (track.kind !== Track.Kind.Audio) return;
    const player = document.createElement('audio');
    players.set(track, player);
    $('audio').append(player);
    track.attach(player);
  });
  next.on(RoomEvent.TrackUnsubscribed, (track) => {
    track.detach();
    players.get(track)?.remove();
    players.delete(track);
  });
  next.on(RoomEvent.AudioPlaybackStatusChanged, render);
  for (const event of [RoomEvent.SignalReconnecting, RoomEvent.Reconnecting]) {
    next.on(event, () => setStatus('Reconnecting…'));
  }
  next.on(RoomEvent.Reconnected, () => setStatus('Connected', true));
  next.on(RoomEvent.Disconnected, () => {
    for (const player of players.values()) player.remove();
    players.clear();
    if (mySession === session && room === next) rejoin(credentials, mySession);
  });

  try {
    await next.connect(url, token);
    if (mySession !== session) return void next.disconnect();
    room = next;
    setStatus('Connected', true);
    room.startAudio().catch(() => {}); // if blocked, the "turn on sound" button shows
    render();
    await publishMic(next, mySession);
  } catch (error) {
    if (room === next) room = null;
    next.disconnect();
    throw error;
  }
}

async function publishMic(target, mySession) {
  let track;
  try {
    track = await createLocalAudioTrack({ echoCancellation: true, noiseSuppression: true, autoGainControl: true });
  } catch {
    showNotice('Microphone is blocked, so you can only listen. Allow it in your browser settings, then rejoin.');
    return;
  }
  // Mute before publishing so nobody is on air the moment they join.
  await track.mute();
  if (mySession !== session || room !== target) return track.stop();
  await target.localParticipant.publishTrack(track);
  if (mySession !== session || room !== target) return track.stop();
  mic = track;
  syncMic();
}

async function rejoin(credentials, mySession) {
  room = null;
  mic = null;
  if (mode === 'ptt') wantLive = false;
  render();
  for (let delay = 1000; mySession === session; delay = Math.min(delay * 2, 10_000)) {
    setStatus('Connection lost. Rejoining…');
    await wait(delay);
    if (mySession !== session) return;
    try {
      return await connect(credentials, mySession);
    } catch (error) {
      if (mySession !== session) return;
      if (error instanceof JoinError) return leave(error.message);
    }
  }
}

function leave(message = '') {
  session++;
  const old = room;
  room = null;
  mic = null;
  wantLive = false;
  old?.disconnect();
  wakeLock?.release().catch(() => {});
  wakeLock = null;
  $('comms').hidden = true;
  $('join').hidden = false;
  $('join-error').textContent = message;
}

$('join').addEventListener('submit', async (event) => {
  event.preventDefault();
  const credentials = { name: $('name').value.trim(), passcode: $('passcode').value };
  const mySession = ++session;
  $('join-button').disabled = true;
  $('join-error').textContent = '';
  showNotice('');
  setMode('ptt');
  try {
    // Shown first so a slow microphone prompt does not hide the crew list.
    setStatus('Connecting…');
    $('join').hidden = true;
    $('comms').hidden = false;
    keepScreenOn();
    await connect(credentials, mySession);
    localStorage.setItem('crew-name', credentials.name);
  } catch (error) {
    if (mySession === session) {
      leave(error instanceof JoinError ? error.message : 'Could not connect. Check your signal and try again.');
    }
  } finally {
    $('join-button').disabled = false;
  }
});

$('leave').addEventListener('click', () => leave());
$('name').value = localStorage.getItem('crew-name') ?? '';

/* ---------- talking ---------- */

function setLive(live) {
  wantLive = live && Boolean(mic);
  syncMic();
}

// One loop at a time drives the mic to the latest wantLive, so a quick
// press-and-release can never finish out of order and leave a mic open.
async function syncMic() {
  render();
  if (syncing) return;
  syncing = true;
  try {
    while (mic && mic.isMuted === wantLive) {
      await (wantLive ? mic.unmute() : mic.mute());
      render();
    }
  } catch {
    wantLive = false;
    mic?.mute().catch(() => {});
    showNotice('The microphone stopped working. Leave and rejoin.');
  } finally {
    syncing = false;
    render();
  }
}

function setMode(next) {
  mode = next;
  for (const button of $('modes').children) {
    button.setAttribute('aria-pressed', String(button.dataset.mode === mode));
  }
  setLive(false);
}
$('modes').addEventListener('click', (event) => {
  if (event.target.dataset.mode) setMode(event.target.dataset.mode);
});

const talk = $('talk');
const release = () => { if (mode === 'ptt' && wantLive) setLive(false); };
talk.addEventListener('pointerdown', (event) => {
  if (mode !== 'ptt' || event.button !== 0) return;
  talk.setPointerCapture(event.pointerId);
  setLive(true);
});
for (const name of ['pointerup', 'pointercancel', 'lostpointercapture']) talk.addEventListener(name, release);
talk.addEventListener('click', () => { if (mode === 'open') setLive(!wantLive); });
talk.addEventListener('contextmenu', (event) => event.preventDefault());

// Space bar works as push-to-talk on a laptop.
const isTalkKey = (event) =>
  event.code === 'Space' && mode === 'ptt' && !$('comms').hidden &&
  (event.target === talk || !event.target.closest('button, input'));
addEventListener('keydown', (event) => {
  if (!isTalkKey(event)) return;
  event.preventDefault();
  if (!event.repeat) setLive(true);
});
addEventListener('keyup', (event) => { if (event.code === 'Space') release(); });
addEventListener('blur', release);

/* ---------- screen ---------- */

async function keepScreenOn() {
  const mySession = session;
  try {
    const lock = await navigator.wakeLock?.request('screen');
    if (!lock) return;
    if (mySession === session) wakeLock = lock;
    else lock.release();
  } catch { /* not supported, or low-power mode */ }
}
document.addEventListener('visibilitychange', () => {
  if (document.hidden) release();
  else if (!$('comms').hidden) keepScreenOn();
});

function setStatus(text, ok = false) {
  $('status').textContent = text;
  $('status').classList.toggle('ok', ok);
}

function showNotice(text) {
  $('notice').textContent = text;
  $('notice').hidden = !text;
}

$('enable-sound').addEventListener('click', () => room?.startAudio().catch(() => {}));

function render() {
  const live = Boolean(mic && !mic.isMuted);
  talk.disabled = !mic;
  talk.classList.toggle('live', live);
  if (mode === 'ptt') talk.textContent = live ? 'TALKING' : 'Hold to talk';
  else talk.textContent = live ? 'LIVE – tap to mute' : 'Muted – tap to talk';

  $('enable-sound').hidden = !room || room.canPlaybackAudio;

  const people = room ? [room.localParticipant, ...room.remoteParticipants.values()] : [];
  $('count').textContent = people.length;
  $('crew').replaceChildren(...people.map((person) => {
    const row = document.createElement('li');
    const name = document.createElement('span');
    const state = document.createElement('span');
    name.textContent = (person.name || 'Crew') + (person.isLocal ? ' (you)' : '');
    const talking = person.isMicrophoneEnabled && person.isSpeaking;
    row.classList.toggle('speaking', talking);
    if (talking) state.textContent = 'Talking';
    else if (person.isMicrophoneEnabled) state.textContent = 'Mic open';
    else state.textContent = person.getTrackPublication(Track.Source.Microphone) ? 'Muted' : 'Listening only';
    row.append(name, state);
    return row;
  }));
}
