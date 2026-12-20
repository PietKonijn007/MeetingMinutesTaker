<script>
  import { timeOf } from '$lib/meetings.js';
  import MeetingRow from './MeetingRow.svelte';

  /** @type {{
   *   date: string,
   *   meetings: Array<object>,
   *   selectedMeetingId: string|null,
   *   onSelectMeeting: (id: string) => void,
   *   onDelete: (meeting: object) => void
   * }} */
  let { date = '', meetings = [], selectedMeetingId = null, onSelectMeeting, onDelete } = $props();

  const formattedDate = $derived(formatDate(date));

  function formatDate(dateStr) {
    if (!dateStr) return '';
    const d = new Date(dateStr + 'T12:00:00'); // avoid timezone issues
    return d.toLocaleDateString('en-US', {
      weekday: 'long',
      month: 'long',
      day: 'numeric',
      year: 'numeric'
    });
  }
</script>

<div class="px-4 pb-4">
  <h3 class="py-3 border-b border-[var(--border-subtle)] mb-2 text-sm font-semibold text-[var(--text-primary)]">
    {formattedDate}
  </h3>

  {#if meetings.length === 0}
    <div class="py-8 text-center">
      <p class="text-sm text-[var(--text-muted)]">No meetings on this day</p>
    </div>
  {:else}
    <div class="space-y-0.5">
      {#each meetings as meeting (meeting.id)}
        <MeetingRow {meeting} when={timeOf(meeting)} selected={meeting.id === selectedMeetingId} onSelect={onSelectMeeting} {onDelete} />
      {/each}
    </div>
  {/if}
</div>
