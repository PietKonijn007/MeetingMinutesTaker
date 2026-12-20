<script>
  /**
   * One meeting in a list, on one line so that many fit on the screen. The
   * people and the summary are the tooltip. `data-meeting-row` lets the Meetings page move
   * between rows with the keyboard.
   */
  import { nameList, plainText } from '$lib/meetings.js';
  import { getMeetingTypeDisplay } from '$lib/meetingTypes.js';

  /** @type {{
   *   meeting: ReturnType<typeof import('$lib/meetings.js').toMeeting>,
   *   selected?: boolean,
   *   when?: string,
   *   onSelect: (id: string) => void,
   *   onDelete: (meeting: object) => void
   * }} */
  let { meeting, selected = false, when = '', onSelect, onDelete } = $props();

  const type = $derived(getMeetingTypeDisplay(meeting.type));
  const tooltip = $derived([
    meeting.title,
    [type.label, nameList(meeting.attendees || [], 6)].filter(Boolean).join(', '),
    plainText(meeting.summary),
  ].filter(Boolean).join('\n'));
</script>

<div class="group relative">
  <button
    onclick={() => onSelect(meeting.id)}
    data-meeting-row={meeting.id}
    aria-current={selected ? 'true' : undefined}
    title={tooltip}
    class="w-full flex items-center gap-2.5 h-9 px-3.5 text-left text-sm transition-colors duration-100 scroll-mt-8 focus-visible:-outline-offset-2
           {selected ? 'bg-[var(--bg-surface-hover)] shadow-[inset_0_0_0_1px_var(--ring)]' : 'hover:bg-[var(--bg-surface-hover)]'}"
  >
    <span class="shrink-0 w-2 h-2 rounded-sm" style="background-color: {type.color}" aria-hidden="true"></span>
    <span class="flex-1 min-w-0 truncate text-[var(--text-primary)] {selected ? 'font-medium' : ''}">{meeting.title || 'Untitled Meeting'}</span>
    {#if meeting.proposed_action_count > 0}
      <span
        class="shrink-0 text-[0.8125rem] font-medium text-[var(--accent)]"
        title="{meeting.proposed_action_count === 1 ? '1 proposed action needs' : `${meeting.proposed_action_count} proposed actions need`} review"
      >
        {meeting.proposed_action_count} to review
      </span>
    {:else}
      <span class="shrink-0 text-[0.8125rem] text-[var(--text-muted)]">{type.short}</span>
    {/if}
    {#if when}<span class="shrink-0 font-mono text-[0.8125rem] text-[var(--text-muted)] group-hover:invisible">{when}</span>{/if}
  </button>
  <button
    type="button"
    onclick={() => onDelete(meeting)}
    class="absolute top-1.5 right-3 p-1.5 rounded text-[var(--text-muted)] opacity-0 group-hover:opacity-100 focus:opacity-100 hover:text-[var(--danger-text)] transition-opacity duration-150"
    title="Delete meeting"
    aria-label="Delete {meeting.title || 'meeting'}"
  >
    <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6M1 7h22M9 7V4a1 1 0 011-1h4a1 1 0 011 1v3"/>
    </svg>
  </button>
</div>
