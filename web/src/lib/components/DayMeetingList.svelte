<script>
  import { dayLabel, timeOf } from '$lib/meetings.js';
  import MeetingRow from './MeetingRow.svelte';

  /** @type {{
   *   date: string,
   *   meetings: Array<object>,
   *   selectedMeetingId: string|null,
   *   onSelectMeeting: (id: string) => void,
   *   onDelete: (meeting: object) => void
   * }} */
  let { date = '', meetings = [], selectedMeetingId = null, onSelectMeeting, onDelete } = $props();
</script>

<div>
  <h3 class="flex items-center h-[30px] px-3.5 bg-raised text-[0.8125rem] font-medium text-[var(--text-muted)]">
    {dayLabel(date)}
  </h3>

  {#if meetings.length === 0}
    <div class="py-8 text-center">
      <p class="text-sm text-[var(--text-muted)]">No meetings on this day</p>
    </div>
  {:else}
    <div>
      {#each meetings as meeting (meeting.id)}
        <MeetingRow {meeting} when={timeOf(meeting)} selected={meeting.id === selectedMeetingId} onSelect={onSelectMeeting} {onDelete} />
      {/each}
    </div>
  {/if}
</div>
