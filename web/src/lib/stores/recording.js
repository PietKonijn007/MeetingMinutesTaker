import { get, writable } from 'svelte/store';
import { api, authHeaders } from '$lib/api.js';
import { clearForm, loadForm } from '$lib/recordForm.js';
import { addToast } from '$lib/stores/toasts.js';

/**
 * The recording, shared by every page: live status from the server, and the
 * actions on it. The layout connects it once and it stays connected, so pages
 * only read it and never open a connection of their own.
 */
const LEVELS = 24;

const initial = {
  connected: false,
  known: false,          // false until the first status has arrived
  state: 'idle',         // 'idle' | 'recording'
  meetingId: null,
  elapsedSeconds: 0,
  levels: new Array(LEVELS).fill(0),
  language: null,        // null = auto-detect
  stopsIn: null,         // seconds until it stops because of silence
  pipelines: [],         // meetings being processed
  busy: null,            // 'starting' | 'stopping' | 'cancelling'
  startRequested: false, // the Record page should start as soon as it can
};

function createRecordingStore() {
  const store = writable(initial);
  const { subscribe, update } = store;

  let ws = null;
  let reconnectTimer = null;
  let closed = false;

  // Typed text that still has to be saved: { id, body }
  let draft = null;
  let draftTimer = null;

  // -- live status ---------------------------------------------------------

  async function connect() {
    closed = false;
    if (typeof window === 'undefined' || (ws && ws.readyState <= 1)) return;
    window.addEventListener('pagehide', saveBeforeLeaving); // adding it twice has no effect
    clearTimeout(reconnectTimer);
    try {
      // The handshake can't carry the API key; this request does.
      const res = await fetch('/api/security/ws-token', {
        method: 'POST', headers: authHeaders(),
      });
      if (!res.ok) throw new Error(`ws-token HTTP ${res.status}`);
      const { token } = await res.json();
      if (closed) return;
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      ws = new WebSocket(
        `${protocol}//${window.location.host}/ws/recording?token=${encodeURIComponent(token)}`,
      );
    } catch {
      reconnectSoon();
      return;
    }
    ws.onmessage = (event) => {
      try {
        receive(JSON.parse(event.data));
      } catch (e) {
        console.error('[recording] Bad status message:', e);
      }
    };
    ws.onclose = () => {
      ws = null;
      // Keep the last known state: the recording itself goes on without us.
      update((s) => ({ ...s, connected: false }));
      reconnectSoon();
    };
  }

  function reconnectSoon() {
    clearTimeout(reconnectTimer);
    if (!closed) reconnectTimer = setTimeout(connect, 2000);
  }

  function disconnect() {
    closed = true;
    clearTimeout(reconnectTimer);
    window.removeEventListener('pagehide', saveBeforeLeaving);
    ws?.close();
  }

  function receive({ recording: rec, pipelines }) {
    const before = get(store);
    update((s) => ({ ...s, connected: true, pipelines: pipelines ?? s.pipelines }));
    // While starting or stopping, the answer to that request decides.
    if (!rec || before.busy) return;

    const meetingId = rec.state === 'recording' ? rec.meeting_id : null;
    if (!before.known || meetingId !== before.meetingId) {
      // Typed for a recording that isn't running any more.
      const owner = loadForm()?.meetingId;
      if (owner && owner !== meetingId) clearForm();
      if (before.meetingId) addToast('The recording has ended.', 'info');
    }
    update((s) => ({
      ...s,
      known: true,
      state: meetingId ? 'recording' : 'idle',
      meetingId,
      elapsedSeconds: rec.elapsed_seconds ?? 0,
      levels: meetingId ? [...s.levels.slice(1), rec.audio_level ?? 0] : initial.levels,
      language: rec.language ?? null,
      stopsIn: rec.stops_in ?? null,
    }));
  }

  function setIdle() {
    draft = null;
    clearTimeout(draftTimer);
    clearForm();
    update((s) => ({
      ...initial, connected: s.connected, known: s.known, pipelines: s.pipelines, busy: s.busy,
    }));
  }

  // -- actions -------------------------------------------------------------

  async function whileBusy(busy, action) {
    if (get(store).busy) return undefined;
    update((s) => ({ ...s, busy }));
    try {
      return await action();
    } finally {
      update((s) => ({ ...s, busy: null }));
    }
  }

  /** Start recording; resolves to the meeting's id. Throws when it fails. */
  function start(options = {}) {
    return whileBusy('starting', async () => {
      const { meeting_id: meetingId } = await api.startRecording(options);
      update((s) => ({
        ...s, known: true, state: 'recording', meetingId, elapsedSeconds: 0,
        levels: initial.levels, language: options.language ?? null, stopsIn: null,
      }));
      return meetingId;
    });
  }

  /** Stop and process, with everything typed so far. */
  function stop() {
    return whileBusy('stopping', async () => {
      clearTimeout(draftTimer);
      const { meetingId } = get(store);
      try {
        await api.stopRecording(draft?.id === meetingId ? draft.body : {});
        setIdle();
        addToast('Recording stopped. Processing in background...', 'info');
      } catch (e) {
        addToast(`Failed to stop recording: ${e.message}`, 'error');
      }
    });
  }

  /** Discard the recording: no audio, no meeting. */
  function cancel() {
    return whileBusy('cancelling', async () => {
      clearTimeout(draftTimer);
      try {
        await api.cancelRecording();
        setIdle();
        addToast('Recording cancelled. Audio discarded.', 'info');
      } catch (e) {
        addToast(`Failed to cancel recording: ${e.message}`, 'error');
      }
    });
  }

  /** Go on after a silence warning. */
  async function keep() {
    try {
      await api.keepRecording();
      update((s) => ({ ...s, stopsIn: null }));
    } catch (e) {
      addToast(`Failed to keep recording: ${e.message}`, 'error');
    }
  }

  /**
   * Save what is typed, a second after the last change. Lives here rather than
   * on the Record page, so leaving that page doesn't lose the last second.
   */
  function saveDraft(id, body) {
    draft = { id, body };
    clearTimeout(draftTimer);
    draftTimer = setTimeout(sendDraft, 1000);
  }

  async function sendDraft(options) {
    const saving = draft;
    if (!saving) return;
    try {
      await api.saveRecordingDraft(saving.id, saving.body, options);
      if (draft === saving) draft = null;
    } catch {
      // kept, and sent along when the recording stops
    }
  }

  // Reloading or closing the tab: don't wait for the second to pass.
  // keepalive lets the request finish after the page is gone.
  function saveBeforeLeaving() {
    sendDraft({ keepalive: true });
  }

  function requestStart(wanted = true) {
    update((s) => ({ ...s, startRequested: wanted }));
  }

  return { subscribe, connect, disconnect, start, stop, cancel, keep, saveDraft, requestStart };
}

export const recording = createRecordingStore();
