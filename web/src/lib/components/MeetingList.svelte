<script>
  /** All meetings, newest first, under Today, Yesterday, This week and months. */
  import { groupByPeriod } from '$lib/meetings.js';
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

  const groups = $derived(groupByPeriod(meetings));

  /** The day, unless the heading says it already, and the time if there is one. */
  function when(meeting, label) {
    if (!meeting.date) return '';
    const [day, clock = ''] = meeting.date.split('T');
    const time = clock.slice(0, 5);
    const parts = [];
    if (label !== 'Today' && label !== 'Yesterday') {
      parts.push(new Date(`${day}T12:00:00`).toLocaleDateString('en-US', {
        weekday: 'short', month: 'short', day: 'numeric',
      }));
    }
    if (time && time !== '00:00') parts.push(time); // midnight means no time is known
    return parts.join(', ');
  }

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

<div class="px-4 pb-4">
  {#each groups as group, i (`${group.label}-${i}`)}
    <section aria-label={group.label}>
      <h3 class="sticky top-0 z-10 py-2 bg-[var(--bg-surface)] text-xs font-semibold text-[var(--text-muted)] uppercase tracking-wider">
        {group.label}
      </h3>
      <div class="space-y-1 mb-3">
        {#each group.meetings as meeting (meeting.id)}
          <MeetingRow
            {meeting}
            when={when(meeting, group.label)}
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
