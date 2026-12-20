<script>
  import { tick, untrack } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/stores';
  import { api } from '$lib/api.js';
  import MeetingTypeBadge from './MeetingTypeBadge.svelte';
  import { MEETING_TYPE_GROUPS, MEETING_TYPE_MAP } from '../meetingTypes.js';
  import MarkdownRenderer from './MarkdownRenderer.svelte';
  import AudioPlayer from './AudioPlayer.svelte';
  import ActionItemRow from './ActionItemRow.svelte';
  import DecisionCard from './DecisionCard.svelte';
  import TagEditor from './TagEditor.svelte';
  import PersonAvatar from './PersonAvatar.svelte';
  import Skeleton from './Skeleton.svelte';
  import ConfirmModal from './ConfirmModal.svelte';
  import ExportMenu from './ExportMenu.svelte';
  import AssistantNotes from './AssistantNotes.svelte';
  import AttachmentsPanel from './AttachmentsPanel.svelte';
  import InviteBox from './InviteBox.svelte';
  import { pageTitle } from '$lib/stores/title.js';
  import { addToast } from '$lib/stores/toasts.js';
  import { formatDuration } from '$lib/format.js';
  import { hasMatch, matchParts } from '$lib/textSearch.js';

  /** @type {{
   *   meetingId: string,
   *   onDelete?: (id: string) => void,
   *   onChange?: (change: object) => void  // what a list beside this shows
   * }} */
  let { meetingId, onDelete = null, onChange = null } = $props();

  let meeting = $state(null);
  let transcript = $state(null);
  let analytics = $state(null);
  let loading = $state(true);
  // The open tab is in the address (?tab=), so refresh and links keep it.
  const TABS = ['minutes', 'transcript', 'actions', 'decisions', 'analytics', 'context'];
  const activeTab = $derived.by(() => {
    const asked = $page.url.searchParams.get('tab');
    return TABS.includes(asked) ? asked : 'minutes';
  });
  let showDeleteModal = $state(false);
  let regenerating = $state(false);
  let showAllAttendees = $state(false);
  let currentAudioTime = $state(0);
  let audioPlayerRef = $state(null);
  let expandedTopics = $state(new Set());
  let showRawMarkdown = $state(false);
  let showSpeakerEditor = $state(false);
  let speakerEdits = $state({});          // { "SPEAKER_00": "Tom", ... }
  let speakerPersonIds = $state({});      // { "SPEAKER_00": "p-jon", ... }
  let savingSpeakers = $state(false);
  // SPK-1: per-cluster suggestion metadata loaded from the server.
  let speakerSuggestions = $state({});    // { "SPEAKER_00": {suggested_name, suggestion_tier, score, speech_seconds, suggested_person_id} }
  // Inline "create new person" form state, keyed by cluster id.
  let newPersonForms = $state({});        // { "SPEAKER_00": { open, name, email, saving } }
  // All known people, fetched once when the speaker editor opens. Used as
  // the autocomplete source for the rename inputs (<datalist>) and for the
  // case-insensitive name → person_id resolve so we can show "Will link to
  // <name>" feedback before the user even submits.
  let knownPeople = $state([]);           // [{ person_id, name, email }, ...]
  // REC-1: series this meeting belongs to, if any.
  let meetingSeries = $state(null);

  // External-notes tab state. The textarea is seeded from the server (so
  // the user sees their prior paste on reload) and we poll `/meetings/{id}`
  // while the background job is running so the status can flip to "ready"
  // or "error" without a manual refresh.
  let externalNotesDraft = $state('');
  let submittingExternalNotes = $state(false);
  let externalNotesPoller = null;

  // The edit panel: title, type and language in one place. Changing the type
  // or transcribing again starts a job on the server (202); we then poll
  // /meetings/{id} until regen_status flips from "processing" to "ready".
  let editing = $state(false);
  let pendingTitle = $state('');
  let savingTitle = $state(false);
  let pendingType = $state(null);            // value selected in the dropdown
  let submittingTypeChange = $state(false);
  let showTypeChangeModal = $state(false);
  let retranscribeLang = $state('fr');
  let languageOptions = $state([]);
  let submittingRetranscribe = $state(false);
  let showRetranscribeModal = $state(false);

  const editorField = `px-3 py-1.5 text-sm text-[var(--text-primary)] bg-[var(--bg-primary)] border border-[var(--border-subtle)]
    rounded-lg focus:outline-none focus:ring-2 focus:ring-[var(--accent)]`;
  const editorButton = `shrink-0 px-3 py-1.5 text-sm font-medium bg-[var(--accent)] text-on-accent rounded-lg
    hover:opacity-90 disabled:opacity-40 disabled:cursor-not-allowed`;

  const editorJobButton = `shrink-0 px-3 py-1.5 text-sm font-medium text-[var(--text-primary)] border border-[var(--border-subtle)]
    rounded-lg hover:bg-[var(--bg-surface-hover)] disabled:opacity-40 disabled:cursor-not-allowed`;

  // "Add context" tab: external notes, invite / participants, attachments.
  let storedInvite = $state(null);        // { invite, participants }
  let inviteUseTitle = $state(true);
  let applyingInvite = $state(false);
  let attachmentCount = $state(0);
  let openContext = $state({ notes: false, invite: false, files: false });
  let inviteBox = $state(null);           // InviteBox, for edit()

  async function loadInvite(id) {
    try {
      const loaded = await api.getMeetingInvite(id);
      if (id === meetingId) storedInvite = loaded;
    } catch {
      if (id === meetingId) storedInvite = null;
    }
  }

  async function loadAttachmentCount(id) {
    try {
      const list = await api.listAttachments(id);
      if (id === meetingId) attachmentCount = list.length;
    } catch {
      if (id === meetingId) attachmentCount = 0;
    }
  }

  const hasNotes = $derived(!!meeting?.external_notes);
  const hasInvite = $derived(!!(storedInvite?.invite || storedInvite?.participants?.length));
  const notesBusy = $derived(meeting?.external_notes_status === 'processing');
  const notesFailed = $derived(meeting?.external_notes_status === 'error');

  function openTab(key) {
    // Show what was added before; the rest opens with a click.
    if (key === 'context' && activeTab !== key) {
      openContext = {
        notes: hasNotes || notesBusy || notesFailed,
        invite: hasInvite,
        files: attachmentCount > 0,
      };
    }
    const url = new URL($page.url);
    if (key === 'minutes') url.searchParams.delete('tab');
    else url.searchParams.set('tab', key);
    goto(url, { replaceState: true, keepFocus: true, noScroll: true }).then(tick).then(showTabTop);
  }

  // The tabs stay in view while the page scrolls. After a switch, or a search
  // in the transcript, show the new content from its start.
  let tabsTop = $state(null);             // where the tabs are without scrolling
  let stickyBar = $state(null);
  function showTabTop() {
    if (!tabsTop || !stickyBar) return;
    const scrolledPast = tabsTop.getBoundingClientRect().top < stickyBar.getBoundingClientRect().top - 1;
    if (scrolledPast) tabsTop.scrollIntoView({ block: 'start' });
  }

  // In a narrow window the tabs scroll sideways: keep the open one in view.
  let tabBar = $state(null);
  $effect(() => {
    tabBar?.querySelector(`[data-tab="${activeTab}"]`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  });

  async function applyInviteHere(inv, { replace = false } = {}) {
    applyingInvite = true;
    try {
      const res = await api.applyInvite(meetingId, inv, { useTitle: inviteUseTitle, regenerate: true, replace });
      await loadInvite(meetingId);
      if (res.regen_status === 'processing') {
        addToast('Regenerating minutes with the invite…', 'info');
        await loadMeeting(meetingId);
        startRegenPolling({
          successToast: 'Minutes regenerated with the invite',
          errorPrefix: 'Regeneration failed',
        });
      } else {
        addToast('Invite saved', 'success');
      }
    } catch (e) {
      addToast(`Couldn't apply the invite: ${e.message}`, 'error');
    } finally {
      applyingInvite = false;
    }
  }

  // Single poller for any in-flight regeneration (type change, speaker
  // rename, etc.). The server uses one regen_status field across all
  // triggers — only one regen runs at a time per meeting.
  let regenPoller = null;

  async function loadMeetingSeries(id) {
    try {
      const payload = await api.getMeetingSeries(id);
      if (id === meetingId) meetingSeries = payload.series || null;
    } catch {
      if (id === meetingId) meetingSeries = null;
    }
  }

  async function loadSpeakerSuggestions(id) {
    try {
      const payload = await api.getSpeakerSuggestions(id);
      if (id !== meetingId) return;
      const map = {};
      for (const s of payload.suggestions || []) {
        if (s.cluster_id) map[s.cluster_id] = s;
      }
      speakerSuggestions = map;
    } catch (e) {
      if (id === meetingId) speakerSuggestions = {};
    }
  }

  // Synthetic cluster id used in the editor for transcript segments that
  // diarization didn't assign to any real cluster (speaker is null or empty
  // in the transcript JSON). On submit it's translated back to ``""`` for
  // the server, which apply_speaker_mapping recognizes as "rewrite all
  // segments with no speaker label."
  const UNKNOWN_CLUSTER = '__unknown__';

  async function openSpeakerEditor() {
    const segments = transcript?.segments || [];
    const realLabels = [...new Set(segments.map(s => s.speaker).filter(Boolean))];
    const hasUnassigned = segments.some(s => !s.speaker);
    // Append the synthetic Unknown row at the end so the user can see it
    // separately from real clusters. Only include it if there's actually
    // something to rename.
    const uniques = hasUnassigned ? [...realLabels, UNKNOWN_CLUSTER] : realLabels;
    const edits = {};
    const personIds = {};
    for (const label of uniques) {
      if (label === UNKNOWN_CLUSTER) {
        edits[label] = '';
        continue;
      }
      const sugg = speakerSuggestions[label] || {};
      // Prefill high/medium suggestions; leave unknown ones blank for the
      // user. If the label is already a human name (not SPEAKER_XX), keep it.
      if (!label.startsWith('SPEAKER_')) {
        edits[label] = label;
      } else if (sugg.suggested_name && (sugg.suggestion_tier === 'high' || sugg.suggestion_tier === 'medium')) {
        edits[label] = sugg.suggested_name;
        personIds[label] = sugg.suggested_person_id || '';
      } else {
        edits[label] = '';
      }
    }
    speakerEdits = edits;
    speakerPersonIds = personIds;
    newPersonForms = {};
    showSpeakerEditor = true;
    // Load people in the background for autocomplete. Don't block opening
    // the editor on this — the <datalist> is purely additive, the editor is
    // usable without it.
    try {
      const payload = await api.getPeople();
      knownPeople = (payload.items || []).map(p => ({
        person_id: p.person_id, name: p.name, email: p.email,
      }));
    } catch (e) {
      knownPeople = [];
    }
  }

  // Resolve a typed name against knownPeople (case-insensitive exact match).
  // Returns the matched person object or null. Used to show ambient feedback
  // ("Will link to <name>") and to fill speakerPersonIds before submit so the
  // server doesn't have to redo the lookup. The server *does* still resolve
  // independently — this is a UX hint, not a correctness gate.
  function resolveTypedName(name) {
    const trimmed = (name || '').trim().toLowerCase();
    if (!trimmed) return null;
    return knownPeople.find(p => (p.name || '').toLowerCase() === trimmed) || null;
  }

  function openNewPersonForm(label) {
    newPersonForms = {
      ...newPersonForms,
      [label]: { open: true, name: '', email: '', saving: false },
    };
  }

  function closeNewPersonForm(label) {
    const next = { ...newPersonForms };
    delete next[label];
    newPersonForms = next;
  }

  async function submitNewPerson(label) {
    const form = newPersonForms[label];
    if (!form || !form.name.trim()) {
      addToast('Name is required', 'warning');
      return;
    }
    newPersonForms = { ...newPersonForms, [label]: { ...form, saving: true } };
    try {
      const created = await api.createPerson({
        name: form.name.trim(),
        email: form.email.trim() || null,
      });
      speakerEdits = { ...speakerEdits, [label]: created.name };
      speakerPersonIds = { ...speakerPersonIds, [label]: created.person_id };
      closeNewPersonForm(label);
      addToast(`Created person: ${created.name}`, 'success');
    } catch (e) {
      addToast(`Could not create person: ${e.message}`, 'error');
      newPersonForms = { ...newPersonForms, [label]: { ...form, saving: false } };
    }
  }

  async function saveSpeakerEdits(regenerate = true) {
    savingSpeakers = true;
    try {
      const mapping = {};
      const personMapping = {};
      for (const [label, name] of Object.entries(speakerEdits)) {
        if (!name || !name.trim()) continue;
        // Translate the synthetic Unknown placeholder back to "" — the
        // backend treats it as "all null/empty-speaker segments".
        const submitLabel = label === UNKNOWN_CLUSTER ? '' : label;
        mapping[submitLabel] = name.trim();
      }
      // Best-effort prefill of person_mapping from local state. The server
      // resolves any clusters we miss by case-insensitive name match (or
      // creates a new Person on the fly), so this is a UX hint only.
      for (const [label, pid] of Object.entries(speakerPersonIds)) {
        const submitLabel = label === UNKNOWN_CLUSTER ? '' : label;
        if (pid && mapping[submitLabel]) personMapping[submitLabel] = pid;
      }
      if (Object.keys(mapping).length === 0) {
        addToast('No speaker names entered', 'warning');
        return;
      }
      const payload = { mapping, regenerate };
      if (Object.keys(personMapping).length > 0) {
        payload.person_mapping = personMapping;
      }
      const resp = await api.updateTranscriptSpeakers(meetingId, payload);
      const renamed = Object.keys(mapping).length;
      const confirmed = resp?.spk1?.confirmed || 0;
      const created = resp?.spk1?.created_persons || [];
      // Build a single toast that summarises what happened — rename count,
      // voice samples confirmed, and any newly-created persons.
      const parts = [`Renamed ${renamed} speaker(s)`];
      if (confirmed > 0) parts.push(`${confirmed} voice sample(s) saved`);
      if (created.length > 0) {
        parts.push(`created ${created.length} new person(s): ${created.map(p => p.name).join(', ')}`);
      }
      addToast(parts.join('; '), 'success');
      showSpeakerEditor = false;
      // Reload transcript right away so the new labels show even before the
      // async regen completes.
      await loadTranscript(meetingId);
      await loadSpeakerSuggestions(meetingId);
      if (regenerate) {
        // Server already scheduled the background regen — just refresh so
        // the regen pill shows "processing" and start polling.
        await loadMeeting(meetingId);
        startRegenPolling({
          successToast: 'Minutes regenerated with new speaker names',
          errorPrefix: 'Speaker rename regen failed',
        });
      }
    } catch (e) {
      addToast(`Failed to update speakers: ${e.message}`, 'error');
    } finally {
      savingSpeakers = false;
    }
  }

  // --- External notes -----------------------------------------------------
  //
  // The user pastes notes from Teams / Zoom / Meet / Otter etc. We ship the
  // raw text to the server; it archives the paste, kicks off a background
  // job (speaker rename + full regeneration), and returns 202 immediately.
  // We then poll the meeting every few seconds so the status pill updates
  // without the user having to refresh.

  function stopExternalNotesPolling() {
    if (externalNotesPoller) {
      clearInterval(externalNotesPoller);
      externalNotesPoller = null;
    }
  }

  function startExternalNotesPolling() {
    stopExternalNotesPolling();
    // 4s feels responsive without hammering the API; reprocess typically
    // takes 15-60s depending on transcript length + model.
    externalNotesPoller = setInterval(async () => {
      try {
        const raw = await api.getMeeting(meetingId);
        if (raw.external_notes_status !== 'processing') {
          stopExternalNotesPolling();
          // Full reload so the regenerated Minutes tab picks up new content.
          await loadMeeting(meetingId);
          await loadTranscript(meetingId);
          if (raw.external_notes_status === 'ready') {
            addToast('Minutes updated with external notes', 'success');
          } else if (raw.external_notes_status === 'error') {
            addToast(`External-notes update failed: ${raw.external_notes_error || 'unknown error'}`, 'error');
          }
        }
      } catch (e) {
        // Transient errors are fine — keep polling. A hard failure will
        // surface on the next full loadMeeting anyway.
      }
    }, 4000);
  }

  // --- Generic regen polling ----------------------------------------------
  //
  // The server uses a single ``regen_status`` field for any in-flight async
  // regeneration (meeting-type change, speaker rename, …). Only one regen
  // runs at a time per meeting, so one poller is enough. Caller passes
  // success/error toast strings so each trigger can speak its own language.

  function stopRegenPolling() {
    if (regenPoller) {
      clearInterval(regenPoller);
      regenPoller = null;
    }
  }

  function startRegenPolling({ successToast, errorPrefix } = {}) {
    stopRegenPolling();
    regenPoller = setInterval(async () => {
      try {
        const raw = await api.getMeeting(meetingId);
        if (raw.regen_status !== 'processing') {
          stopRegenPolling();
          await loadMeeting(meetingId);
          // Reload transcript too — speaker renames change segment labels.
          await loadTranscript(meetingId);
          if (raw.regen_status === 'ready') {
            addToast(successToast || 'Minutes regenerated', 'success');
          } else if (raw.regen_status === 'error') {
            addToast(
              `${errorPrefix || 'Regeneration failed'}: ${raw.regen_error || 'unknown error'}`,
              'error',
            );
          }
        }
      } catch (e) {
        // Transient errors are fine — keep polling.
      }
    }, 4000);
  }

  async function openEditor() {
    pendingTitle = meeting?.title || '';
    pendingType = meeting?.type || null;
    retranscribeLang = meeting?.language || meeting?.transcript_language || 'fr';
    editing = true;
    if (languageOptions.length === 0) {
      try {
        languageOptions = await api.getLanguages();
      } catch {
        languageOptions = [{ code: 'auto', name: 'Auto-detect' }, { code: 'en', name: 'English' }, { code: 'fr', name: 'French' }];
      }
    }
  }

  function closeEditor() {
    editing = false;
  }

  function handleEditorKeydown(event) {
    if (event.key === 'Escape') {
      event.preventDefault();
      closeEditor();
    }
  }

  /** Saves the title if it was changed. The server keeps it when minutes are rebuilt. */
  async function saveTitleIfChanged() {
    const next = (pendingTitle || '').trim();
    if (!next || next === (meeting?.title || '')) return false;
    await api.updateMeeting(meetingId, { title: next });
    return true;
  }

  async function confirmRetranscribe() {
    showRetranscribeModal = false;
    if (!retranscribeLang) return;
    submittingRetranscribe = true;
    try {
      await saveTitleIfChanged();
      await api.retranscribeMeeting(meetingId, retranscribeLang);
      editing = false;
      addToast('Transcribing again — this can take several minutes…', 'info');
      await loadMeeting(meetingId);
      startRegenPolling({
        successToast: 'Meeting re-transcribed and minutes regenerated',
        errorPrefix: 'Re-transcribe failed',
      });
    } catch (e) {
      addToast(`Failed to re-transcribe: ${e.message}`, 'error');
    } finally {
      submittingRetranscribe = false;
    }
  }

  function requestTypeChange() {
    if (!pendingType || pendingType === meeting?.type) return;
    showTypeChangeModal = true;
  }

  async function confirmTypeChange() {
    showTypeChangeModal = false;
    if (!pendingType || pendingType === meeting?.type) return;
    submittingTypeChange = true;
    try {
      await saveTitleIfChanged();
      await api.changeMeetingType(meetingId, pendingType);
      addToast('Regenerating minutes with new meeting type…', 'info');
      editing = false;
      // Refresh so the status pill shows "processing", then poll until done.
      await loadMeeting(meetingId);
      startRegenPolling({
        successToast: 'Minutes regenerated with new meeting type',
        errorPrefix: 'Type change failed',
      });
    } catch (e) {
      addToast(`Failed to change meeting type: ${e.message}`, 'error');
    } finally {
      submittingTypeChange = false;
    }
  }

  async function submitExternalNotes() {
    const text = externalNotesDraft.trim();
    if (!text) {
      addToast('Paste some notes first', 'warning');
      return;
    }
    submittingExternalNotes = true;
    try {
      await api.submitExternalNotes(meetingId, text);
      addToast('External notes saved — regenerating minutes in the background', 'info');
      // Refresh the meeting so the status pill shows "processing", then
      // poll until it flips.
      await loadMeeting(meetingId);
      startExternalNotesPolling();
    } catch (e) {
      addToast(`Failed to save external notes: ${e.message}`, 'error');
    } finally {
      submittingExternalNotes = false;
    }
  }

  function toggleTopic(idx) {
    const next = new Set(expandedTopics);
    if (next.has(idx)) next.delete(idx);
    else next.add(idx);
    expandedTopics = next;
  }

  function expandAllTopics() {
    expandedTopics = new Set(meeting?.discussion_points?.map((_, i) => i) || []);
  }

  function collapseAllTopics() {
    expandedTopics = new Set();
  }

  function sentimentBadgeClass(sentiment) {
    switch (sentiment) {
      case 'positive':
      case 'constructive':
        return 'bg-green-500/15 text-[var(--success-text)] border-green-500/30';
      case 'negative':
      case 'tense':
        return 'bg-red-500/15 text-[var(--danger-text)] border-red-500/30';
      case 'mixed':
        return 'bg-yellow-500/15 text-[var(--warning-text)] border-yellow-500/30';
      case 'neutral':
        return 'bg-blue-500/15 text-[var(--info-text)] border-blue-500/30';
      default:
        return 'bg-[var(--bg-surface-hover)] text-[var(--text-muted)] border-[var(--border-subtle)]';
    }
  }

  // Action-review state. Action items extracted from the transcript land as
  // "proposed" — the user accepts/rejects each before it joins the tracked
  // set. Counts drive the tab label, the list on the Minutes tab, and the review banner.
  const proposedActions = $derived(
    (meeting?.actions || []).filter(a => (a.proposal_state || 'confirmed') === 'proposed')
  );
  const confirmedActions = $derived(
    (meeting?.actions || []).filter(a => (a.proposal_state || 'confirmed') === 'confirmed')
  );
  const rejectedActions = $derived(
    (meeting?.actions || []).filter(a => (a.proposal_state || 'confirmed') === 'rejected')
  );
  // The list on the Minutes tab: what was rejected only shows on the Actions tab.
  const keptActions = $derived((meeting?.actions || []).filter(a => !rejectedActions.includes(a)));
  let bulkReviewing = $state(false);

  // Keep a list beside this meeting in step with changes made here.
  $effect(() => {
    if (!meeting) return;
    const change = {
      id: meeting.meeting_id,
      title: meeting.title,
      type: meeting.type,
      proposed_action_count: proposedActions.length,
    };
    untrack(() => onChange?.(change));
  });

  async function bulkReview({ confirm = [], reject = [] } = {}) {
    if (!meeting?.meeting_id || (!confirm.length && !reject.length)) return;
    bulkReviewing = true;
    try {
      const result = await api.bulkReviewActionItems(meeting.meeting_id, { confirm, reject });
      meeting.actions = result.items || [];
      addToast(
        confirm.length && reject.length
          ? `Accepted ${confirm.length}, rejected ${reject.length}`
          : confirm.length ? `Accepted ${confirm.length} action${confirm.length === 1 ? '' : 's'}`
          : `Rejected ${reject.length} action${reject.length === 1 ? '' : 's'}`,
        'success',
      );
    } catch (e) {
      addToast(`Review failed: ${e.message}`, 'error');
    } finally {
      bulkReviewing = false;
    }
  }

  function acceptAllProposed() {
    bulkReview({ confirm: proposedActions.map(a => a.action_item_id || a.id) });
  }

  function rejectAllProposed() {
    bulkReview({ reject: proposedActions.map(a => a.action_item_id || a.id) });
  }

  // After a single-row update from ActionItemRow, refetch the meeting so
  // counts/outcomes/tab labels stay in sync. The row already mutated `item`
  // in place, but we also want to recompute derived counts and re-pull the
  // server-rendered markdown (since proposal_state changes re-render the
  // ## Action Items section server-side).
  async function onActionRowUpdate() {
    if (!meeting?.meeting_id) return;
    try {
      const raw = await api.getMeeting(meeting.meeting_id);
      meeting.actions = raw.action_items || [];
      meeting.minutes_markdown = raw.minutes?.markdown_content || meeting.minutes_markdown;
    } catch {
      // best-effort — the row already reflects the change locally
    }
  }

  // `count` is what there is, `flag` what needs attention.
  const tabs = $derived([
    { key: 'minutes', label: 'Minutes' },
    { key: 'transcript', label: 'Transcript' },
    {
      key: 'actions', label: 'Actions', count: confirmedActions.length,
      flag: proposedActions.length ? `${proposedActions.length} to review` : '',
    },
    { key: 'decisions', label: 'Decisions', count: meeting?.decisions?.length },
    { key: 'analytics', label: 'Analytics' },
    {
      key: 'context', label: 'Add context',
      count: (hasNotes ? 1 : 0) + (hasInvite ? 1 : 0) + attachmentCount,
      flag: notesFailed ? 'failed' : '',
    },
  ]);

  function formatDate(dateStr) {
    if (!dateStr) return '';
    // Handle both "2026-03-30" and "2026-03-30T00:00:00" formats
    const raw = dateStr.length === 10 ? dateStr + 'T12:00:00' : dateStr;
    const d = new Date(raw);
    if (isNaN(d.getTime())) return dateStr;
    return d.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' });
  }

  function formatTimestamp(seconds) {
    if (seconds == null) return '';
    const m = Math.floor(seconds / 60);
    const s = Math.floor(seconds % 60);
    return `${m}:${s.toString().padStart(2, '0')}`;
  }

  function isActiveSegment(segment) {
    if (!segment.start_time && segment.start_time !== 0) return false;
    const nextStart = segment.end_time || (segment.start_time + 30);
    return currentAudioTime >= segment.start_time && currentAudioTime < nextStart;
  }

  async function loadMeeting(id) {
    // Loaded again because there are new minutes: show those. Untracked, as an
    // effect calls this and must not run again for every other tab.
    untrack(() => {
      if (meeting?.meeting_id === id && activeTab !== 'minutes') openTab('minutes');
    });
    loading = true;
    meeting = null;
    transcript = null;
    showAllAttendees = false;
    try {
      const raw = await api.getMeeting(id);
      if (id !== meetingId) return; // another meeting was opened meanwhile
      meeting = {
        ...raw,
        type: raw.meeting_type,
        attendees: (raw.attendees || []).map(a => typeof a === 'string' ? a : (a.name || a.email || '')),
        actions: raw.action_items || [],
        decisions: raw.decisions || [],
        minutes_markdown: raw.minutes?.markdown_content || null,
        summary: raw.minutes?.summary || raw.summary || null,
        detailed_notes: raw.minutes?.detailed_notes || null,
        duration: raw.duration,
        participant_sentiments: raw.participant_sentiments || {},
        effectiveness_score: raw.effectiveness_score || 0,
        // Structured minutes fields
        discussion_points: raw.minutes?.discussion_points || [],
        risks_and_concerns: raw.minutes?.risks_and_concerns || [],
        follow_ups: raw.minutes?.follow_ups || [],
        parking_lot: raw.minutes?.parking_lot || [],
        key_topics: raw.minutes?.key_topics || [],
        sections: raw.minutes?.sections || [],
        sentiment: raw.minutes?.sentiment || null,
        external_notes: raw.external_notes || '',
        external_notes_status: raw.external_notes_status || null,
        external_notes_error: raw.external_notes_error || null,
        regen_status: raw.regen_status || null,
        regen_error: raw.regen_error || null,
        language: raw.language || null,
        transcript_language: raw.transcript_language || null,
        language_low_confidence: !!raw.language_low_confidence,
      };
      // Keep the textarea in sync with whatever the server currently has.
      // On first load this pre-fills the paste; on status-poll refreshes
      // we'd otherwise clobber an in-progress edit, but that's OK — the
      // textarea is disabled while submittingExternalNotes is true.
      externalNotesDraft = raw.external_notes || '';
      // If we landed on a meeting that's already mid-processing (e.g. the
      // user navigated away and came back), resume polling so the pill
      // updates without requiring a new submit.
      if (raw.external_notes_status === 'processing' && !externalNotesPoller) {
        startExternalNotesPolling();
      }
      // Same logic for any in-flight regeneration (type change, speaker
      // rename, …): if the user navigated away mid-regeneration and came
      // back, resume polling. Generic toast strings — we don't know which
      // trigger started it.
      if (raw.regen_status === 'processing' && !regenPoller) {
        startRegenPolling({
          successToast: 'Minutes regenerated',
          errorPrefix: 'Regeneration failed',
        });
      }
      // Reset expanded discussion topics on new meeting load
      expandedTopics = new Set();
    } catch (e) {
      if (id !== meetingId) return;
      console.error('Failed to load meeting:', e);
      addToast('Failed to load meeting', 'error');
    } finally {
      if (id === meetingId) loading = false;
    }
  }

  async function loadTranscript(id) {
    try {
      const loaded = await api.getTranscript(id);
      if (id === meetingId) transcript = loaded;
    } catch (e) {
      if (id === meetingId && meeting?.transcript_text) {
        transcript = { full_text: meeting.transcript_text, segments: [] };
      }
    }
  }

  async function loadAnalytics(id) {
    try {
      const loaded = await api.getAnalytics(id);
      if (id === meetingId) analytics = loaded;
    } catch (e) {
      if (id === meetingId) analytics = null;
    }
  }

  async function handleRegenerate() {
    // /regenerate is async — server returns 202 with regen_status=processing
    // and the background task flips it to ready/error. Same pattern as the
    // type-change and rename flows.
    regenerating = true;
    try {
      await api.regenerateMeeting(meetingId);
      addToast('Regenerating minutes…', 'info');
      // Refresh so the regen pill shows "processing", then poll until done.
      await loadMeeting(meetingId);
      startRegenPolling({
        successToast: 'Minutes regenerated',
        errorPrefix: 'Regeneration failed',
      });
    } catch (e) {
      addToast(`Failed to regenerate minutes: ${e.message}`, 'error');
    } finally {
      regenerating = false;
    }
  }

  async function handleDelete() {
    try {
      await api.deleteMeeting(meetingId);
      addToast('Meeting deleted', 'success');
      if (onDelete) {
        onDelete(meetingId);
      } else {
        goto('/');
      }
    } catch (e) {
      addToast('Failed to delete meeting', 'error');
    }
  }

  async function handleTagsChange(tags) {
    const id = meetingId;
    let saved = meeting.tags;
    try {
      saved = (await api.updateMeeting(id, { tags })).tags;
    } catch (e) {
      addToast(`Failed to update tags: ${e.message}`, 'error');
    }
    // A new array also takes back what the editor showed if saving failed.
    if (id === meetingId && meeting) meeting.tags = [...saved];
  }

  async function saveTitle() {
    if (!pendingTitle.trim()) {
      addToast('Title cannot be empty', 'warning');
      return;
    }
    const typeChosen = pendingType !== meeting?.type;
    savingTitle = true;
    try {
      if (await saveTitleIfChanged()) {
        // Reload so the embedded markdown heading + any other derived fields
        // pick up the new title.
        await loadMeeting(meetingId);
        addToast('Title updated', 'success');
      }
      // Another type was picked but not applied yet: keep the panel open.
      if (!typeChosen) editing = false;
    } catch (e) {
      addToast(`Failed to update title: ${e.message}`, 'error');
    } finally {
      savingTitle = false;
    }
  }

  function sentimentColor(sentiment) {
    switch (sentiment) {
      case 'positive': return 'bg-green-400';
      case 'negative': return 'bg-red-400';
      case 'mixed': return 'bg-yellow-400';
      default: return 'bg-gray-400';
    }
  }

  function sentimentLabel(sentiment) {
    return sentiment ? sentiment.charAt(0).toUpperCase() + sentiment.slice(1) : 'Unknown';
  }

  // Search in the transcript: only the lines that match, by text or speaker.
  let transcriptQuery = $state('');
  let shownSegment = $state(-1);          // picked from the results
  const speakerNames = $derived(
    Object.fromEntries((transcript?.speakers || []).map(s => [s.label, s.name || s.label]))
  );
  const speakerName = (segment) => speakerNames[segment.speaker] || segment.speaker || 'Unknown';
  const foundSegments = $derived(
    (transcript?.segments || [])
      .map((segment, index) => ({ segment, index }))
      .filter(({ segment }) => hasMatch(segment.text, transcriptQuery) || hasMatch(speakerName(segment), transcriptQuery))
  );

  function searchTranscript() {
    shownSegment = -1;
    tick().then(showTabTop);
  }

  async function showInTranscript(index) {
    transcriptQuery = '';
    shownSegment = index;
    await tick();
    document.querySelector(`[data-segment="${index}"]`)?.scrollIntoView({ block: 'center' });
  }

  function seekToTimestamp(seconds) {
    audioPlayerRef?.seekTo(seconds);
  }

  $effect(() => {
    pageTitle.set(meeting?.title || '');
    return () => pageTitle.set('');
  });

  // Watch for meetingId changes and reload
  $effect(() => {
    const id = meetingId;
    if (id) {
      // Stop any in-flight external-notes poller from the previous meeting
      // before we kick off loads for the new one — loadMeeting() will
      // re-start polling if the new meeting is still processing.
      stopExternalNotesPolling();
      stopRegenPolling();
      // Reset what belongs to the previous meeting.
      editing = false;
      storedInvite = null;
      attachmentCount = 0;
      transcriptQuery = '';
      shownSegment = -1;
      loadMeeting(id);
      loadTranscript(id);
      loadAnalytics(id);
      loadSpeakerSuggestions(id);
      loadMeetingSeries(id);
      loadInvite(id);
      loadAttachmentCount(id);
    }
    // Cleanup when this component unmounts.
    return () => {
      stopExternalNotesPolling();
      stopRegenPolling();
    };
  });
</script>

<div class="p-6">
  {#if loading}
    <div class="space-y-4">
      <Skeleton type="text" lines={2} />
      <Skeleton type="text" lines={6} />
    </div>
  {:else if meeting}
    <!-- Header: title, one line of details, people -->
    <div class="flex items-start justify-between gap-3 mb-1.5">
      <h1 class="min-w-0 text-2xl font-semibold text-[var(--text-primary)] break-words">
        {meeting.title || 'Untitled Meeting'}
      </h1>
      <button
        onclick={() => (editing ? closeEditor() : openEditor())}
        aria-expanded={editing}
        title="Edit the title, type and language"
        class="shrink-0 px-3 py-1.5 text-sm text-[var(--text-secondary)] border border-[var(--border-subtle)] rounded-lg
               hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)] transition-colors duration-150"
      >
        {editing ? 'Close' : 'Edit'}
      </button>
    </div>

    <div class="flex items-center gap-x-3 gap-y-1 flex-wrap mb-2.5 text-sm text-[var(--text-secondary)]">
      <MeetingTypeBadge type={meeting.type} />
      <span>{[formatDate(meeting.date), formatDuration(meeting.duration)].filter(Boolean).join(' · ')}</span>
      {#if meeting.effectiveness_score > 0}
        <span class="inline-flex gap-px text-xs" title="Effectiveness: {meeting.effectiveness_score}/5">
          {#each Array(5) as _, i}
            <span class={i < meeting.effectiveness_score ? 'text-yellow-400' : 'text-[var(--text-muted)] opacity-30'}>★</span>
          {/each}
        </span>
      {/if}
      {#if meetingSeries}
        <a href="/series/{meetingSeries.series_id}" class="text-[var(--accent)] hover:underline" title="Part of a series">
          {meetingSeries.title} series →
        </a>
      {/if}
      {#if meeting.regen_status === 'processing' || notesBusy}
        <span class="inline-flex items-center gap-1.5 text-[var(--info-text)]">
          <svg class="w-3.5 h-3.5 animate-spin" fill="none" viewBox="0 0 24 24" aria-hidden="true">
            <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
            <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v4a4 4 0 00-4 4H4z"></path>
          </svg>
          Regenerating minutes…
        </span>
      {:else}
        {#if meeting.regen_status === 'error'}
          <span
            class="px-2 py-0.5 rounded-full text-xs bg-red-500/15 text-[var(--danger-text)] border border-red-500/30"
            title={meeting.regen_error || 'Regeneration failed'}
          >
            Regeneration failed
          </span>
        {/if}
        {#if meeting.transcript_text && meeting.language_low_confidence && !editing}
          <button
            onclick={openEditor}
            class="px-2 py-0.5 rounded-full text-xs bg-amber-500/15 text-[var(--warning-text)] border border-amber-500/30 hover:underline"
            title="Language auto-detection was unsure. If the transcript looks wrong, transcribe it again in the right language."
          >
            Language unsure: {(meeting.transcript_language || 'auto').toUpperCase()}
          </button>
        {/if}
      {/if}
    </div>

    {#if meeting.attendees?.length}
      {#if showAllAttendees}
        <div class="flex items-center gap-2 flex-wrap mb-4">
          {#each meeting.attendees as attendee}
            <div class="flex items-center gap-1.5 px-2 py-1 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-full">
              <PersonAvatar name={attendee} size="sm" />
              <span class="text-xs text-[var(--text-secondary)]">{attendee}</span>
              {#if meeting.participant_sentiments?.[attendee]}
                <span
                  class="w-2 h-2 rounded-full {sentimentColor(meeting.participant_sentiments[attendee])}"
                  title="{sentimentLabel(meeting.participant_sentiments[attendee])}"
                ></span>
              {/if}
            </div>
          {/each}
          <button onclick={() => showAllAttendees = false} class="text-xs text-[var(--accent)] hover:underline">Show less</button>
        </div>
      {:else}
        <button
          onclick={() => showAllAttendees = true}
          title="Show everyone"
          class="flex items-center gap-2 max-w-full mb-4 text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
        >
          <span class="flex gap-1 shrink-0" aria-hidden="true">
            {#each meeting.attendees.slice(0, 5) as attendee}
              <PersonAvatar name={attendee} size="sm" />
            {/each}
          </span>
          <span class="truncate">{meeting.attendees.slice(0, 3).join(', ')}</span>
          {#if meeting.attendees.length > 3}<span class="shrink-0">+{meeting.attendees.length - 3}</span>{/if}
        </button>
      {/if}
    {/if}

    {#if editing}
      <!-- Title, type and language. Each button does one thing, because the
           server runs one job per meeting at a time. -->
      <!-- svelte-ignore a11y_no_static_element_interactions -->
      <div
        onkeydown={handleEditorKeydown}
        class="mb-5 p-4 space-y-4 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg"
      >
        <form onsubmit={(e) => { e.preventDefault(); saveTitle(); }}>
          <label for="edit-title" class="block text-xs font-medium text-[var(--text-secondary)] mb-1">Title</label>
          <div class="flex gap-2">
            <!-- svelte-ignore a11y_autofocus -->
            <input
              id="edit-title"
              type="text"
              bind:value={pendingTitle}
              disabled={savingTitle}
              maxlength="200"
              autofocus
              class="flex-1 min-w-0 {editorField}"
            />
            <button type="submit" disabled={savingTitle || !pendingTitle.trim()} class={editorButton}>
              {savingTitle ? 'Saving…' : 'Save'}
            </button>
          </div>
        </form>

        {#if meeting.regen_status === 'processing' || notesBusy}
          <p class="text-xs text-[var(--text-muted)]">The type and language can be changed when the minutes are ready.</p>
        {:else}
          {#if meeting.transcript_text || meeting.minutes_markdown}
            <div>
              <label for="edit-type" class="block text-xs font-medium text-[var(--text-secondary)] mb-1">Type</label>
              <div class="flex gap-2">
                <select id="edit-type" bind:value={pendingType} disabled={submittingTypeChange} class="flex-1 min-w-0 {editorField}">
                  {#each MEETING_TYPE_GROUPS as g}
                    <optgroup label={g.group}>
                      {#each g.items as t}
                        <option value={t.value}>{t.label}</option>
                      {/each}
                    </optgroup>
                  {/each}
                </select>
                <button
                  onclick={requestTypeChange}
                  disabled={submittingTypeChange || !pendingType || pendingType === meeting.type}
                  class={editorJobButton}
                >
                  Change type
                </button>
              </div>
              <p class="mt-1 text-xs text-[var(--text-muted)]">Writes new minutes that fit the type.</p>
            </div>
          {/if}
          {#if meeting.transcript_text}
            <div>
              <label for="edit-language" class="block text-xs font-medium text-[var(--text-secondary)] mb-1">
                Language of the recording
              </label>
              <div class="flex gap-2">
                <select id="edit-language" bind:value={retranscribeLang} disabled={submittingRetranscribe} class="flex-1 min-w-0 {editorField}">
                  {#each languageOptions as l}
                    <option value={l.code}>{l.name}</option>
                  {/each}
                </select>
                <button
                  onclick={() => showRetranscribeModal = true}
                  disabled={submittingRetranscribe || !languageOptions.length}
                  class={editorJobButton}
                >
                  Transcribe again
                </button>
              </div>
              <p class="mt-1 text-xs text-[var(--text-muted)]">
                Makes a new transcript and new minutes, which can take several minutes. The old transcript is kept as a backup.
              </p>
            </div>
          {/if}
        {/if}
      </div>
    {/if}

    <!-- Tabs and Export stay at the top while the rest scrolls -->
    <div bind:this={tabsTop}></div>
    <div bind:this={stickyBar} class="sticky top-0 z-10 -mx-6 px-6 mb-5 bg-[var(--bg-primary)] border-b border-[var(--border-subtle)]">
      <div class="flex items-center gap-3">
        <!-- The tabs scroll sideways when they don't fit -->
        <div class="flex flex-1 min-w-0 overflow-x-auto" bind:this={tabBar}>
          {#each tabs as tab}
            <button
              onclick={() => openTab(tab.key)}
              data-tab={tab.key}
              aria-current={activeTab === tab.key ? 'true' : undefined}
              class="shrink-0 inline-flex items-center gap-1.5 px-3 py-2.5 text-sm font-medium whitespace-nowrap border-b-2 transition-colors duration-150
                     {activeTab === tab.key
                       ? 'text-[var(--accent)] border-[var(--accent)]'
                       : 'text-[var(--text-secondary)] border-transparent hover:text-[var(--text-primary)] hover:border-[var(--border-subtle)]'}"
            >
              {tab.label}
              {#if tab.count}
                <span class="text-xs font-normal text-[var(--text-muted)]">{tab.count}</span>
              {/if}
              {#if tab.flag}
                <span class="px-1.5 py-0.5 rounded text-xs leading-none
                             {tab.flag === 'failed' ? 'bg-red-500/15 text-[var(--danger-text)]' : 'bg-accent/10 text-[var(--accent)]'}">{tab.flag}</span>
              {/if}
            </button>
          {/each}
        </div>
        <ExportMenu {meetingId} meetingTitle={meeting.title || meetingId} />
      </div>
      {#if activeTab === 'transcript' && transcript?.segments?.length}
        <div class="flex items-center gap-3 py-2.5">
          <div class="relative flex-1 max-w-md">
            <svg class="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-[var(--text-muted)]" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z"/>
            </svg>
            <input
              bind:value={transcriptQuery}
              onkeydown={(e) => { if (e.key === 'Escape') transcriptQuery = ''; }}
              oninput={searchTranscript}
              placeholder="Search this transcript..."
              aria-label="Search this transcript"
              class="w-full pl-10 pr-3 py-1.5 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
                     placeholder-[var(--text-muted)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
            />
          </div>
          {#if transcriptQuery.trim()}
            <span class="text-xs text-[var(--text-muted)]" role="status">
              {foundSegments.length} of {transcript.segments.length} lines
            </span>
            <button onclick={() => transcriptQuery = ''} class="text-xs text-[var(--accent)] hover:underline">Clear</button>
          {/if}
        </div>
      {/if}
    </div>

    <!-- Tab content -->
    <div class="mb-8">
      {#if activeTab === 'minutes'}
        <AssistantNotes {meetingId} />
        {#if meeting.minutes_markdown || meeting.summary || meeting.detailed_notes || meeting.discussion_points?.length || meeting.sections?.length}
          {#snippet viewToggle()}
            <button
              onclick={() => showRawMarkdown = !showRawMarkdown}
              class="text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)]"
            >
              {showRawMarkdown ? 'Structured view' : 'Raw markdown'}
            </button>
          {/snippet}

          {#if showRawMarkdown}
            <!-- Raw markdown fallback for users who prefer it -->
            <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg px-4 py-3.5">
              <div class="flex justify-end mb-2">{@render viewToggle()}</div>
              <MarkdownRenderer content={meeting.minutes_markdown} />
            </div>
          {:else}
            <div class="space-y-3">
              {#if !meeting.summary}
                <div class="flex justify-end">{@render viewToggle()}</div>
              {/if}
              <!-- Summary card with accent border -->
              {#if meeting.summary}
                <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg overflow-hidden">
                  <div class="flex">
                    <div class="w-1 bg-[var(--accent)]"></div>
                    <div class="flex-1 px-4 py-3.5">
                      <div class="flex items-center justify-between mb-2">
                        <h3 class="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">Summary</h3>
                        <div class="flex items-center gap-3">
                          {#if meeting.sentiment}
                            <span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-xs font-medium {sentimentBadgeClass(meeting.sentiment)}">
                              <span class="w-1.5 h-1.5 rounded-full bg-current"></span>
                              {sentimentLabel(meeting.sentiment)}
                            </span>
                          {/if}
                          {@render viewToggle()}
                        </div>
                      </div>
                      <div class="text-[var(--text-primary)]"><MarkdownRenderer content={meeting.summary} /></div>
                    </div>
                  </div>
                </div>
              {/if}

              <!-- Decisions and risks, side by side when there is room for both -->
              {#if meeting.decisions?.length || meeting.risks_and_concerns?.length}
                <div class="grid grid-cols-[repeat(auto-fit,minmax(min(18rem,100%),1fr))] gap-3">
                  {#if meeting.decisions?.length}
                    <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg px-4 py-3.5">
                      <div class="flex items-center justify-between mb-3">
                        <h3 class="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                          Decisions ({meeting.decisions.length})
                        </h3>
                        <button
                          onclick={() => openTab('decisions')}
                          class="text-xs text-[var(--accent)] hover:underline"
                        >
                          Details →
                        </button>
                      </div>
                      <ul class="space-y-2">
                        {#each meeting.decisions as d}
                          <li class="flex gap-2 text-sm text-[var(--text-primary)]">
                            <span class="text-[var(--accent)] mt-0.5">◆</span>
                            <div class="flex-1 min-w-0"><MarkdownRenderer content={d.description} /></div>
                          </li>
                        {/each}
                      </ul>
                    </div>
                  {/if}
                  {#if meeting.risks_and_concerns?.length}
                    <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg overflow-hidden">
                      <div class="flex h-full">
                        <div class="w-1 bg-yellow-500"></div>
                        <div class="flex-1 px-4 py-3.5">
                          <h3 class="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)] mb-3">
                            Risks & Concerns ({meeting.risks_and_concerns.length})
                          </h3>
                          <ul class="space-y-2">
                            {#each meeting.risks_and_concerns as risk}
                              <li class="flex gap-2 text-sm text-[var(--text-primary)]">
                                <span class="text-[var(--warning-text)] mt-0.5">⚠</span>
                                <div class="flex-1">
                                  <span>{risk.description}</span>
                                  {#if risk.raised_by}
                                    <span class="text-xs text-[var(--text-muted)] ml-1">— {risk.raised_by}</span>
                                  {/if}
                                </div>
                              </li>
                            {/each}
                          </ul>
                        </div>
                      </div>
                    </div>
                  {/if}
                </div>
              {/if}

              <!-- Detailed narrative notes -->
              {#if meeting.detailed_notes}
                <details class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg overflow-hidden group" open>
                  <summary class="cursor-pointer px-4 py-2.5 flex items-center justify-between hover:bg-[var(--bg-surface-hover)]">
                    <h3 class="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">Detailed Notes</h3>
                    <svg class="w-4 h-4 text-[var(--text-muted)] transition-transform group-open:rotate-90" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7"/>
                    </svg>
                  </summary>
                  <div class="px-4 pb-4 pt-3 border-t border-[var(--border-subtle)]">
                    <MarkdownRenderer content={meeting.detailed_notes} />
                  </div>
                </details>
              {/if}

              <!-- Key topics chips -->
              {#if meeting.key_topics?.length}
                <div class="flex flex-wrap gap-1.5">
                  {#each meeting.key_topics as topic}
                    <span class="inline-flex items-center px-2.5 py-1 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-full text-xs text-[var(--text-secondary)]">
                      #{topic}
                    </span>
                  {/each}
                </div>
              {/if}

              <!-- Discussion topics (collapsible cards) -->
              {#if meeting.discussion_points?.length}
                <div>
                  <div class="flex items-center justify-between mb-3">
                    <h3 class="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                      Discussion ({meeting.discussion_points.length})
                    </h3>
                    <button
                      onclick={() => expandedTopics.size === meeting.discussion_points.length ? collapseAllTopics() : expandAllTopics()}
                      class="text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                    >
                      {expandedTopics.size === meeting.discussion_points.length ? 'Collapse all' : 'Expand all'}
                    </button>
                  </div>
                  <div class="space-y-2">
                    {#each meeting.discussion_points as topic, idx}
                      {@const isOpen = expandedTopics.has(idx)}
                      <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg overflow-hidden transition-colors hover:border-[var(--text-muted)]">
                        <button
                          onclick={() => toggleTopic(idx)}
                          class="w-full flex items-start gap-3 px-3.5 py-2.5 text-left"
                        >
                          <svg
                            class="w-4 h-4 mt-0.5 text-[var(--text-muted)] shrink-0 transition-transform {isOpen ? 'rotate-90' : ''}"
                            fill="none" stroke="currentColor" viewBox="0 0 24 24"
                          >
                            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7"/>
                          </svg>
                          <div class="flex-1 min-w-0">
                            <div class="flex items-center justify-between gap-3 flex-wrap">
                              <h4 class="text-sm font-semibold text-[var(--text-primary)]">{topic.topic || 'Untitled topic'}</h4>
                              <div class="flex items-center gap-2">
                                {#if topic.sentiment}
                                  <span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full border text-xs font-medium {sentimentBadgeClass(topic.sentiment)}">
                                    {sentimentLabel(topic.sentiment)}
                                  </span>
                                {/if}
                                {#if topic.participants?.length}
                                  <div class="flex -space-x-1">
                                    {#each topic.participants.slice(0, 3) as p}
                                      <div title={p} class="ring-2 ring-[var(--bg-surface)] rounded-full">
                                        <PersonAvatar name={p} size="sm" />
                                      </div>
                                    {/each}
                                    {#if topic.participants.length > 3}
                                      <span class="ring-2 ring-[var(--bg-surface)] w-6 h-6 rounded-full bg-[var(--bg-surface-hover)] text-xs text-[var(--text-muted)] flex items-center justify-center">
                                        +{topic.participants.length - 3}
                                      </span>
                                    {/if}
                                  </div>
                                {/if}
                              </div>
                            </div>
                            {#if !isOpen && topic.summary}
                              <p class="text-xs text-[var(--text-muted)] mt-1 line-clamp-2">{topic.summary}</p>
                            {/if}
                          </div>
                        </button>
                        {#if isOpen}
                          <div class="px-3.5 pb-3.5 pl-[42px]">
                            {#if topic.summary}
                              <div class="text-[var(--text-secondary)]"><MarkdownRenderer content={topic.summary} /></div>
                            {/if}
                            {#if topic.participants?.length}
                              <div class="mt-3 flex flex-wrap gap-1.5">
                                {#each topic.participants as p}
                                  <span class="inline-flex items-center gap-1 px-2 py-0.5 bg-[var(--bg-surface-hover)] rounded-full text-xs text-[var(--text-secondary)]">
                                    <PersonAvatar name={p} size="sm" />
                                    {p}
                                  </span>
                                {/each}
                              </div>
                            {/if}
                          </div>
                        {/if}
                      </div>
                    {/each}
                  </div>
                </div>
              {/if}

              <!-- Sections fallback: used by older meetings and text+regex path
                   where the LLM produced markdown sections instead of structured
                   discussion_points. Only renders when there are no discussion
                   points AND there are sections to show. -->
              {#if !meeting.discussion_points?.length && meeting.sections?.length}
                {@const renderableSections = meeting.sections.filter(s => {
                  const h = (s.heading || '').toLowerCase();
                  const t = (s.type || '').toLowerCase();
                  // Skip sections that are already rendered as dedicated cards
                  return !['summary', 'action items', 'actions', 'decisions', 'key topics',
                          'risks & concerns', 'risks and concerns', 'follow-ups', 'follow ups',
                          'parking lot'].includes(h) &&
                         !['summary', 'action_items', 'decisions', 'key_topics'].includes(t);
                })}
                {#if renderableSections.length}
                  <div>
                    <h3 class="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)] mb-3">
                      Discussion ({renderableSections.length})
                    </h3>
                    <div class="space-y-2">
                      {#each renderableSections as section, idx}
                        {@const isOpen = expandedTopics.has(1000 + idx)}
                        <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg overflow-hidden transition-colors hover:border-[var(--text-muted)]">
                          <button
                            onclick={() => toggleTopic(1000 + idx)}
                            class="w-full flex items-start gap-3 px-3.5 py-2.5 text-left"
                          >
                            <svg
                              class="w-4 h-4 mt-0.5 text-[var(--text-muted)] shrink-0 transition-transform {isOpen ? 'rotate-90' : ''}"
                              fill="none" stroke="currentColor" viewBox="0 0 24 24"
                            >
                              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7"/>
                            </svg>
                            <div class="flex-1 min-w-0">
                              <h4 class="text-sm font-semibold text-[var(--text-primary)]">{section.heading || 'Section'}</h4>
                              {#if !isOpen && section.content}
                                <p class="text-xs text-[var(--text-muted)] mt-1 line-clamp-2">{section.content.slice(0, 200)}</p>
                              {/if}
                            </div>
                          </button>
                          {#if isOpen && section.content}
                            <div class="px-3.5 pb-3.5 pl-[42px]">
                              <p class="text-read text-[var(--text-secondary)] whitespace-pre-wrap">{section.content}</p>
                            </div>
                          {/if}
                        </div>
                      {/each}
                    </div>
                  </div>
                {/if}
              {/if}

              <!-- Fallback: if no structured data, show markdown -->
              {#if !meeting.summary && !meeting.discussion_points?.length && !meeting.sections?.length && meeting.minutes_markdown}
                <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-6">
                  <MarkdownRenderer content={meeting.minutes_markdown} />
                </div>
              {/if}

              <!-- Parking lot -->
              {#if meeting.parking_lot?.length}
                <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] border-dashed rounded-lg px-4 py-3.5">
                  <h3 class="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)] mb-3">
                    Parking lot ({meeting.parking_lot.length})
                  </h3>
                  <ul class="space-y-1.5">
                    {#each meeting.parking_lot as item}
                      <li class="text-sm text-[var(--text-secondary)]">• {item}</li>
                    {/each}
                  </ul>
                </div>
              {/if}

              <!-- Follow-ups -->
              {#if meeting.follow_ups?.length}
                <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg px-4 py-3.5">
                  <h3 class="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)] mb-3">
                    Follow-ups ({meeting.follow_ups.length})
                  </h3>
                  <ul class="space-y-2">
                    {#each meeting.follow_ups as f}
                      <li class="flex gap-2 text-sm text-[var(--text-primary)]">
                        <span class="text-[var(--text-muted)] mt-0.5">→</span>
                        <div class="flex-1">
                          <span>{f.description}</span>
                          {#if f.owner}
                            <span class="text-xs text-[var(--text-muted)] ml-1">— {f.owner}</span>
                          {/if}
                          {#if f.timeframe}
                            <span class="inline-flex items-center px-1.5 py-0.5 ml-2 bg-[var(--bg-surface-hover)] rounded text-xs text-[var(--text-muted)]">{f.timeframe}</span>
                          {/if}
                        </div>
                      </li>
                    {/each}
                  </ul>
                </div>
              {/if}

              <!-- Action items, last. Accepting and changing them happens in their tab. -->
              {#if keptActions.length}
                <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg px-4 py-3.5">
                  <div class="flex items-center justify-between mb-3">
                    <h3 class="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                      Action items
                      <span class="ml-1 normal-case font-normal text-[var(--text-muted)]">
                        {confirmedActions.length} confirmed{#if proposedActions.length} · <span class="text-[var(--accent)] font-medium">{proposedActions.length} to review</span>{/if}
                      </span>
                    </h3>
                    <button
                      onclick={() => openTab('actions')}
                      class="text-xs text-[var(--accent)] hover:underline"
                    >
                      {proposedActions.length ? 'Review →' : 'Details →'}
                    </button>
                  </div>
                  <ul class="space-y-2">
                    {#each keptActions as a}
                      {@const proposed = a.proposal_state === 'proposed'}
                      <li class="flex gap-2 text-sm">
                        <span class="mt-0.5 {proposed ? 'text-[var(--accent)]' : 'text-[var(--text-muted)]'}">
                          {proposed ? '?' : '○'}
                        </span>
                        <div class="flex-1 min-w-0">
                          <span class="text-[var(--text-primary)]">{a.description}</span>
                          {#if a.owner}
                            <span class="text-xs text-[var(--text-muted)] ml-1">— {a.owner}</span>
                          {/if}
                        </div>
                      </li>
                    {/each}
                  </ul>
                </div>
              {/if}
            </div>
          {/if}
        {:else}
          <p class="text-sm text-[var(--text-muted)] italic">No minutes generated yet.</p>
        {/if}

      {:else if activeTab === 'context'}
        <!--
          Things the user adds to improve the minutes:
          - Notes from a meeting app. On submit the server archives the paste at
            data/external_notes/{id}.md, names the speakers and writes the
            minutes again with it, and appends a verbatim "## External notes"
            section. We poll /meetings/{id} until it is done.
          - The invite or participant list, for names, type and agenda.
          - Files, links and images (spec/09). Their summaries go into the next
            minutes, with a "## Attachments" section.
        -->
        {#snippet section(key, title, hint, added, body)}
          <details
            bind:open={openContext[key]}
            class="group bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg"
          >
            <summary class="flex items-center gap-3 px-4 py-3 cursor-pointer list-none rounded-lg hover:bg-[var(--bg-surface-hover)]">
              <svg class="w-4 h-4 shrink-0 text-[var(--text-muted)] transition-transform group-open:rotate-90" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7"/>
              </svg>
              <span class="flex-1 min-w-0">
                <span class="block text-sm font-semibold text-[var(--text-primary)]">{title}</span>
                <span class="block text-xs text-[var(--text-muted)]">{hint}</span>
              </span>
              {#if added}
                <span class="shrink-0 px-2 py-0.5 rounded-full text-xs bg-green-500/15 text-[var(--success-text)]">{added}</span>
              {/if}
            </summary>
            <div class="px-4 pb-4 pt-3 space-y-3 border-t border-[var(--border-subtle)]">
              {@render body()}
            </div>
          </details>
        {/snippet}

        {#snippet notesBody()}
          {#if notesBusy}
            <div class="flex items-center gap-2 px-3 py-2 rounded-md bg-blue-500/10 border border-blue-500/30 text-xs text-[var(--info-text)]">
              <svg class="w-4 h-4 animate-spin" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"/>
              </svg>
              Writing new minutes. This usually takes 15–60 seconds.
            </div>
          {:else if notesFailed}
            <div class="px-3 py-2 rounded-md bg-red-500/10 border border-red-500/30 text-xs text-[var(--danger-text)]">
              <div class="font-medium">Last update failed</div>
              <div class="mt-0.5 text-[var(--text-muted)]">{meeting.external_notes_error || 'Unknown error'}</div>
            </div>
          {:else if hasNotes && meeting.external_notes_status === 'ready'}
            <p class="text-xs text-[var(--text-muted)]">The minutes use these notes. Edit them and save to run again.</p>
          {/if}
          <textarea
            bind:value={externalNotesDraft}
            rows="12"
            aria-label="Notes from the meeting app"
            placeholder="Paste the notes here..."
            disabled={submittingExternalNotes || notesBusy}
            class="w-full px-3 py-2 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-md text-sm text-[var(--text-primary)] font-mono leading-relaxed focus:outline-none focus:border-[var(--accent)] disabled:opacity-60"
          ></textarea>
          <div class="flex items-center justify-between gap-3">
            <p class="text-xs text-[var(--text-muted)]">
              Also saved word for word under "External notes" in the minutes.
            </p>
            <button
              onclick={submitExternalNotes}
              disabled={submittingExternalNotes || notesBusy || !externalNotesDraft.trim()}
              class={editorButton}
            >
              {submittingExternalNotes ? 'Saving…' : 'Save & update minutes'}
            </button>
          </div>
        {/snippet}

        {#snippet inviteBody()}
          {#if hasInvite}
            <div class="text-xs text-[var(--text-secondary)] border border-[var(--border-subtle)] rounded-lg p-3 space-y-1">
              {#if storedInvite.invite}
                <p><span class="text-[var(--text-muted)]">Invite:</span> {storedInvite.invite.title || 'untitled'}
                  {#if storedInvite.invite.attendees?.length}· {storedInvite.invite.attendees.length} invited{/if}</p>
              {/if}
              {#if storedInvite.participants?.length}
                <p><span class="text-[var(--text-muted)]">Joined:</span> {storedInvite.participants.join(', ')}
                  <button type="button"
                          onclick={() => inviteBox?.edit('participants', { attendees: storedInvite.participants.map((name) => ({ name, email: null })) })}
                          class="ml-1 text-[var(--accent)] hover:underline">Edit</button></p>
              {/if}
            </div>
          {/if}
          <label class="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
            <input type="checkbox" bind:checked={inviteUseTitle} />
            Use the invite's title as the meeting title (unless you set one yourself)
          </label>
          <InviteBox
            bind:this={inviteBox}
            applyLabel={applyingInvite ? 'Applying…' : 'Apply & regenerate minutes'}
            busy={applyingInvite || meeting.regen_status === 'processing'}
            onapply={applyInviteHere}
          />
        {/snippet}

        {#snippet filesBody()}
          <!-- Only while open: the panel takes screenshots pasted anywhere on the page. -->
          {#if openContext.files}
            <AttachmentsPanel {meetingId} onChanged={() => loadAttachmentCount(meetingId)} />
            <p class="text-xs text-[var(--text-muted)]">
              To use a new file in the minutes, choose Regenerate at the bottom of the page when the file is ready.
            </p>
          {/if}
        {/snippet}

        <div class="space-y-3 max-w-3xl">
          {@render section('notes', 'Notes from a meeting app',
            'From Teams, Zoom, Google Meet, Otter and others. Names the speakers and updates the minutes.',
            hasNotes ? 'Added' : '', notesBody)}
          {@render section('invite', 'Invite and participants',
            'A screenshot or the text of the invite, or the list of who joined. Gives names and the agenda.',
            hasInvite ? 'Added' : '', inviteBody)}
          {@render section('files', 'Files and links',
            'Slides, PDFs, screenshots or web pages. Each one is summarized for the minutes.',
            attachmentCount ? `${attachmentCount} added` : '', filesBody)}
        </div>

      {:else if activeTab === 'transcript'}
        {#if meeting.has_audio}
          <div class="mb-4">
            <AudioPlayer
              bind:this={audioPlayerRef}
              src="/api/meetings/{meetingId}/audio"
              onTimeUpdate={(t) => currentAudioTime = t}
            />
          </div>
        {/if}

        {#if transcript?.segments?.length}
          {@const speakerColors = ['#6366F1', '#0EA5E9', '#22C55E', '#F59E0B', '#EC4899', '#F97316', '#14B8A6', '#A855F7']}
          {@const uniqueSpeakers = [...new Set(transcript.segments.map(s => s.speaker).filter(Boolean))]}
          {@const colorFor = (label) => label ? speakerColors[uniqueSpeakers.indexOf(label) % speakerColors.length] : '#6B7280'}
          {@const hasGenericLabels = uniqueSpeakers.some(s => /^SPEAKER_\d+$/.test(s))}

          <!-- Speaker legend + edit button -->
          {#if uniqueSpeakers.length > 0}
            <div class="flex items-center justify-between flex-wrap gap-2 mb-3 pb-3 border-b border-[var(--border-subtle)]">
              <div class="flex flex-wrap gap-2">
                {#each uniqueSpeakers as label}
                  <span class="inline-flex items-center gap-1.5 text-xs text-[var(--text-secondary)]">
                    <span class="w-2 h-2 rounded-full" style="background-color: {colorFor(label)}"></span>
                    {speakerNames[label] || label}
                  </span>
                {/each}
              </div>
              <button
                onclick={openSpeakerEditor}
                class="text-xs text-[var(--accent)] hover:underline"
                title="Rename speakers and regenerate minutes"
              >
                {hasGenericLabels ? 'Name speakers' : 'Edit names'}
              </button>
            </div>
          {/if}

          <!-- Speaker rename editor -->
          {#if showSpeakerEditor}
            <!--
              ``editorSpeakers`` extends the legend's ``uniqueSpeakers`` with
              a synthetic Unknown row when any segment has a null/empty
              speaker (e.g. diarization gaps). The Unknown row isn't shown
              in the legend above, but it must be renameable.
            -->
            {@const hasUnassigned = transcript.segments.some(s => !s.speaker)}
            {@const editorSpeakers = hasUnassigned ? [...uniqueSpeakers, UNKNOWN_CLUSTER] : uniqueSpeakers}
            <div class="mb-4 p-4 bg-[var(--bg-surface)] border border-[var(--accent)] rounded-lg">
              <!--
                Single shared <datalist> populated from /people. Each rename
                input references it via list="known-people" — the browser
                handles the autocomplete dropdown for free.
              -->
              <datalist id="known-people">
                {#each knownPeople as p}
                  <option value={p.name}></option>
                {/each}
              </datalist>
              <h4 class="text-sm font-semibold text-[var(--text-primary)] mb-1">Rename speakers</h4>
              <p class="text-xs text-[var(--text-muted)] mb-3">
                Voice samples are learned automatically — suggested names come from previous meetings. Type a known name to link voices across meetings, or a new name to add a person on the fly. Minutes regenerate in the background.
              </p>
              <div class="space-y-2 mb-3">
                {#each editorSpeakers as label}
                  {@const isUnknown = label === UNKNOWN_CLUSTER}
                  {@const sugg = isUnknown ? {} : (speakerSuggestions[label] || {})}
                  {@const tier = sugg.suggestion_tier}
                  {@const speechSec = sugg.speech_seconds || 0}
                  {@const canCreateNew = !isUnknown && speechSec > 30 && !tier}
                  {@const matchedPerson = resolveTypedName(speakerEdits[label])}
                  {@const displayLabel = isUnknown ? 'Unknown' : label}
                  {@const swatchColor = isUnknown ? '#6B7280' : colorFor(label)}
                  <div class="space-y-1.5">
                    <div class="flex items-center gap-3">
                      <span class="w-2 h-2 rounded-full shrink-0" style="background-color: {swatchColor}"></span>
                      <span class="text-xs font-mono text-[var(--text-muted)] w-24 shrink-0">{displayLabel}</span>
                      <input
                        type="text"
                        list="known-people"
                        bind:value={speakerEdits[label]}
                        oninput={() => {
                          // Keep speakerPersonIds in sync with what was typed
                          // so person_mapping is sent for matched names. The
                          // server resolves anyway, but this avoids an extra
                          // round-trip for the common case.
                          const m = resolveTypedName(speakerEdits[label]);
                          speakerPersonIds = { ...speakerPersonIds, [label]: m ? m.person_id : '' };
                        }}
                        placeholder="e.g. Tom"
                        class="flex-1 px-2 py-1 bg-[var(--bg-surface-hover)] border border-[var(--border-subtle)] rounded text-sm text-[var(--text-primary)]
                               focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
                      />
                      {#if tier === 'high' && sugg.suggested_name}
                        <span
                          class="inline-flex items-center gap-1 text-xs font-medium px-1.5 py-0.5 rounded bg-green-500/15 text-[var(--success-text)] border border-green-500/30 shrink-0"
                          title="Matched {sugg.suggested_name} with {(sugg.suggestion_score * 100).toFixed(0)}% similarity"
                        >
                          suggested
                        </span>
                      {:else if tier === 'medium' && sugg.suggested_name}
                        <span
                          class="inline-flex items-center gap-1 text-xs font-medium px-1.5 py-0.5 rounded bg-yellow-500/15 text-[var(--warning-text)] border border-yellow-500/30 shrink-0"
                          title="Best guess: {sugg.suggested_name} ({(sugg.suggestion_score * 100).toFixed(0)}% similarity) — confirm or replace"
                        >
                          ? {sugg.suggested_name}
                        </span>
                      {/if}
                    </div>
                    <!--
                      Below-input ambient feedback. Three states:
                        - Typed name matches a known person  → "Will link to <name>"
                        - Typed name is new (and they typed one) → "New person — will be created"
                        - Empty → nothing
                    -->
                    {#if speakerEdits[label]?.trim() && matchedPerson}
                      <div class="ml-[9px] pl-6 text-xs text-[var(--text-muted)]">
                        Will link to existing person <span class="text-[var(--text-secondary)]">{matchedPerson.name}</span>
                        {#if matchedPerson.email}<span class="text-[var(--text-muted)]"> · {matchedPerson.email}</span>{/if}
                      </div>
                    {:else if speakerEdits[label]?.trim() && !speakerEdits[label].startsWith('SPEAKER_')}
                      <div class="ml-[9px] pl-6 text-xs text-[var(--text-muted)]">
                        New name — a person will be created and the voice signature stored.
                      </div>
                    {/if}
                    {#if canCreateNew && !newPersonForms[label]?.open}
                      <div class="ml-[9px] pl-6 text-xs text-[var(--text-muted)]">
                        {Math.round(speechSec)}s of speech, no match.
                        <button
                          type="button"
                          class="text-[var(--accent)] hover:underline"
                          onclick={() => openNewPersonForm(label)}
                        >
                          + Create new person
                        </button>
                      </div>
                    {/if}
                    {#if newPersonForms[label]?.open}
                      <div class="ml-[9px] pl-6 flex items-center gap-2">
                        <input
                          type="text"
                          placeholder="Name"
                          bind:value={newPersonForms[label].name}
                          class="flex-1 px-2 py-1 bg-[var(--bg-surface-hover)] border border-[var(--border-subtle)] rounded text-xs text-[var(--text-primary)]
                                 focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
                        />
                        <input
                          type="email"
                          placeholder="Email (optional)"
                          bind:value={newPersonForms[label].email}
                          class="flex-1 px-2 py-1 bg-[var(--bg-surface-hover)] border border-[var(--border-subtle)] rounded text-xs text-[var(--text-primary)]
                                 focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
                        />
                        <button
                          type="button"
                          disabled={newPersonForms[label].saving}
                          onclick={() => submitNewPerson(label)}
                          class="px-2 py-1 bg-[var(--accent)] text-on-accent text-xs rounded hover:opacity-90 disabled:opacity-50"
                        >
                          {newPersonForms[label].saving ? 'Saving…' : 'Add'}
                        </button>
                        <button
                          type="button"
                          onclick={() => closeNewPersonForm(label)}
                          class="text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                        >
                          Cancel
                        </button>
                      </div>
                    {/if}
                  </div>
                {/each}
              </div>
              <div class="flex items-center gap-2">
                <button
                  onclick={() => saveSpeakerEdits(true)}
                  disabled={savingSpeakers}
                  class="px-3 py-1.5 bg-[var(--accent)] text-on-accent text-xs font-medium rounded
                         hover:opacity-90 disabled:opacity-50 transition-opacity"
                >
                  {savingSpeakers ? 'Saving...' : 'Save & regenerate minutes'}
                </button>
                <button
                  onclick={() => saveSpeakerEdits(false)}
                  disabled={savingSpeakers}
                  class="px-3 py-1.5 text-xs font-medium text-[var(--text-secondary)]
                         border border-[var(--border-subtle)] rounded
                         hover:bg-[var(--bg-surface-hover)] disabled:opacity-50"
                >
                  Save only
                </button>
                <button
                  onclick={() => showSpeakerEditor = false}
                  disabled={savingSpeakers}
                  class="px-3 py-1.5 text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                >
                  Cancel
                </button>
              </div>
            </div>
          {/if}

          {#snippet marked(text)}
            {#each matchParts(text, transcriptQuery) as part}{#if part.hit}<mark class="rounded-sm bg-accent/20 text-[var(--text-primary)]">{part.text}</mark>{:else}{part.text}{/if}{/each}
          {/snippet}

          {#if !foundSegments.length}
            <p class="py-8 text-sm text-center text-[var(--text-muted)]">Nothing in this transcript matches “{transcriptQuery.trim()}”.</p>
          {/if}
          <div class="space-y-1">
            {#each foundSegments as { segment, index } (index)}
              {@const speakerColor = colorFor(segment.speaker)}
              <div
                data-segment={index}
                class="flex gap-3 p-3 rounded-lg transition-colors duration-150
                       {index === shownSegment ? 'bg-accent/10' : isActiveSegment(segment) ? 'bg-accent/5' : 'hover:bg-[var(--bg-surface-hover)]'}"
              >
                <button
                  onclick={() => seekToTimestamp(segment.start_time)}
                  class="text-xs font-mono text-[var(--text-muted)] hover:text-[var(--accent)] shrink-0 w-10 text-right"
                >
                  {formatTimestamp(segment.start_time)}
                </button>
                <div class="flex-1 min-w-0">
                  <span class="inline-flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
                    <span class="w-2 h-2 rounded-full shrink-0" style="background-color: {speakerColor}"></span>
                    {@render marked(speakerName(segment))}
                  </span>
                  <p class="text-sm text-[var(--text-secondary)] mt-0.5">{@render marked(segment.text)}</p>
                </div>
                {#if transcriptQuery.trim()}
                  <button
                    onclick={() => showInTranscript(index)}
                    class="shrink-0 self-start text-xs text-[var(--accent)] hover:underline"
                  >
                    Show in transcript
                  </button>
                {/if}
              </div>
            {/each}
          </div>
        {:else if transcript?.full_text}
          <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5">
            <p class="text-read text-[var(--text-primary)] whitespace-pre-wrap">{transcript.full_text}</p>
          </div>
        {:else}
          <p class="text-sm text-[var(--text-muted)] italic">No transcript available.</p>
        {/if}

      {:else if activeTab === 'actions'}
        {#if meeting.actions?.length}
          {#if proposedActions.length}
            <!-- Review banner: extracted action items haven't been blessed yet.
                 They stay out of the global tracker, exports, and prior-action
                 carryover until the user accepts (or rejects) them here. -->
            <div class="mb-4 p-4 rounded-lg border border-accent/40 bg-accent/5 flex items-center gap-3 flex-wrap">
              <div class="flex-1 min-w-[200px]">
                <p class="text-sm font-medium text-[var(--text-primary)]">
                  {proposedActions.length} proposed action{proposedActions.length === 1 ? '' : 's'} to review
                </p>
                <p class="text-xs text-[var(--text-muted)] mt-0.5">
                  Accept turns each into a tracked action. Edit before accepting if the wording is off.
                </p>
              </div>
              <div class="flex items-center gap-2">
                <button
                  onclick={acceptAllProposed}
                  disabled={bulkReviewing}
                  class="text-xs px-3 py-1.5 rounded bg-[var(--accent)] text-on-accent hover:opacity-90 disabled:opacity-40"
                >
                  Accept all
                </button>
                <button
                  onclick={rejectAllProposed}
                  disabled={bulkReviewing}
                  class="text-xs px-3 py-1.5 rounded border border-[var(--border-subtle)] hover:bg-[var(--bg-surface-hover)] disabled:opacity-40"
                >
                  Reject all
                </button>
              </div>
            </div>
          {/if}
          <div class="space-y-1">
            {#each meeting.actions as item (item.action_item_id || item.id)}
              <ActionItemRow {item} showMeeting={false} onUpdate={onActionRowUpdate} />
            {/each}
          </div>
        {:else}
          <p class="text-sm text-[var(--text-muted)] italic">No action items from this meeting.</p>
        {/if}

      {:else if activeTab === 'decisions'}
        {#if meeting.decisions?.length}
          <div class="space-y-3">
            {#each meeting.decisions as decision}
              <DecisionCard {decision} />
            {/each}
          </div>
        {:else}
          <p class="text-sm text-[var(--text-muted)] italic">No decisions from this meeting.</p>
        {/if}

      {:else if activeTab === 'analytics'}
        {#if analytics}
          <!-- Talk-Time Distribution -->
          <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5 mb-4">
            <h3 class="text-sm font-semibold text-[var(--text-primary)] mb-4">Talk-Time Distribution</h3>
            {#if !analytics.has_diarization}
              <p class="text-xs text-[var(--text-muted)] mb-3">Speaker diarization was not available for this meeting. All talk time is attributed to a single speaker.</p>
            {/if}
            <div class="space-y-3">
              {#each analytics.speakers as speaker}
                {@const barColors = ['#6366F1', '#0EA5E9', '#22C55E', '#F59E0B', '#EC4899', '#F97316', '#14B8A6', '#A855F7']}
                {@const colorIndex = analytics.speakers.indexOf(speaker) % barColors.length}
                <div>
                  <div class="flex items-center justify-between mb-1">
                    <span class="text-sm font-medium text-[var(--text-primary)]">{speaker.speaker}</span>
                    <span class="text-xs text-[var(--text-muted)]">
                      {speaker.talk_time_percentage}% &middot; {Math.round(speaker.talk_time_seconds)}s &middot; {speaker.segment_count} segments
                    </span>
                  </div>
                  <div class="w-full h-3 bg-[var(--bg-surface-hover)] rounded-full overflow-hidden">
                    <div
                      class="h-full rounded-full transition-all duration-500"
                      style="width: {speaker.talk_time_percentage}%; background-color: {barColors[colorIndex]}"
                    ></div>
                  </div>
                </div>
              {/each}
            </div>
          </div>

          <!-- Question Frequency -->
          <div class="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
            <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5">
              <h3 class="text-sm font-semibold text-[var(--text-primary)] mb-3">Questions Asked</h3>
              <div class="space-y-2">
                {#each analytics.speakers.filter(s => s.question_count > 0) as speaker}
                  <div class="flex items-center justify-between">
                    <span class="text-sm text-[var(--text-secondary)]">{speaker.speaker}</span>
                    <span class="inline-flex items-center px-2 py-0.5 bg-[var(--bg-surface-hover)] rounded-full text-xs font-medium text-[var(--text-primary)]">
                      {speaker.question_count} question{speaker.question_count !== 1 ? 's' : ''}
                    </span>
                  </div>
                {/each}
                {#if analytics.speakers.every(s => s.question_count === 0)}
                  <p class="text-sm text-[var(--text-muted)] italic">No questions detected.</p>
                {/if}
              </div>
            </div>

            <!-- Monologues -->
            <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5">
              <h3 class="text-sm font-semibold text-[var(--text-primary)] mb-3">Monologues (&gt;3 min)</h3>
              <div class="space-y-2">
                {#each analytics.speakers.filter(s => s.monologues.length > 0) as speaker}
                  {#each speaker.monologues as mono}
                    <div class="flex items-center justify-between">
                      <span class="text-sm text-[var(--text-secondary)]">{speaker.speaker}</span>
                      <span class="text-xs text-[var(--text-muted)]">
                        {Math.round(mono.duration_seconds / 60)}m {Math.round(mono.duration_seconds % 60)}s
                        at {Math.floor(mono.start / 60)}:{Math.floor(mono.start % 60).toString().padStart(2, '0')}
                      </span>
                    </div>
                  {/each}
                {/each}
                {#if analytics.speakers.every(s => s.monologues.length === 0)}
                  <p class="text-sm text-[var(--text-muted)] italic">No monologues detected.</p>
                {/if}
              </div>
            </div>
          </div>

          <!-- Summary stats -->
          <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-5">
            <div class="grid grid-cols-3 gap-4 text-center">
              <div>
                <div class="text-2xl font-semibold text-[var(--text-primary)]">{Math.round(analytics.total_duration_seconds / 60)}</div>
                <div class="text-xs text-[var(--text-muted)]">Minutes</div>
              </div>
              <div>
                <div class="text-2xl font-semibold text-[var(--text-primary)]">{analytics.speakers.length}</div>
                <div class="text-xs text-[var(--text-muted)]">Speakers</div>
              </div>
              <div>
                <div class="text-2xl font-semibold text-[var(--text-primary)]">{analytics.speakers.reduce((sum, s) => sum + s.question_count, 0)}</div>
                <div class="text-xs text-[var(--text-muted)]">Questions</div>
              </div>
            </div>
          </div>
        {:else}
          <p class="text-sm text-[var(--text-muted)] italic">No analytics available for this meeting.</p>
        {/if}
      {/if}
    </div>

    <!-- Tags -->
    <div class="mb-8">
      <h3 class="text-xs font-medium text-[var(--text-muted)] uppercase tracking-wider mb-2">Tags</h3>
      <TagEditor
        tags={meeting.tags}
        onAdd={(tag) => handleTagsChange([...meeting.tags, tag])}
        onRemove={(tag) => handleTagsChange(meeting.tags.filter(t => t !== tag))}
      />
    </div>

    <!-- Action bar -->
    <div class="flex items-center gap-3 pt-6 border-t border-[var(--border-subtle)]">
      <button
        onclick={handleRegenerate}
        disabled={regenerating}
        class="px-4 py-2 text-sm font-medium text-[var(--text-secondary)]
               border border-[var(--border-subtle)] rounded-lg
               hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)]
               disabled:opacity-50 transition-colors duration-150"
      >
        {regenerating ? 'Regenerating...' : 'Regenerate'}
      </button>

      <div class="ml-auto">
        <button
          onclick={() => showDeleteModal = true}
          class="px-4 py-2 text-sm font-medium text-[var(--danger-text)]
                 border border-danger/30 rounded-lg
                 hover:bg-danger/10
                 transition-colors duration-150"
        >
          Delete
        </button>
      </div>
    </div>
  {:else}
    <div class="flex items-center justify-center h-48">
      <p class="text-sm text-[var(--text-muted)]">Meeting not found</p>
    </div>
  {/if}
</div>

<ConfirmModal
  bind:open={showDeleteModal}
  title="Delete Meeting"
  message="This will permanently delete this meeting and all associated data. This action cannot be undone."
  confirmLabel="Delete"
  danger={true}
  onConfirm={handleDelete}
/>

<ConfirmModal
  bind:open={showTypeChangeModal}
  title="Regenerate as {pendingType ? (MEETING_TYPE_MAP[pendingType]?.label || pendingType) : ''}?"
  message={
    'This will discard the current minutes and rebuild them against the new template. The transcript, audio, and any pasted external notes are preserved. The new summary will be ready in 15-60 seconds.'
  }
  confirmLabel="Regenerate"
  onConfirm={confirmTypeChange}
  onCancel={() => { showTypeChangeModal = false; }}
/>

<ConfirmModal
  bind:open={showRetranscribeModal}
  title="Transcribe again in {languageOptions.find(l => l.code === retranscribeLang)?.name || retranscribeLang}?"
  message="This replaces the transcript and the minutes, and can take several minutes. The old transcript is kept as a backup."
  confirmLabel="Transcribe again"
  onConfirm={confirmRetranscribe}
  onCancel={() => { showRetranscribeModal = false; }}
/>
