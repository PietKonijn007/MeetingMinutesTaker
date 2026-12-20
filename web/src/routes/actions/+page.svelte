<script>
  import { groupByDue, isClosed } from '$lib/actions.js';
  import { countOf } from '$lib/format.js';
  import { refreshReviewCount } from '$lib/stores/review.js';
  import { api } from '$lib/api.js';
  import { dateKey } from '$lib/meetings.js';
  import Icon from '$lib/components/Icon.svelte';
  import Key from '$lib/components/Key.svelte';
  import PageHeader from '$lib/components/PageHeader.svelte';
  import ReviewList from '$lib/components/ReviewList.svelte';
  import { isShortcut } from '$lib/keys.js';
  import ActionItemRow from '$lib/components/ActionItemRow.svelte';
  import Skeleton from '$lib/components/Skeleton.svelte';
  import EmptyState from '$lib/components/EmptyState.svelte';
  import LoadError from '$lib/components/LoadError.svelte';
  import { addToast } from '$lib/stores/toasts.js';
  import { onMount } from 'svelte';

  const select = `h-[30px] px-2 rounded-lg text-[0.8125rem] border border-[var(--border-subtle)] bg-[var(--bg-primary)] text-[var(--text-secondary)]`;

  let items = $state([]);
  let loading = $state(true);
  let loadError = $state('');
  let ownerFilter = $state('');
  let statusFilter = $state('all');

  // Proposals wait at the top until they are accepted or rejected. Only
  // confirmed actions are in the list below.

  // Admin-only one-time sweep — confirm every still-proposed item from
  // meetings on or before a chosen date. Surfaces the post-migration
  // backlog clear without forcing the user to walk every old meeting.
  let bulkConfirmOpen = $state(false);
  let bulkConfirmDate = $state('');
  let bulkConfirming = $state(false);

  const owners = $derived([...new Set(items.map((i) => i.owner).filter(Boolean))].sort());

  const stateOf = (i) => i.proposal_state || 'confirmed';
  const isDropped = (i) => stateOf(i) === 'rejected' || i.status === 'cancelled';
  const owned = $derived(ownerFilter ? items.filter((i) => i.owner === ownerFilter) : items);
  const toReview = $derived(
    owned
      .filter((i) => stateOf(i) === 'proposed' && !isClosed(i))
      .sort((a, b) => (b.meeting_date ?? '').localeCompare(a.meeting_date ?? ''))
  );
  const confirmed = $derived(owned.filter((i) => stateOf(i) === 'confirmed' && !isDropped(i)));
  const groups = $derived([
    ...(statusFilter === 'done' ? [] : groupByDue(confirmed.filter((i) => !isClosed(i)))),
    ...(statusFilter === 'open' ? [] : [
      { key: 'done', label: 'Completed', items: confirmed.filter((i) => i.status === 'done') },
      { key: 'dropped', label: 'Rejected or cancelled', items: statusFilter === 'done' ? [] : owned.filter(isDropped) },
    ]),
  ].filter((g) => g.items.length));

  // Which groups are folded. Remembered, so a long one can stay out of the way.
  const FOLDED_KEY = 'mm_actions_folded';
  let folded = $state({ done: true, dropped: true, ...savedFolded() });

  function savedFolded() {
    try {
      return JSON.parse(localStorage.getItem(FOLDED_KEY)) ?? {};
    } catch {
      return {};
    }
  }

  function isFolded(key) {
    // Asking for completed items and then hiding them makes no sense.
    return folded[key] && !(key === 'done' && statusFilter === 'done');
  }

  function toggleGroup(key) {
    folded[key] = !folded[key];
    try {
      localStorage.setItem(FOLDED_KEY, JSON.stringify(folded));
    } catch {}
  }

  let loadSeq = 0;

  /** `quiet` keeps the list on screen, so it doesn't jump after a change. */
  async function loadItems({ quiet = false } = {}) {
    const seq = ++loadSeq;
    if (!quiet) loading = true;
    try {
      const loaded = await api.getAllActionItems({ proposal_state: 'all' });
      if (seq !== loadSeq) return; // loaded again meanwhile
      items = loaded;
      loadError = '';
    } catch (e) {
      if (seq !== loadSeq) return;
      console.error('Failed to load action items:', e);
      if (!quiet) items = [];
      loadError = e.message || 'Unknown error';
    } finally {
      if (seq === loadSeq) loading = false;
    }
  }

  async function runBulkConfirm() {
    if (!bulkConfirmDate) return;
    bulkConfirming = true;
    try {
      const r = await api.confirmActionsBefore(bulkConfirmDate);
      addToast(
        r.updated
          ? `Confirmed ${r.updated} action${r.updated === 1 ? '' : 's'} across ${r.affected_meeting_count} meeting${r.affected_meeting_count === 1 ? '' : 's'}.`
          : 'Nothing to confirm — no proposed actions on or before that date.',
        'success',
      );
      bulkConfirmOpen = false;
      bulkConfirmDate = '';
      refreshReviewCount();
      await loadItems();
    } catch (e) {
      addToast(`Bulk confirm failed: ${e.message}`, 'error');
    } finally {
      bulkConfirming = false;
    }
  }

  onMount(() => { loadItems(); });

  // J and K move through the proposals and the actions
  function handleKeydown(e) {
    const step = { j: 1, k: -1 }[e.key];
    if (!step || !isShortcut(e)) return;
    const all = [...document.querySelectorAll('[data-review-item], [data-action-row]')];
    let at = all.indexOf(document.activeElement);
    if (at < 0) at = all.findIndex((el) => el.getAttribute('aria-pressed') === 'true') - step;
    all[Math.min(Math.max(at + step, 0), all.length - 1)]?.focus();
    e.preventDefault();
  }
</script>

<svelte:window onkeydown={handleKeydown} />

<div class="-mx-8 -my-9 h-[calc(100%+4.5rem)] flex flex-col">
<PageHeader title="Action items" bleed={false}>
  <select aria-label="Owner" bind:value={ownerFilter} class={select}>
    <option value="">All owners</option>
    {#each owners as owner}
      <option value={owner}>{owner}</option>
    {/each}
  </select>
  <select aria-label="Status" bind:value={statusFilter} class={select}>
    <option value="all">Open and completed</option>
    <option value="open">Open</option>
    <option value="done">Completed</option>
  </select>
</PageHeader>

<div class="flex-1 overflow-y-auto">
  {#if toReview.length}
    <div class="px-5 pt-[18px] pb-5">
      <ReviewList items={toReview} showMeeting limit={3} onUpdate={() => loadItems({ quiet: true })}>
        {#snippet actions()}
          {#if !bulkConfirmOpen}
            <button
              onclick={() => { bulkConfirmOpen = true; bulkConfirmDate = dateKey(new Date()); }}
              class="text-[0.8125rem] text-[var(--text-muted)] hover:text-[var(--text-primary)]"
            >
              Accept all from before a date…
            </button>
          {:else}
            <!-- For a backlog: accepts every proposal from older meetings at once -->
            <span class="flex items-center gap-2 flex-wrap text-[0.8125rem] font-normal text-[var(--text-secondary)]">
              <label for="confirm-before">From meetings on or before</label>
              <input id="confirm-before" type="date" bind:value={bulkConfirmDate} class={select} />
              <button
                onclick={runBulkConfirm}
                disabled={bulkConfirming || !bulkConfirmDate}
                class="h-[30px] px-2.5 rounded-lg font-medium bg-fill text-on-fill hover:bg-fill-hover disabled:opacity-40"
              >
                {bulkConfirming ? 'Accepting…' : 'Accept all'}
              </button>
              <button onclick={() => { bulkConfirmOpen = false; bulkConfirmDate = ''; }} disabled={bulkConfirming} class="hover:text-[var(--text-primary)]">Cancel</button>
            </span>
          {/if}
        {/snippet}
      </ReviewList>
    </div>
  {/if}

  {#if loading}
    <div class="space-y-3">
      {#each Array(5) as _}
        <Skeleton type="text" lines={2} />
      {/each}
    </div>
  {:else if loadError && items.length === 0}
    <LoadError what="the action items" message={loadError} onRetry={() => loadItems()} />
  {:else if groups.length === 0}
    <EmptyState
      title={items.length ? 'Nothing here' : 'No action items'}
      description={items.length
        ? 'Accept a proposal above, or choose another owner or status.'
        : 'Actions from your meetings appear here once you accept them.'}
    />
  {:else}
    <div class="flex-1">
      {#each groups as group (group.key)}
        {@const open = !isFolded(group.key)}
        <section>
          <h2>
            <button
              onclick={() => toggleGroup(group.key)}
              aria-expanded={open}
              class="group w-full flex items-center gap-2 h-[34px] px-5 bg-raised border-b border-[var(--border-soft)] text-[0.8125rem] font-medium
                     {group.key === 'overdue' ? 'text-[var(--warning-text)]' : 'text-[var(--text-secondary)]'}"
            >
              {group.label}
              <span class="font-normal text-[var(--text-muted)]">{group.items.length}</span>
              <Icon
                name="chevron"
                class="w-3.5 h-3.5 text-[var(--text-muted)] transition duration-150 {open ? 'rotate-90 opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100' : ''}"
              />
            </button>
          </h2>
          {#if open}
            <div>
              {#each group.items as item (item.action_item_id)}
                <ActionItemRow {item} onUpdate={() => loadItems({ quiet: true })} />
              {/each}
            </div>
          {/if}
        </section>
      {/each}
    </div>
  {/if}

  </div>
  <div class="shrink-0 flex flex-wrap gap-x-5 gap-y-2 px-5 py-3 bg-[var(--bg-primary)] border-t border-[var(--border-soft)] text-[0.8125rem] text-[var(--text-muted)]">
    <span class="flex items-center gap-1.5"><Key>J</Key><Key>K</Key>Move</span>
    <span class="flex items-center gap-1.5"><Key>A</Key>Accept</span>
    <span class="flex items-center gap-1.5"><Key>E</Key>Edit</span>
    <span class="flex items-center gap-1.5"><Key>X</Key>Reject</span>
    <span class="flex items-center gap-1.5"><Key>Space</Key>Done</span>
    <span class="flex items-center gap-1.5"><Key>↵</Key>Open the meeting</span>
  </div>
</div>
