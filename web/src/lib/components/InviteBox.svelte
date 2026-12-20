<script>
  /**
   * Meeting invite / participant list, pasted by the user.
   *
   * The app has no calendar access, so the user pastes what they can see:
   * a screenshot of the Outlook invite or of the Teams/Zoom participant
   * list (⌘V into the box), or text copied from the invite. "Read" turns it
   * into structured data the user can check and edit before applying.
   *
   * Props:
   *   applyLabel  button text for applying (e.g. "Use for this meeting")
   *   onapply     async (invite) => void, called with the edited result
   *   busy        disables the apply button while the parent works
   *   hint        optional line under the title
   */
  import { api } from '../api.js';
  import { addToast } from '../stores/toasts.js';

  let { applyLabel = 'Use', onapply, busy = false, hint = '' } = $props();

  let kind = $state('invite');          // 'invite' | 'participants'
  let text = $state('');
  let file = $state(null);
  let previewUrl = $state('');
  let reading = $state(false);
  let result = $state(null);           // InviteData from the server, editable
  let newName = $state('');

  function setFile(f) {
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    file = f;
    previewUrl = f ? URL.createObjectURL(f) : '';
  }

  function onPaste(event) {
    const items = event.clipboardData?.items || [];
    for (const item of items) {
      if (item.kind === 'file' && item.type.startsWith('image/')) {
        const blob = item.getAsFile();
        if (blob) {
          // Keep the screenshot out of the attachments panel's own paste handler.
          event.preventDefault();
          event.stopPropagation();
          setFile(new File([blob], `invite-${Date.now()}.png`, { type: blob.type }));
          read();
          return;
        }
      }
    }
    // Plain text pastes into the textarea as usual.
  }

  function onDrop(event) {
    const f = [...(event.dataTransfer?.files || [])].find((x) => x.type.startsWith('image/'));
    if (f) {
      event.preventDefault();
      setFile(f);
      read();
    }
  }

  async function read() {
    if (!file && !text.trim()) {
      addToast('Paste a screenshot or some text from the invite first', 'info');
      return;
    }
    reading = true;
    try {
      result = await api.parseInvite(kind, { text, file });
      if (!result.attendees?.length && !result.title) {
        addToast('Nothing recognisable found — try a tighter screenshot', 'info');
      }
    } catch (e) {
      addToast(`Couldn't read it: ${e.message}`, 'error');
    } finally {
      reading = false;
    }
  }

  function removePerson(i) {
    result.attendees = result.attendees.filter((_, j) => j !== i);
  }

  function addPerson() {
    const name = newName.trim();
    if (!name) return;
    result.attendees = [...(result.attendees || []), { name, email: null }];
    newName = '';
  }

  function clear() {
    result = null;
    text = '';
    setFile(null);
  }

  async function apply() {
    if (!result) return;
    await onapply?.({ ...result, kind });
    clear();
  }

  function when(r) {
    return [r.start, r.end].filter(Boolean).join(' – ');
  }
</script>

<div class="space-y-3">
  <div class="flex items-center gap-2 flex-wrap">
    <div class="inline-flex rounded-lg border border-[var(--border-subtle)] overflow-hidden text-xs">
      <button
        type="button"
        onclick={() => (kind = 'invite')}
        class="px-3 py-1.5 {kind === 'invite' ? 'bg-[var(--accent)] text-white' : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}"
      >Invite</button>
      <button
        type="button"
        onclick={() => (kind = 'participants')}
        class="px-3 py-1.5 {kind === 'participants' ? 'bg-[var(--accent)] text-white' : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}"
      >Participants</button>
    </div>
    <span class="text-xs text-[var(--text-muted)]">
      {kind === 'invite'
        ? 'Screenshot (⌘⌃⇧4, then ⌘V here) or text copied from the Outlook invite'
        : 'Screenshot of the Teams/Zoom participant list — who actually joined'}
    </span>
  </div>
  {#if hint}<p class="text-xs text-[var(--text-muted)]">{hint}</p>{/if}

  {#if !result}
    <div ondragover={(e) => e.preventDefault()} ondrop={onDrop} role="region" aria-label="Paste or drop an invite screenshot">
      {#if previewUrl}
        <div class="flex items-start gap-3 mb-2">
          <img src={previewUrl} alt="Pasted screenshot" class="max-h-32 rounded border border-[var(--border-subtle)]" />
          <button type="button" onclick={() => setFile(null)} class="text-xs text-[var(--text-muted)] hover:text-[var(--accent)]">Remove</button>
        </div>
      {/if}
      <textarea
        bind:value={text}
        onpaste={onPaste}
        rows="3"
        placeholder={kind === 'invite'
          ? 'Paste a screenshot of the invite, or text such as the attendee line "Name <email>; …" or the invite body'
          : 'Paste a screenshot of the participant list, or the names'}
        class="w-full px-3 py-2 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
               focus:outline-none focus:ring-2 focus:ring-[var(--accent)] placeholder-[var(--text-muted)]"
      ></textarea>
      <div class="flex gap-2 mt-2">
        <button
          type="button"
          onclick={read}
          disabled={reading || (!file && !text.trim())}
          class="px-3 py-1.5 bg-[var(--accent)] text-white rounded-lg text-xs font-medium hover:opacity-90 disabled:opacity-40"
        >{reading ? 'Reading…' : 'Read'}</button>
      </div>
    </div>
  {:else}
    <div class="border border-[var(--border-subtle)] rounded-lg p-3 space-y-2 text-sm">
      {#if kind === 'invite'}
        <label class="block">
          <span class="text-xs text-[var(--text-secondary)]">Title</span>
          <input bind:value={result.title}
                 class="w-full mt-0.5 px-2 py-1 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded text-sm text-[var(--text-primary)]" />
        </label>
        {#if when(result) || result.organizer || result.location}
          <p class="text-xs text-[var(--text-secondary)]">
            {#if when(result)}<span>{when(result)}</span>{/if}
            {#if result.organizer}<span> · Organizer: {result.organizer.name}</span>{/if}
            {#if result.location}<span> · {result.location}</span>{/if}
          </p>
        {/if}
      {/if}

      <div>
        <span class="text-xs text-[var(--text-secondary)]">
          {kind === 'invite' ? 'Invited' : 'Joined'} ({result.attendees?.length || 0})
        </span>
        <div class="flex flex-wrap gap-1.5 mt-1">
          {#each result.attendees || [] as p, i}
            <span class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-primary)]"
                  title={p.email || ''}>
              {p.name}
              <button type="button" onclick={() => removePerson(i)} aria-label="Remove {p.name}"
                      class="text-[var(--text-muted)] hover:text-[var(--danger-text)]">×</button>
            </span>
          {/each}
          <input bind:value={newName} placeholder="+ add name"
                 onkeydown={(e) => e.key === 'Enter' && (e.preventDefault(), addPerson())}
                 class="px-2 py-0.5 w-28 bg-transparent border border-dashed border-[var(--border-subtle)] rounded-full text-xs text-[var(--text-primary)]" />
        </div>
      </div>

      {#if kind === 'invite'}
        <label class="block">
          <span class="text-xs text-[var(--text-secondary)]">Agenda / description</span>
          <textarea bind:value={result.agenda} rows="3"
                    class="w-full mt-0.5 px-2 py-1 bg-[var(--bg-primary)] border border-[var(--border-subtle)] rounded text-xs text-[var(--text-primary)]"></textarea>
        </label>
      {/if}

      <div class="flex gap-2 pt-1">
        <button type="button" onclick={apply} disabled={busy}
                class="px-3 py-1.5 bg-[var(--accent)] text-white rounded-lg text-xs font-medium hover:opacity-90 disabled:opacity-40">
          {applyLabel}
        </button>
        <button type="button" onclick={clear}
                class="px-3 py-1.5 bg-[var(--bg-surface)] border border-[var(--border-subtle)] text-[var(--text-secondary)] rounded-lg text-xs hover:text-[var(--text-primary)]">
          Discard
        </button>
      </div>
    </div>
  {/if}
</div>
