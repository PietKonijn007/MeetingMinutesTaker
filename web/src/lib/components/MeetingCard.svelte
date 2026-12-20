<script>
  import MeetingTypeBadge from './MeetingTypeBadge.svelte';
  import { countOf, formatDay, formatDuration } from '$lib/format.js';
  import { nameList, plainText } from '$lib/meetings.js';

  /**
   * One meeting in the history of a person, with its summary.
   *
   * @type {{
   *   meeting: {
   *     id: string,
   *     title: string,
   *     date: string,
   *     type: string,
   *     duration: string|number,
   *     attendees: string[],
   *     summary: string,
   *     action_count: number,
   *     decision_count: number
   *   }
   * }}
   */
  let { meeting } = $props();

  const details = $derived([
    formatDuration(meeting.duration),
    meeting.attendees?.length && nameList(meeting.attendees, 4),
    meeting.action_count > 0 && countOf(meeting.action_count, 'action'),
    meeting.decision_count > 0 && countOf(meeting.decision_count, 'decision'),
  ].filter(Boolean));
</script>

<a
  href="/meeting/{meeting.id}"
  class="block px-3 -mx-3 py-3.5 border-t border-[var(--border-soft)] hover:bg-[var(--bg-surface-hover)] transition-colors duration-150"
>
  <span class="flex items-baseline justify-between gap-3">
    <span class="min-w-0 truncate text-[0.9375rem] font-medium text-[var(--text-primary)]">{meeting.title || 'Untitled Meeting'}</span>
    <span class="shrink-0 text-[0.8125rem] text-[var(--text-muted)]">{formatDay(meeting.date)}</span>
  </span>
  <span class="flex items-center gap-x-2 mt-0.5 flex-wrap text-[0.8125rem] text-[var(--text-muted)]">
    <MeetingTypeBadge type={meeting.type} />
    {#each details as detail}<span><span aria-hidden="true" class="mr-2">·</span>{detail}</span>{/each}
  </span>
  {#if meeting.summary}
    <span class="mt-1.5 max-w-3xl text-[0.9375rem] leading-normal text-[var(--text-secondary)] line-clamp-2">{plainText(meeting.summary)}</span>
  {/if}
</a>
