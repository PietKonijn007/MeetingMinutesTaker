<script>
  import { api } from '$lib/api.js';
  import { countOf, formatDay } from '$lib/format.js';
  import { addToast } from '$lib/stores/toasts.js';
  import MarkdownRenderer from './MarkdownRenderer.svelte';

  /** Notes an AI assistant left on the meeting. Shows nothing without any. */
  let { meetingId } = $props();

  const LABELS = { question: 'Question', blocker: 'Blocker', followup: 'Follow-up', observation: 'Observation' };

  let notes = $state([]);
  let showResolved = $state(false);
  let saving = $state(null);              // note_id being saved

  const open = $derived(notes.filter((n) => !n.resolved));
  const resolved = $derived(notes.filter((n) => n.resolved));
  const shown = $derived(showResolved ? [...open, ...resolved] : open);

  $effect(() => {
    load(meetingId);
  });

  async function load(id) {
    notes = [];
    showResolved = false;
    try {
      const loaded = await api.getMeetingNotes(id);
      if (id === meetingId) notes = loaded;
    } catch (e) {
      if (id === meetingId) addToast(`Couldn't load the assistant notes: ${e.message}`, 'error');
    }
  }

  async function setResolved(note, value) {
    saving = note.note_id;
    try {
      const saved = await api.resolveNote(note.note_id, value);
      notes = notes.map((n) => (n.note_id === saved.note_id ? saved : n));
    } catch (e) {
      addToast(`Couldn't save the note: ${e.message}`, 'error');
    } finally {
      saving = null;
    }
  }
</script>

{#if notes.length}
  <section
    aria-label="Assistant notes"
    class="mb-3 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg px-4 py-3.5"
  >
    <div class="flex items-center justify-between gap-3">
      <h3 class="text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
        Assistant notes{open.length ? ` (${open.length})` : ''}
      </h3>
      {#if resolved.length}
        <button onclick={() => showResolved = !showResolved} class="text-xs text-[var(--accent)] hover:underline">
          {showResolved ? 'Hide resolved' : `Show ${countOf(resolved.length, 'resolved note')}`}
        </button>
      {/if}
    </div>
    {#if shown.length}
      <ul class="mt-3 space-y-3">
        {#each shown as note (note.note_id)}
          <li class="flex items-start gap-3 {note.resolved ? 'opacity-60' : ''}">
            <div class="flex-1 min-w-0">
              <p class="mb-0.5 text-xs text-[var(--text-muted)]">
                {#if note.label}<span class="font-medium text-[var(--text-secondary)]">{LABELS[note.label] ?? note.label}</span>{' · '}{/if}{formatDay(note.created_at)}
              </p>
              <MarkdownRenderer content={note.content} />
            </div>
            <button
              onclick={() => setResolved(note, !note.resolved)}
              disabled={saving === note.note_id}
              class="shrink-0 text-xs text-[var(--accent)] hover:underline disabled:opacity-50"
            >
              {note.resolved ? 'Reopen' : 'Resolve'}
            </button>
          </li>
        {/each}
      </ul>
    {/if}
  </section>
{/if}
