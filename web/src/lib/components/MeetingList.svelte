<script>
  /** All meetings, newest first, under the day they were on. */
  import { groupByDay, timeOf } from '$lib/meetings.js';
  import MeetingRow from './MeetingRow.svelte';

  /** @type {{
   *   meetings: Array<object>,
   *   total: number,
   *   loadingMore?: boolean,
   *   selectedMeetingId: string|null,
   *   onSelectMeeting: (id: string) => void,
   *   onDelete: (meeting: object) => void,
   *   onLoadMore: () => void
   * }} */
  let {
    meetings = [], total = 0, loadingMore = false, selectedMeetingId = null,
    onSelectMeeting, onDelete, onLoadMore,
  } = $props();

  const groups = $derived(groupByDay(meetings));

  // Load the next page when the button comes near, so scrolling is enough.
  function whenNear(node) {
    const observer = new IntersectionObserver(
      (entries) => { if (entries.some((e) => e.isIntersecting)) onLoadMore(); },
      { root: node.closest('.overflow-y-auto'), rootMargin: '400px' },
    );
    observer.observe(node);
    return { destroy: () => observer.disconnect() };
  }
</script>

<div>
  {#each groups as group, i (`${group.day}-${i}`)}
    <section aria-label={group.label} >
      <h3 class="sticky top-0 z-10 flex items-center h-[30px] px-3.5 bg-raised text-[0.8125rem] font-medium text-[var(--text-muted)]">
        {group.label}
      </h3>
      <div>
        {#each group.meetings as meeting (meeting.id)}
          <MeetingRow
            {meeting}
            when={timeOf(meeting)}
            selected={meeting.id === selectedMeetingId}
            onSelect={onSelectMeeting}
            {onDelete}
          />
        {/each}
      </div>
    </section>
  {/each}

  {#if meetings.length < total}
    <!-- Keyed, so the next page is also loaded when this one leaves the button in view -->
    {#key meetings.length}
      <button
        use:whenNear
        onclick={onLoadMore}
        disabled={loadingMore}
        class="w-full py-2 text-sm text-[var(--accent)] hover:underline disabled:opacity-50"
      >
        {loadingMore ? 'Loading…' : `Show more (${meetings.length} of ${total})`}
      </button>
    {/key}
  {/if}
</div>
