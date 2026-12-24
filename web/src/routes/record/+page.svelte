<script>
  import { onMount, untrack } from 'svelte';
  import { browser } from '$app/environment';
  import { marked } from 'marked';
  import DOMPurify from 'dompurify';
  import { api } from '$lib/api.js';
  import { formToBody, loadForm, probablyComplete, splitNames, storeForm } from '$lib/recordForm.js';
  import { notIn, rosterOf, storedFrom } from '$lib/roster.js';
  import { recording } from '$lib/stores/recording.js';
  import { addToast } from '$lib/stores/toasts.js';
  import { MEETING_TYPE_GROUPS } from '$lib/meetingTypes.js';
  import ConfirmModal from '$lib/components/ConfirmModal.svelte';
  import AttachmentsPanel from '$lib/components/AttachmentsPanel.svelte';
  import InviteBox from '$lib/components/InviteBox.svelte';
  import PipelineJobs from '$lib/components/PipelineJobs.svelte';

  // localStorage keys for preferences; what is typed lives in recordForm.js
  const VIEW_KEY = 'record-notes-preview-v2';  // boolean — show rendered preview pane
  const SIZE_KEY = 'record-notes-size-v1';   // { width, height } in px

  let audioDevices = $state([]);
  let languages = $state([]);
  let selectedDevice = $state('');
  let selectedLanguage = $state('auto');
  // True only if the user changes the language while a recording is running.
  // Without this, a page reload mid-recording would reset the dropdown to
  // "auto" and silently override the language picked at start.
  let languageChangedWhileRecording = $state(false);
  let startingRecording = $state(false);
  // Confirm step before discarding the recording — destructive, no undo.
  let cancelConfirmOpen = $state(false);

  // DSK-1 preflight modal state
  let preflightModal = $state(null); // null | { tier, free_bytes, estimated_bytes, message, oldest: [] }
  let preflightCleanupSelection = $state(new Set());
  let preflightConfirmRed = $state(false);
  let preflightPending = $state(false);
  let plannedMinutes = $state(60);

  // Live note-taking during recording
  let meetingTitle = $state('');
  let speakerNames = $state('');
  // Tells diarization whether the names listed above cover *every* speaker
  // in the meeting. When true → pyannote gets num_speakers=len(names) (exact);
  // when false → pyannote gets min_speakers=len(names) (lower bound, infers
  // ceiling). Defaults checked for small meetings, unchecked for ≥6 named
  // speakers (where you usually can't enumerate everyone).
  let speakersComplete = $state(true);
  let meetingNotes = $state('');
  let customInstructions = $state('');
  // User-picked meeting type override. Empty string = auto-classify.
  let selectedMeetingType = $state('');
  let refreshingDevices = $state(false);
  let devicePollTimer = $state(null);

  // The recording that the form below belongs to. Until it matches the running
  // one, nothing is saved: this page may not know yet what was typed for it.
  let formFor = $state(null);
  // The status changes several times a second. These only change when their
  // value does, so the $effects below don't run for every sound level.
  let activeId = $derived($recording.meetingId);
  let statusKnown = $derived($recording.known);
  let startRequested = $derived($recording.startRequested);
  // Invite / participant data pasted before the recording has a meeting ID.
  // Applied as soon as recording starts; kept with the form until then.
  let pendingInvites = $state([]);
  let storedInvite = $state(null);   // { invite, participants } of the running recording
  let roster = $derived(rosterOf(activeId ? storedInvite : storedFrom(pendingInvites)));

  // Buttons to say who is talking: the typed names, then the rest of the invite
  let talkers = $derived.by(() => {
    const typed = [...new Set(splitNames(speakerNames))];
    return [...typed, ...notIn(roster, typed).map((p) => p.name)];
  });
  let speakerTaps = $state([]);      // [{ at, name }] of the running recording
  let lastTalker = $derived(speakerTaps.at(-1)?.name);

  async function changeTaps(call) {
    const id = activeId;
    try {
      const { taps } = await call(id);
      if (activeId === id) speakerTaps = taps;
    } catch (e) {
      addToast(`Couldn't save who is talking: ${e.message}`, 'error');
    }
  }

  // When true, the editor sits side-by-side with a live rendered markdown
  // preview. When false, the textarea takes the full row (raw markdown only).
  let notesPreview = $state(false);

  // Don't write to (session|local)Storage until after onMount has had a chance
  // to restore from it. Without this gate the first $effect run — which
  // happens with empty initial $state values — would overwrite a real
  // saved form with an empty one.
  let hydrated = $state(false);

  // User-resizable textarea: persist the box dimensions across navigation.
  // Only updated on pointerup after a drag changes size — avoids capturing
  // the pre-layout intrinsic width of a `cols=20` textarea on first paint.
  let notesSize = $state({ width: null, height: null });
  let notesEditorEl = $state(null);
  let notesPointerDownSize = null;

  // ───────────────────────── persistence helpers ─────────────────────────
  // The form is kept per browser tab (recordForm.js); notesPreview and
  // notesSize are user preferences, so those go in localStorage.

  function applyForm(data) {
    if (typeof data.meetingTitle === 'string') meetingTitle = data.meetingTitle;
    if (typeof data.speakerNames === 'string') speakerNames = data.speakerNames;
    if (typeof data.speakersComplete === 'boolean') speakersComplete = data.speakersComplete;
    if (typeof data.meetingNotes === 'string') meetingNotes = data.meetingNotes;
    if (typeof data.customInstructions === 'string') customInstructions = data.customInstructions;
    if (typeof data.selectedMeetingType === 'string') selectedMeetingType = data.selectedMeetingType;
    pendingInvites = Array.isArray(data.pendingInvites) ? data.pendingInvites : [];
  }

  function restorePrefs() {
    if (!browser) return;
    try {
      const v = localStorage.getItem(VIEW_KEY);
      // Stored as JSON for forward-compat. Anything that parses cleanly to
      // boolean wins; legacy 'normal'/'markdown' strings still map sensibly.
      if (v != null) {
        if (v === 'true' || v === 'normal') notesPreview = true;
        else if (v === 'false' || v === 'markdown') notesPreview = false;
      }
    } catch {}
    try {
      const s = localStorage.getItem(SIZE_KEY);
      if (s) {
        const obj = JSON.parse(s);
        if (obj && typeof obj === 'object') {
          notesSize = {
            width: typeof obj.width === 'number' ? obj.width : null,
            height: typeof obj.height === 'number' ? obj.height : null,
          };
        }
      }
    } catch {}
  }

  function savePrefs() {
    if (!browser) return;
    try { localStorage.setItem(VIEW_KEY, String(notesPreview)); } catch {}
    try { localStorage.setItem(SIZE_KEY, JSON.stringify(notesSize)); } catch {}
  }

  // Sanitised, rendered HTML for the live preview. Re-derives every time
  // meetingNotes changes — cheap because marked is fast on small inputs.
  let notesRenderedHtml = $derived.by(() => {
    if (!meetingNotes) return '';
    const raw = marked.parse(meetingNotes, { breaks: true, gfm: true });
    return browser ? DOMPurify.sanitize(raw) : raw;
  });

  function currentForm() {
    return {
      meetingTitle, speakerNames, speakersComplete, meetingNotes,
      customInstructions, selectedMeetingType, pendingInvites,
    };
  }

  // Keep the form while visiting other pages. Not before the first status has
  // arrived: until then this page can't tell whose form it is.
  $effect(() => {
    const form = { ...currentForm(), meetingId: formFor };
    if (hydrated && statusKnown && formFor === activeId) storeForm(form);
  });

  $effect(() => {
    void notesPreview; void notesSize;
    if (hydrated) savePrefs();
  });

  // Follow the recording, also when it starts or ends on another page.
  $effect(() => {
    const id = activeId;
    untrack(() => followRecording(id));
  });

  async function followRecording(id) {
    if (id === formFor) return;
    if (!id) {
      resetForm();
      return;
    }
    if (startingRecording) { // started here: what was filled in before counts
      formFor = id;
      return;
    }
    selectedLanguage = $recording.language || 'auto';
    const typed = loadForm();
    if (typed?.meetingId === id) {
      applyForm(typed);
    } else {
      // Typed in another tab, or before this tab was closed and reopened.
      try {
        const saved = await api.getRecordingDraft(id);
        applyForm({
          meetingTitle: saved.title,
          speakerNames: saved.speakers,
          speakersComplete: saved.speakers_complete,
          meetingNotes: saved.notes,
          customInstructions: saved.instructions,
          selectedMeetingType: saved.meeting_type,
        });
      } catch (e) {
        if (activeId !== id) return; // ended meanwhile
        addToast(`Couldn't load your notes. Reload this page before typing. (${e.message})`, 'error', 0);
        return; // and don't save over them
      }
    }
    if (activeId !== id) return;
    savedBody = JSON.stringify(formData()); // nothing new to save yet
    formFor = id;
    // Left the page before these were added
    if (pendingInvites.length) await flushInvites(id);
    else await loadStoredInvite(id);
  }

  function formatBytes(bytes) {
    if (!bytes && bytes !== 0) return '—';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let n = bytes;
    let i = 0;
    while (n >= 1024 && i < units.length - 1) {
      n /= 1024;
      i++;
    }
    return `${n.toFixed(n >= 10 || i === 0 ? 0 : 1)} ${units[i]}`;
  }

  async function runPreflight() {
    try {
      const result = await api.recordingPreflight(plannedMinutes);
      if (result.tier === 'green') {
        return { ok: true };
      }
      // For non-green tiers, load oldest-audio so the modal can offer cleanup.
      let oldest = [];
      try {
        const resp = await api.getOldestAudio(20);
        oldest = resp.files || [];
      } catch {
        oldest = [];
      }
      preflightModal = { ...result, oldest };
      preflightCleanupSelection = new Set();
      preflightConfirmRed = false;
      return { ok: false };
    } catch (e) {
      // Preflight failure shouldn't block the user — record is more important
      // than the warning.
      console.warn('Preflight failed', e);
      return { ok: true };
    }
  }

  function inviteLabel(inv) {
    const n = inv.attendees?.length || 0;
    return inv.kind === 'participants'
      ? `Participant list: ${n} ${n === 1 ? 'person' : 'people'}`
      : `Invite: ${inv.title || 'untitled'} (${n} invited)`;
  }

  async function loadStoredInvite(id) {
    try {
      const stored = await api.getMeetingInvite(id);
      const { taps } = await api.getSpeakerTaps(id);
      if (activeId === id) {
        storedInvite = stored;
        speakerTaps = taps;
      }
    } catch {
      // Only for display; the meeting still has it.
    }
  }

  async function handleInvite(inv) {
    // The invite title pre-fills the Title field (still editable); it is sent
    // with the other fields when recording stops.
    if (inv.kind === 'invite' && inv.title && !meetingTitle.trim()) meetingTitle = inv.title;
    if (activeId) {
      try {
        storedInvite = await api.applyInvite(activeId, inv, { useTitle: false });
        addToast('Added to this meeting', 'success');
      } catch (e) {
        addToast(`Couldn't add it: ${e.message}`, 'error');
      }
    } else {
      pendingInvites = [...pendingInvites, inv];
    }
  }

  async function flushInvites(meetingId) {
    for (const inv of pendingInvites) {
      try {
        await api.applyInvite(meetingId, inv, { useTitle: false });
      } catch (e) {
        addToast(`Couldn't add the invite: ${e.message}`, 'error');
      }
    }
    pendingInvites = [];
    await loadStoredInvite(meetingId);
  }

  async function startRecordingActual() {
    const body = {};
    if (selectedDevice) body.audio_device = selectedDevice;
    if (selectedLanguage && selectedLanguage !== 'auto') body.language = selectedLanguage;
    if (plannedMinutes) body.planned_minutes = plannedMinutes;
    const meetingId = await recording.start(body);
    if (!meetingId) return; // already starting
    formFor = meetingId;
    if (pendingInvites.length) await flushInvites(meetingId);
    addToast('Recording started', 'success');
  }

  async function startRecording() {
    startingRecording = true;
    try {
      const pre = await runPreflight();
      if (!pre.ok) {
        // Modal handles the start confirmation.
        startingRecording = false;
        return;
      }
      await startRecordingActual();
    } catch (e) {
      addToast(`Failed to start recording: ${e.message}`, 'error');
    } finally {
      startingRecording = false;
    }
  }

  async function startAnyway() {
    if (preflightModal?.tier === 'red' && !preflightConfirmRed) return;
    startingRecording = true;
    try {
      await startRecordingActual();
      preflightModal = null;
    } catch (e) {
      addToast(`Failed to start recording: ${e.message}`, 'error');
    } finally {
      startingRecording = false;
    }
  }

  function togglePreflightSelection(mid) {
    const next = new Set(preflightCleanupSelection);
    if (next.has(mid)) next.delete(mid);
    else next.add(mid);
    preflightCleanupSelection = next;
  }

  async function deleteSelected() {
    if (preflightCleanupSelection.size === 0) return;
    preflightPending = true;
    try {
      const ids = Array.from(preflightCleanupSelection);
      const resp = await api.deleteAudioBulk(ids);
      addToast(`Deleted ${resp.deleted.length} audio file(s)`, 'success');
      // Re-run preflight to refresh tier + list.
      const result = await api.recordingPreflight(plannedMinutes);
      let oldest = [];
      try {
        const r = await api.getOldestAudio(20);
        oldest = r.files || [];
      } catch {}
      if (result.tier === 'green') {
        preflightModal = null;
      } else {
        preflightModal = { ...result, oldest };
      }
      preflightCleanupSelection = new Set();
    } catch (e) {
      addToast(`Bulk delete failed: ${e.message}`, 'error');
    } finally {
      preflightPending = false;
    }
  }

  function dismissPreflight() {
    preflightModal = null;
  }

  function formData() {
    const body = formToBody(currentForm());
    if (languageChangedWhileRecording) body.language = selectedLanguage || 'auto';
    return body;
  }

  function resetForm() {
    formFor = null;
    savedBody = null;
    languageChangedWhileRecording = false;
    meetingTitle = '';
    pendingInvites = [];
    storedInvite = null;
    speakerTaps = [];
    meetingNotes = '';
    speakerNames = '';
    speakersComplete = true;
    customInstructions = '';
    selectedMeetingType = '';
  }

  // Save what is typed while recording, so it isn't lost when the recording
  // ends on another page or without the Stop button.
  let savedBody = null;
  $effect(() => {
    const id = formFor;
    const body = formData();
    if (!id || id !== activeId) return;
    const text = JSON.stringify(body);
    if (text === savedBody) return;
    savedBody = text;
    recording.saveDraft(id, body);
  });

  // Asked for with the button in the top bar or the shortcut. Waits for the
  // device to be chosen, then starts exactly like the button on this page.
  let devicesLoaded = $state(false);
  $effect(() => {
    if (!startRequested || !devicesLoaded) return;
    untrack(() => {
      recording.requestStart(false);
      if (!activeId) startRecording();
    });
  });
  let starting = $derived(startingRecording || startRequested);

  let inputDevices = $derived(audioDevices.filter(d => d.max_input_channels > 0));
  let outputDevices = $derived(audioDevices.filter(d => d.max_output_channels > 0));

  // Where the preselected device came from: 'settings' | 'auto'
  let deviceSource = $state(null);
  let preselectedDevice = $state(null);
  // One input channel means a plain microphone, not a device that also carries
  // the computer's sound.
  let onlyMicrophone = $derived(
    inputDevices.find(d => d.name === selectedDevice)?.max_input_channels === 1
  );

  async function preselectDevice(devices) {
    const inputs = devices.filter(d => d.max_input_channels > 0);
    try {
      const { config } = await api.getConfig();
      const configured = config?.recording?.audio_device;
      if (configured && configured !== 'auto' && inputs.some(d => d.name === configured)) {
        return [configured, 'settings'];
      }
    } catch {
      // fall through to auto-detect
    }
    try {
      const { device } = await api.autoDetectDevice();
      if (device) return [device, 'auto'];
    } catch {
      // fall through to the first input
    }
    return [inputs[0]?.name || '', null];
  }

  // Default (no arg / refresh=false): a cheap enumeration — safe to call on a
  // 3-second interval during an active recording. The Refresh button passes
  // { refresh: true } to force PortAudio to re-scan for newly-plugged devices.
  async function loadDevices({ refresh = false } = {}) {
    try {
      const data = await api.getAudioDevices({ refresh });
      const newDevices = data.devices || data || [];

      // Check if device list actually changed
      const oldNames = audioDevices.map(d => d.name).sort().join(',');
      const newNames = newDevices.map(d => d.name).sort().join(',');
      if (oldNames !== newNames) {
        audioDevices = newDevices;
      }

      // First load: the device from Settings, else the best one we can detect
      if (!selectedDevice) {
        const [device, source] = await preselectDevice(newDevices);
        if (!selectedDevice) {
          selectedDevice = preselectedDevice = device;
          deviceSource = source;
        }
      }
    } catch (e) {
      // Devices might not be available
    }
    devicesLoaded = true;
  }

  async function refreshDevices() {
    refreshingDevices = true;
    await loadDevices({ refresh: true });
    refreshingDevices = false;
  }

  async function loadLanguages() {
    try {
      languages = await api.getLanguages();
    } catch (e) {
      languages = [{ code: 'auto', name: 'Auto-detect' }, { code: 'en', name: 'English' }];
    }
  }

  onMount(() => {
    // Filled in before a recording was started. What was typed for a running
    // one is restored in followRecording, once we know which one is running.
    const typed = loadForm();
    if (typed && !typed.meetingId) applyForm(typed);
    restorePrefs();
    // Last, so the $effects that save only run for real changes.
    hydrated = true;

    loadDevices();
    loadLanguages();

    // Poll for new devices every 3 seconds only when idle
    devicePollTimer = setInterval(() => {
      if (!activeId) loadDevices();
    }, 3000);

    return () => {
      if (devicePollTimer) clearInterval(devicePollTimer);
      recording.requestStart(false); // don't start on a later visit
    };
  });

  // Capture the textarea's box on pointerdown; persist on pointerup only if
  // the box actually changed (i.e. the user dragged the resize corner). A
  // plain click for typing leaves dimensions unchanged → nothing saved.
  function notesEditorPointerDown(e) {
    if (!e.currentTarget) return;
    const r = e.currentTarget.getBoundingClientRect();
    notesPointerDownSize = { width: Math.round(r.width), height: Math.round(r.height) };
  }
  function notesEditorPointerUp(e) {
    if (!notesPointerDownSize || !e.currentTarget) return;
    const r = e.currentTarget.getBoundingClientRect();
    const w = Math.round(r.width);
    const h = Math.round(r.height);
    if (w !== notesPointerDownSize.width || h !== notesPointerDownSize.height) {
      notesSize = { width: w, height: h };
    }
    notesPointerDownSize = null;
  }
</script>

{#snippet rosterNames()}
  <ul class="flex flex-wrap gap-1.5">
    {#each roster as person (person.name)}
      <li class="px-2 py-0.5 rounded-full text-xs border border-[var(--border-subtle)] text-[var(--text-primary)]">
        {person.name} <span class="text-[var(--text-muted)]">· {person.joined ? 'joined' : 'invited'}</span>
      </li>
    {/each}
  </ul>
{/snippet}

{#snippet addedInvites()}
  {#if activeId}
    {#if storedInvite?.invite}
      <p class="text-xs text-[var(--success-text)] mt-2">✓ {inviteLabel({ ...storedInvite.invite, kind: 'invite' })}</p>
    {/if}
    {#if storedInvite?.participants?.length}
      <p class="text-xs text-[var(--success-text)] mt-2">✓ {inviteLabel({ kind: 'participants', attendees: storedInvite.participants })}</p>
    {/if}
  {:else}
    {#each pendingInvites as inv, i}
      <p class="text-xs text-[var(--success-text)] mt-2">
        ✓ {inviteLabel(inv)} — added when recording starts
        <button type="button" onclick={() => (pendingInvites = pendingInvites.filter((_, j) => j !== i))}
                class="ml-1 text-[var(--text-muted)] hover:text-[var(--danger-text)] hover:underline">Remove</button>
      </p>
    {/each}
    {#if roster.length}<div class="mt-2">{@render rosterNames()}</div>{/if}
  {/if}
{/snippet}


<!--
  Idle view stays narrow (the record button + device picker look silly stretched);
  recording view drops the max-width so the notes area expands with the browser
  window. Parent <main> already supplies 24px of breathing room on each side.
-->
<div class="{activeId ? 'w-full' : 'max-w-xl mx-auto'}">
  {#if !activeId}
    <h1 class="text-title text-[var(--text-primary)] mb-8 text-center">Record</h1>
  {/if}

  {#if preflightModal}
    {@const tier = preflightModal.tier}
    {@const tierStyle = {
      red: { text: 'text-[var(--danger-text)]', button: 'bg-red-600 hover:bg-red-700' },
      orange: { text: 'text-orange-700 dark:text-orange-500', button: 'bg-orange-700 hover:bg-orange-800' },
    }[tier] ?? { text: 'text-[var(--warning-text)]', button: 'bg-yellow-700 hover:bg-yellow-800' }}
    <div class="fixed inset-0 bg-black/50 z-50 flex items-center justify-center p-4">
      <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-xl shadow-xl max-w-2xl w-full max-h-[90vh] overflow-y-auto">
        <div class="p-5 border-b border-[var(--border-subtle)]">
          <h2 class="text-lg font-semibold {tierStyle.text}">Disk space warning — {tier.toUpperCase()}</h2>
          <p class="mt-1 text-sm text-[var(--text-secondary)]">{preflightModal.message}</p>
          <p class="mt-2 text-xs text-[var(--text-muted)]">
            Free: <span class="font-mono">{formatBytes(preflightModal.free_bytes)}</span>
            · Estimated need: <span class="font-mono">{formatBytes(preflightModal.estimated_bytes)}</span>
            · Planned: {preflightModal.planned_minutes} min
          </p>
        </div>

        <div class="p-5">
          <h3 class="text-sm font-medium text-[var(--text-secondary)] mb-2">
            Oldest audio files you can safely delete
          </h3>
          {#if preflightModal.oldest.length === 0}
            <p class="text-xs text-[var(--text-muted)]">No eligible files found (a meeting is only eligible when its pipeline has finished).</p>
          {:else}
            <div class="max-h-64 overflow-y-auto border border-[var(--border-subtle)] rounded-lg">
              <table class="w-full text-xs">
                <thead class="bg-[var(--bg-primary)] sticky top-0">
                  <tr>
                    <th class="px-3 py-2 text-left w-8"></th>
                    <th class="px-3 py-2 text-left">Meeting</th>
                    <th class="px-3 py-2 text-right">Size</th>
                  </tr>
                </thead>
                <tbody>
                  {#each preflightModal.oldest as file}
                    <tr class="border-t border-[var(--border-subtle)]">
                      <td class="px-3 py-2">
                        <input
                          type="checkbox"
                          checked={preflightCleanupSelection.has(file.meeting_id)}
                          onchange={() => togglePreflightSelection(file.meeting_id)}
                        />
                      </td>
                      <td class="px-3 py-2 font-mono truncate max-w-xs">{file.meeting_id.slice(0, 12)}…</td>
                      <td class="px-3 py-2 text-right font-mono">{formatBytes(file.size_bytes)}</td>
                    </tr>
                  {/each}
                </tbody>
              </table>
            </div>
            <button
              onclick={deleteSelected}
              disabled={preflightPending || preflightCleanupSelection.size === 0}
              class="mt-3 px-4 py-2 text-xs bg-red-600 hover:bg-red-700 text-white rounded-lg disabled:opacity-50"
            >
              {preflightPending ? 'Deleting…' : `Delete selected (${preflightCleanupSelection.size})`}
            </button>
          {/if}
        </div>

        <div class="p-5 border-t border-[var(--border-subtle)] flex items-center justify-between gap-3">
          <button
            onclick={dismissPreflight}
            class="px-4 py-2 text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
          >
            Cancel
          </button>

          <div class="flex items-center gap-3">
            {#if tier === 'red'}
              <label class="text-xs text-[var(--text-secondary)] flex items-center gap-2">
                <input type="checkbox" bind:checked={preflightConfirmRed} />
                Yes, I understand the recording may fail
              </label>
            {/if}
            <button
              onclick={startAnyway}
              disabled={startingRecording || (tier === 'red' && !preflightConfirmRed)}
              class="px-4 py-2 text-sm text-white rounded-lg disabled:opacity-50 {tierStyle.button}"
            >
              {startingRecording ? 'Starting…' : 'Start anyway'}
            </button>
          </div>
        </div>
      </div>
    </div>
  {/if}

  <!-- Idle state — always show record button when not recording -->
  {#if !activeId}
    <div class="flex flex-col items-center">
      <!-- Big record button -->
      <button
        onclick={startRecording}
        disabled={starting}
        class="w-32 h-32 rounded-full bg-red-500 hover:bg-red-600 text-white
               flex items-center justify-center shadow-lg hover:shadow-xl
               transition-all duration-200 active:scale-95 disabled:opacity-50 mb-8"
        aria-label="Start recording"
      >
        {#if starting}
          <svg class="w-10 h-10 animate-spin" fill="none" viewBox="0 0 24 24">
            <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
            <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"></path>
          </svg>
        {:else}
          <svg class="w-12 h-12" fill="currentColor" viewBox="0 0 24 24">
            <circle cx="12" cy="12" r="8"/>
          </svg>
        {/if}
      </button>

      <p class="text-sm text-[var(--text-secondary)] mb-8">Click to start recording</p>

      <!-- Device and language selection -->
      <div class="w-full bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-xl p-5 space-y-5">
        <!-- Audio input device -->
        <div>
          <div class="flex items-center justify-between mb-2">
            <label for="audio-device" class="text-sm font-medium text-[var(--text-secondary)]">
              Audio Input Device
            </label>
            <button
              onclick={refreshDevices}
              disabled={refreshingDevices}
              class="text-xs text-[var(--accent)] hover:text-[var(--accent-hover)] transition-colors flex items-center gap-1 disabled:opacity-50"
              title="Refresh device list"
            >
              <svg class="w-3.5 h-3.5 {refreshingDevices ? 'animate-spin' : ''}" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"/>
              </svg>
              Refresh
            </button>
          </div>
          <select
            id="audio-device"
            bind:value={selectedDevice}
            class="w-full px-3 py-2.5 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg
                   text-[var(--text-primary)] text-sm focus:outline-none focus:ring-2 focus:ring-[var(--ring)]
                   focus:border-transparent transition-shadow"
          >
            {#each inputDevices as device}
              <option value={device.name}>
                {device.name} ({device.max_input_channels}ch input{device.max_output_channels > 0 ? ` + ${device.max_output_channels}ch output` : ''})
              </option>
            {/each}
            {#if inputDevices.length === 0}
              <option value="">No input devices detected</option>
            {/if}
          </select>
          <p class="mt-1.5 text-xs text-[var(--text-muted)]">
            {audioDevices.length} device{audioDevices.length !== 1 ? 's' : ''} detected ({inputDevices.length} with input)
            {#if deviceSource && selectedDevice === preselectedDevice}
              <span class="text-[var(--success-text)]"> — {deviceSource === 'settings' ? 'from Settings' : 'auto-detected'}</span>
            {/if}
          </p>
          {#if onlyMicrophone}
            <p class="mt-1 text-xs text-[var(--text-secondary)]">
              This is a microphone only. In an online meeting with headphones it records just your side.
            </p>
          {/if}
        </div>

        <!-- Language -->
        <div>
          <label for="language" class="block text-sm font-medium text-[var(--text-secondary)] mb-2">
            Transcription Language
          </label>
          <select
            id="language"
            bind:value={selectedLanguage}
            class="w-full px-3 py-2.5 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg
                   text-[var(--text-primary)] text-sm focus:outline-none focus:ring-2 focus:ring-[var(--ring)]
                   focus:border-transparent transition-shadow"
          >
            {#each languages as lang}
              <option value={lang.code}>{lang.name}</option>
            {/each}
          </select>
          <p class="mt-1.5 text-xs text-[var(--text-muted)]">
            Pick the language people speak for the best accuracy. Auto-detect can guess wrong, especially when a meeting opens with a few words of English.
          </p>
        </div>
      </div>
    </div>

      <!-- Meeting invite / participants, pasted (the app can't read Outlook) -->
      <details class="w-full bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-xl mt-6" open>
        <summary class="cursor-pointer px-4 py-3 text-sm font-medium text-[var(--text-primary)]">
          Meeting invite &amp; participants
          <span class="text-xs text-[var(--text-muted)] font-normal ml-2">
            — paste a screenshot or text; helps with names, title and meeting type
          </span>
        </summary>
        <div class="px-4 pb-4">
          <InviteBox applyLabel="Use for this meeting" onapply={handleInvite} />
          {@render addedInvites()}
        </div>
      </details>

  <!-- Recording state -->
  <!-- Timer, sound level and Stop are in the bar at the top (RecordingBar) -->
  {:else}
    <div class="flex flex-col items-center">
      {#if talkers.length}
        <section aria-labelledby="talking-now" class="w-full mb-6 p-4 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-xl">
          <div class="flex items-baseline justify-between gap-3 mb-2">
            <h2 id="talking-now" class="text-xs font-medium text-[var(--text-secondary)]">
              Who's talking now?
              <span class="ml-1 font-normal text-[var(--text-muted)]">Tap a name while they speak. Once or twice per person is enough.</span>
            </h2>
            {#if speakerTaps.length}
              <button type="button" onclick={() => changeTaps(api.undoSpeakerTap)}
                      class="shrink-0 text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:underline">Undo {lastTalker}</button>
            {/if}
          </div>
          <div class="flex flex-wrap gap-2">
            {#each talkers as name (name)}
              {@const count = speakerTaps.filter((t) => t.name === name).length}
              <button
                type="button"
                onclick={() => changeTaps((id) => api.tapSpeaker(id, name))}
                class="px-3 py-1.5 rounded-lg border text-sm font-medium text-[var(--text-primary)] hover:bg-[var(--bg-surface-hover)]
                       {name === lastTalker ? 'border-[var(--accent)]' : 'border-[var(--border-subtle)]'}"
              >{name}{#if count}<span class="ml-1.5 text-xs font-normal text-[var(--success-text)]" aria-label="tapped {count} times">✓ {count}</span>{/if}</button>
            {/each}
          </div>
        </section>
      {/if}

      <!-- Notes first and large; what the minutes need to know is beside them -->
      <div class="w-full flex flex-col lg:flex-row items-start gap-6 mb-6">
        <div class="w-full flex-1 min-w-0 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-xl p-4">
          <!-- Meeting notes -->
          <div>
            <div class="flex items-center justify-between mb-1 gap-3">
              <label for="meeting-notes" class="text-xs font-medium text-[var(--text-secondary)]">
                Your notes
              </label>
              <!--
                Single PREVIEW toggle. On → side-by-side editor + live rendered
                markdown preview. Off → textarea takes the full row.
              -->
              <button
                type="button"
                role="switch"
                aria-checked={notesPreview}
                onclick={() => notesPreview = !notesPreview}
                title={notesPreview ? 'Hide rendered preview' : 'Show rendered preview'}
                class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border text-xs font-medium transition-colors
                       {notesPreview
                         ? 'bg-[var(--accent)] border-[var(--accent)] text-on-accent'
                         : 'bg-[var(--bg-primary)] border-[var(--border-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}"
              >
                <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z"/>
                  <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z"/>
                </svg>
                Preview
              </button>
            </div>

            <div class="grid {notesPreview ? 'grid-cols-1 md:grid-cols-2' : 'grid-cols-1'} gap-3">
              <!--
                Editor textarea. resize: both lets the user drag the corner to
                change both width and height; the ResizeObserver writes the
                new size to localStorage so it sticks.
              -->
              <textarea
                id="meeting-notes"
                bind:value={meetingNotes}
                bind:this={notesEditorEl}
                onpointerdown={notesEditorPointerDown}
                onpointerup={notesEditorPointerUp}
                placeholder={"Jot things down as the meeting happens...\n\n# Heading\n- Key point discussed\n- Action for **Bob**\n- Decision: go with option A"}
                cols="40"
                style:width={notesSize.width ? `${notesSize.width}px` : null}
                style:height={notesSize.height ? `${notesSize.height}px` : '58vh'}
                style:max-width="100%"
                style:resize="both"
                class="w-full min-h-[16rem] px-3 py-2 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg
                       text-[var(--text-primary)] text-sm font-mono leading-relaxed
                       focus:outline-none focus:ring-2 focus:ring-[var(--ring)]
                       focus:border-transparent placeholder-[var(--text-muted)]"
              ></textarea>

              {#if notesPreview}
                <!--
                  Live rendered preview. Mirrors the editor height (min-h matches)
                  so the two panes feel paired. We render via marked + DOMPurify
                  inline rather than reaching for MarkdownRenderer because we
                  need this derived value to stay reactive to meetingNotes.
                -->
                <div
                  aria-label="Rendered preview"
                  class="notes-preview w-full min-h-[16rem] px-4 py-3 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg
                         text-[var(--text-primary)] text-sm leading-relaxed overflow-auto
                         prose prose-sm max-w-none
                         prose-headings:text-[var(--text-primary)] prose-headings:font-semibold
                         prose-p:text-[var(--text-primary)]
                         prose-strong:text-[var(--text-primary)]
                         prose-a:text-[var(--accent)]
                         prose-code:text-[var(--accent)] prose-code:bg-[var(--bg-surface-hover)] prose-code:px-1 prose-code:py-0.5 prose-code:rounded prose-code:text-xs
                         prose-li:text-[var(--text-primary)]
                         prose-ul:text-[var(--text-primary)]
                         prose-ol:text-[var(--text-primary)]
                         prose-blockquote:border-[var(--accent)] prose-blockquote:text-[var(--text-secondary)]"
                >
                  {#if meetingNotes.trim()}
                    {@html notesRenderedHtml}
                  {:else}
                    <p class="text-[var(--text-muted)] italic">Rendered preview appears here as you type…</p>
                  {/if}
                </div>
              {/if}
            </div>

            <p class="text-xs text-[var(--text-muted)] mt-1">
              We'll blend your notes into the final minutes. Markdown supported — drag the textarea corner to resize.
            </p>
          </div>

          <!-- Custom LLM instructions -->
          <div class="mt-3 pt-3 border-t border-[var(--border-subtle)]">
            <label for="custom-instructions" class="block text-xs font-medium text-[var(--text-secondary)] mb-1">
              Anything specific to focus on? <span class="text-[var(--text-muted)] font-normal">(optional)</span>
            </label>
            <textarea
              id="custom-instructions"
              bind:value={customInstructions}
              placeholder={"e.g. Focus on action items for the Q2 migration\nThis is a training session — capture key concepts taught"}
              rows="3"
              class="w-full px-3 py-2 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg
                     text-[var(--text-primary)] text-sm font-mono leading-relaxed
                     focus:outline-none focus:ring-2 focus:ring-[var(--ring)]
                     focus:border-transparent placeholder-[var(--text-muted)] resize-y"
            ></textarea>
            <p class="text-xs text-[var(--text-muted)] mt-1">
              Tell us what matters most — we'll lean the minutes that way.
            </p>
          </div>
        </div>

        <div class="w-full lg:w-72 xl:w-80 shrink-0 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-xl p-4">
          <!-- Meeting title -->
          <div class="mb-3">
            <label for="meeting-title" class="block text-xs font-medium text-[var(--text-secondary)] mb-1">
              Title
            </label>
            <input
              id="meeting-title"
              bind:value={meetingTitle}
              placeholder="Leave empty to have one made"
              class="w-full px-3 py-2 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg
                     text-[var(--text-primary)] text-sm focus:outline-none focus:ring-2 focus:ring-[var(--ring)]
                     focus:border-transparent placeholder-[var(--text-muted)]"
            />
          </div>

          <!-- Speaker names -->
          <div class="mb-3">
            <label for="speaker-names" class="block text-xs font-medium text-[var(--text-secondary)] mb-1">
              Who's in the meeting?
            </label>
            <input
              id="speaker-names"
              bind:value={speakerNames}
              oninput={() => {
                // Default-uncheck for large meetings: when you've typed 6+
                // names you usually can't be sure you've got everyone (someone
                // joins late, an exec hops in for 5 minutes, etc.). Toggle
                // back on if the user explicitly re-checks.
                speakersComplete = probablyComplete(splitNames(speakerNames));
              }}
              placeholder="Alice, Bob, Carol"
              class="w-full px-3 py-2 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg
                     text-[var(--text-primary)] text-sm focus:outline-none focus:ring-2 focus:ring-[var(--ring)]
                     focus:border-transparent placeholder-[var(--text-muted)]"
            />
            <p class="text-xs text-[var(--text-muted)] mt-1">
              Names separated by commas, in the order they first speak, to label who said what.
            </p>
            {#if roster.length}
              <p class="mt-1 text-xs text-[var(--text-muted)]">
                The {roster.length === 1 ? 'person' : `${roster.length} people`} from the invite {roster.length === 1 ? 'is' : 'are'} already saved, no need to type them.
              </p>
            {/if}
            <!--
              Speaker-count hint for diarization. When checked: pass
              num_speakers=N to pyannote (exact match). Unchecked: pass
              min_speakers=N (lower bound; pyannote infers the ceiling).
              Disabled when no names are typed — there's nothing to anchor.
            -->
            {#if speakerNames.trim()}
              <label class="flex items-start gap-2 mt-2 cursor-pointer">
                <input
                  type="checkbox"
                  bind:checked={speakersComplete}
                  class="mt-0.5 accent-[var(--accent)]"
                />
                <span class="text-xs text-[var(--text-secondary)]">
                  I've named everyone who'll speak
                  <span class="block text-[var(--text-muted)] mt-0.5">
                    {#if speakersComplete}
                      Diarization will look for exactly {speakerNames.split(',').filter(s => s.trim()).length} speaker(s).
                    {:else}
                      Diarization will look for at least {speakerNames.split(',').filter(s => s.trim()).length} and detect more if needed — pick this when extra people might join unannounced.
                    {/if}
                  </span>
                </span>
              </label>
            {/if}
          </div>

          <!-- Meeting type picker -->
          <div class="mb-3">
            <label for="meeting-type" class="block text-xs font-medium text-[var(--text-secondary)] mb-1">
              What kind of meeting is this?
            </label>
            <select
              id="meeting-type"
              bind:value={selectedMeetingType}
              class="w-full px-3 py-2 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg
                     text-[var(--text-primary)] text-sm focus:outline-none focus:ring-2 focus:ring-[var(--ring)]
                     focus:border-transparent"
            >
              <option value="">Figure it out for me</option>
              {#each MEETING_TYPE_GROUPS as group}
                <optgroup label={group.group}>
                  {#each group.items as t}
                    <option value={t.value}>{t.label}</option>
                  {/each}
                </optgroup>
              {/each}
            </select>
          </div>

          <!-- Spoken language: can be corrected until the recording is stopped -->
          <div>
            <label for="rec-language" class="block text-xs font-medium text-[var(--text-secondary)] mb-1">
              Spoken language
            </label>
            <select
              id="rec-language"
              bind:value={selectedLanguage}
              onchange={() => (languageChangedWhileRecording = true)}
              class="w-full px-3 py-2 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg
                     text-[var(--text-primary)] text-sm focus:outline-none focus:ring-2 focus:ring-[var(--ring)]
                     focus:border-transparent"
            >
              {#each languages as lang}
                <option value={lang.code}>{lang.name}</option>
              {/each}
            </select>
            <p class="text-xs text-[var(--text-muted)] mt-1">
              You can change this until you stop.
            </p>
          </div>
        </div>
      </div>

      <!-- Meeting invite / participants, pasted (the app can't read Outlook) -->
      <details class="w-full bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-xl mb-6" open>
        <summary class="cursor-pointer px-4 py-3 text-sm font-medium text-[var(--text-primary)]">
          Meeting invite &amp; participants
          <span class="text-xs text-[var(--text-muted)] font-normal ml-2">
            — paste a screenshot or text; helps with names, title and meeting type
          </span>
        </summary>
        <div class="px-4 pb-4">
          <InviteBox applyLabel="Use for this meeting" onapply={handleInvite} />
          {@render addedInvites()}
        </div>
      </details>

      <!--
        Attachments panel (spec/09). Visible only once the recording
        has actually started — pre-recording reservation of a meeting
        ID isn't supported yet. The panel kicks off async extraction
        and LLM summarization for each attachment; by the time
        recording stops and minutes generation runs, the summaries
        are typically ready and get injected into the prompt.
      -->
      {#if activeId}
        <details class="w-full bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-xl mb-6" open>
          <summary class="cursor-pointer px-4 py-3 text-sm font-medium text-[var(--text-primary)]">
            Attach files / links / screenshots
            <span class="text-xs text-[var(--text-muted)] font-normal ml-2">
              — summarized in the background, fed into your minutes
            </span>
          </summary>
          <div class="px-4 pb-4">
            <AttachmentsPanel meetingId={activeId} />
          </div>
        </details>
      {/if}

      <button
        onclick={() => (cancelConfirmOpen = true)}
        disabled={$recording.busy}
        class="px-5 py-3 bg-transparent text-[var(--text-secondary)] hover:text-[var(--text-primary)]
               border border-[var(--border-subtle)] hover:border-[var(--text-secondary)] rounded-full
               text-sm font-medium transition-colors duration-150 disabled:opacity-50
               flex items-center gap-2"
        title="Discard the recording without processing"
      >
        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"/>
        </svg>
        {$recording.busy === 'cancelling' ? 'Cancelling…' : 'Cancel Recording'}
      </button>
    </div>
  {/if}

  <ConfirmModal
    bind:open={cancelConfirmOpen}
    title="Discard this recording?"
    message="The audio captured so far will be deleted and no minutes will be generated. This can't be undone."
    confirmLabel="Yes, discard"
    cancelLabel="Keep recording"
    danger={true}
    onConfirm={() => recording.cancel()}
  />

  <!-- Always shown below recording controls -->
  <PipelineJobs jobs={$recording.pipelines} />
</div>

<style>
  /*
   * Scoped markdown styles for the live notes preview. Tailwind Preflight
   * resets headings/lists; the project doesn't ship @tailwindcss/typography,
   * so the `prose` classes attached to the preview pane are no-ops. We
   * restore just enough to make headings, bullets, code, and emphasis
   * visible — nothing fancy.
   */
  .notes-preview :global(h1),
  .notes-preview :global(h2),
  .notes-preview :global(h3),
  .notes-preview :global(h4) {
    font-weight: 600;
    color: var(--text-primary);
    line-height: 1.25;
    margin: 0.6em 0 0.3em;
  }
  .notes-preview :global(h1) { font-size: 1.4rem; }
  .notes-preview :global(h2) { font-size: 1.2rem; }
  .notes-preview :global(h3) { font-size: 1.05rem; }
  .notes-preview :global(h4) { font-size: 0.95rem; }
  .notes-preview :global(p) { margin: 0.4em 0; }
  .notes-preview :global(ul) {
    list-style: disc outside;
    padding-left: 1.4em;
    margin: 0.4em 0;
  }
  .notes-preview :global(ol) {
    list-style: decimal outside;
    padding-left: 1.4em;
    margin: 0.4em 0;
  }
  .notes-preview :global(li) { margin: 0.15em 0; }
  .notes-preview :global(li > ul),
  .notes-preview :global(li > ol) { margin: 0.15em 0; }
  .notes-preview :global(strong) { font-weight: 700; color: var(--text-primary); }
  .notes-preview :global(em) { font-style: italic; }
  .notes-preview :global(a) { color: var(--accent); text-decoration: underline; }
  .notes-preview :global(code) {
    background: var(--bg-surface-hover);
    color: var(--accent);
    padding: 0.1em 0.35em;
    border-radius: 0.25rem;
    font-size: 0.85em;
  }
  .notes-preview :global(pre) {
    background: var(--bg-surface-hover);
    border: 1px solid var(--border-subtle);
    border-radius: 0.5rem;
    padding: 0.6em 0.8em;
    margin: 0.5em 0;
    overflow-x: auto;
  }
  .notes-preview :global(pre code) {
    background: transparent;
    color: inherit;
    padding: 0;
    border-radius: 0;
    font-size: 0.85em;
  }
  .notes-preview :global(blockquote) {
    border-left: 3px solid var(--accent);
    color: var(--text-secondary);
    padding-left: 0.8em;
    margin: 0.5em 0;
  }
  .notes-preview :global(hr) {
    border: 0;
    border-top: 1px solid var(--border-subtle);
    margin: 0.8em 0;
  }
  .notes-preview :global(table) {
    border-collapse: collapse;
    margin: 0.5em 0;
  }
  .notes-preview :global(th),
  .notes-preview :global(td) {
    border: 1px solid var(--border-subtle);
    padding: 0.3em 0.6em;
  }
  .notes-preview :global(input[type="checkbox"]) {
    margin-right: 0.4em;
  }
</style>
