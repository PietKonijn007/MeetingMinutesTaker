<script>
  /**
   * One meeting in a list, on two lines so that many fit on the screen. The
   * summary is the tooltip. `data-meeting-row` lets the Meetings page move
   * between rows with the keyboard.
   */
  import MeetingTypeBadge from './MeetingTypeBadge.svelte';

  /** @type {{
   *   meeting: ReturnType<typeof import('$lib/meetings.js').toMeeting>,
   *   selected?: boolean,
   *   when?: string,
   *   onSelect: (id: string) => void,
   *   onDelete: (meeting: object) => void
   * }} */
  let { meeting, selected = false, when = '', onSelect, onDelete } = $props();

  const people = $derived(meeting.attendees || []);
  // The summary is markdown; a tooltip shows plain text.
  const summaryText = $derived(
    (meeting.summary || '')
      .replace(/^\s*(?:[-*+]|\d+\.)\s+/gm, '')
      .replace(/(\*\*|__|\*|_|`)(.+?)\1/g, '$2')
      .replace(/\s+/g, ' ')
      .trim()
  );
</script>

<div class="group relative">
  <button
    onclick={() => onSelect(meeting.id)}
    data-meeting-row={meeting.id}
    aria-current={selected ? 'true' : undefined}
    title={summaryText || undefined}
    class="w-full text-left py-2 px-2.5 rounded-lg border-l-2 transition-colors duration-150 scroll-mt-10
           {selected
             ? 'bg-accent/10 border-[var(--accent)]'
             : 'hover:bg-[var(--bg-surface-hover)] border-transparent'}"
  >
    <span class="flex items-baseline justify-between gap-3">
      <span class="min-w-0 truncate text-sm font-medium text-[var(--text-primary)]">{meeting.title || 'Untitled Meeting'}</span>
      {#if when}<span class="shrink-0 text-xs text-[var(--text-muted)] group-hover:invisible">{when}</span>{/if}
    </span>
    <span class="flex items-center gap-2 mt-1 text-xs text-[var(--text-muted)]">
      <span class="shrink-0"><MeetingTypeBadge type={meeting.type} /></span>
      <span class="flex-1 min-w-0 truncate">
        {people.slice(0, 3).join(', ')}{people.length > 3 ? ` +${people.length - 3}` : ''}
      </span>
      {#if meeting.proposed_action_count > 0}
        <span
          class="shrink-0 px-1.5 py-0.5 rounded bg-accent/10 text-[var(--accent)] font-medium"
          title="{meeting.proposed_action_count === 1 ? '1 proposed action needs' : `${meeting.proposed_action_count} proposed actions need`} review"
        >
          {meeting.proposed_action_count} to review
        </span>
      {/if}
    </span>
  </button>
  <button
    type="button"
    onclick={() => onDelete(meeting)}
    class="absolute top-1.5 right-2 p-1 rounded text-[var(--text-muted)] opacity-0 group-hover:opacity-100 focus:opacity-100 hover:text-[var(--danger-text)] hover:bg-[var(--bg-surface-hover)] transition-opacity duration-150"
    title="Delete meeting"
    aria-label="Delete {meeting.title || 'meeting'}"
  >
    <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6M1 7h22M9 7V4a1 1 0 011-1h4a1 1 0 011 1v3"/>
    </svg>
  </button>
</div>
