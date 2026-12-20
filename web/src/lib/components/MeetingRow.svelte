<script>
  /**
   * One meeting in a list. `data-meeting-row` lets the Meetings page move
   * between rows with the keyboard.
   */
  import MeetingTypeBadge from './MeetingTypeBadge.svelte';
  import { formatDuration } from '$lib/format.js';

  /** @type {{
   *   meeting: ReturnType<typeof import('$lib/meetings.js').toMeeting>,
   *   selected?: boolean,
   *   when?: string,
   *   onSelect: (id: string) => void,
   *   onDelete: (meeting: object) => void
   * }} */
  let { meeting, selected = false, when = '', onSelect, onDelete } = $props();

  const people = $derived(meeting.attendees || []);
  // The summary is markdown; the one-line preview shows it as plain text.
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
    class="w-full text-left py-[7px] pr-9 pl-2.5 rounded-lg border-l-2 transition-colors duration-150 scroll-mt-10
           {selected
             ? 'bg-accent/10 border-[var(--accent)]'
             : 'hover:bg-[var(--bg-surface-hover)] border-transparent'}"
  >
    <h4 class="text-sm font-medium text-[var(--text-primary)] truncate">
      {meeting.title || 'Untitled Meeting'}
    </h4>
    <div class="flex items-center gap-x-2 gap-y-1 mt-1.5 flex-wrap text-xs text-[var(--text-muted)]">
      {#if when}<span>{when}</span>{/if}
      <MeetingTypeBadge type={meeting.type} />
      {#if formatDuration(meeting.duration)}<span>{formatDuration(meeting.duration)}</span>{/if}
      {#if meeting.effectiveness_score > 0}
        <span class="inline-flex gap-px" title="Effectiveness: {meeting.effectiveness_score}/5">
          {#each Array(5) as _, i}
            <span class={i < meeting.effectiveness_score ? 'text-yellow-400' : 'opacity-30'}>★</span>
          {/each}
        </span>
      {/if}
    </div>
    {#if people.length || meeting.proposed_action_count > 0}
      <div class="flex items-center justify-between gap-2 mt-1 text-xs text-[var(--text-muted)]">
        <span class="truncate">
          {people.slice(0, 3).join(', ')}{people.length > 3 ? ` +${people.length - 3}` : ''}
        </span>
        {#if meeting.proposed_action_count > 0}
          <span
            class="shrink-0 px-1.5 py-0.5 rounded bg-accent/10 text-[var(--accent)] font-medium"
            title="{meeting.proposed_action_count} proposed action{meeting.proposed_action_count === 1 ? '' : 's'} need review"
          >
            {meeting.proposed_action_count} to review
          </span>
        {/if}
      </div>
    {/if}
    {#if meeting.summary}
      <p class="text-xs text-[var(--text-secondary)] mt-1 truncate">{summaryText}</p>
    {/if}
  </button>
  <button
    type="button"
    onclick={() => onDelete(meeting)}
    class="absolute top-2 right-2 p-1 rounded text-[var(--text-muted)] opacity-0 group-hover:opacity-100 focus:opacity-100 hover:text-[var(--danger-text)] hover:bg-[var(--bg-surface-hover)] transition-opacity duration-150"
    title="Delete meeting"
    aria-label="Delete {meeting.title || 'meeting'}"
  >
    <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6M1 7h22M9 7V4a1 1 0 011-1h4a1 1 0 011 1v3"/>
    </svg>
  </button>
</div>
