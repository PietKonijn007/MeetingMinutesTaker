<script>
  import { groupByDue, isClosed } from '$lib/actions.js';
  import { api } from '$lib/api.js';
  import ActionItemRow from '$lib/components/ActionItemRow.svelte';
  import Skeleton from '$lib/components/Skeleton.svelte';
  import EmptyState from '$lib/components/EmptyState.svelte';
  import LoadError from '$lib/components/LoadError.svelte';
  import { addToast } from '$lib/stores/toasts.js';
  import { untrack } from 'svelte';

  let items = $state([]);
  let loading = $state(true);
  let loadError = $state('');
  let ownerFilter = $state('');
  let statusFilter = $state('all');
  // Review-state filter chip. The default — "confirmed" — keeps the global
  // tracker clean: extracted-but-unreviewed proposals live on the per-meeting
  // Actions tab until the user blesses them. Switch to "proposed" to triage
  // the backlog, or "all" to see everything.
  let proposalFilter = $state('confirmed');

  // Admin-only one-time sweep — confirm every still-proposed item from
  // meetings on or before a chosen date. Surfaces the post-migration
  // backlog clear without forcing the user to walk every old meeting.
  let bulkConfirmOpen = $state(false);
  let bulkConfirmDate = $state('');
  let bulkConfirming = $state(false);

  const owners = $derived([...new Set(items.map((i) => i.owner).filter(Boolean))].sort());

  const shown = $derived(ownerFilter ? items.filter((i) => i.owner === ownerFilter) : items);
  const isDropped = (i) => i.proposal_state === 'rejected' || i.status === 'cancelled';
  const groups = $derived([
    ...groupByDue(shown.filter((i) => !isClosed(i) && !isDropped(i))),
    { key: 'done', label: 'Completed', items: shown.filter((i) => i.status === 'done' && !isDropped(i)) },
    { key: 'dropped', label: 'Rejected or cancelled', items: shown.filter(isDropped) },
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
      const params = {};
      if (statusFilter !== 'all') params.status = statusFilter;
      // Always send proposal_state explicitly so the server isn't quietly
      // applying its own default — keeps the chip honest.
      params.proposal_state = proposalFilter;
      const loaded = await api.getAllActionItems(params);
      if (seq !== loadSeq) return; // another filter was chosen meanwhile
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
      await loadItems();
    } catch (e) {
      addToast(`Bulk confirm failed: ${e.message}`, 'error');
    } finally {
      bulkConfirming = false;
    }
  }

  $effect(() => {
    // Load at the start and when a filter that the server applies changes
    statusFilter;
    proposalFilter;
    untrack(loadItems);
  });
</script>

<div class="max-w-5xl mx-auto">
  <div class="flex items-center justify-between mb-6 flex-wrap gap-3">
    <h1 class="text-2xl font-semibold text-[var(--text-primary)]">Action Items</h1>

    <div class="flex items-center gap-3 flex-wrap">
      <!-- Review-state chip group: Confirmed | Proposed | All -->
      <div class="inline-flex rounded-lg border border-[var(--border-subtle)] overflow-hidden text-sm">
        {#each [['confirmed', 'Confirmed'], ['proposed', 'Proposed'], ['all', 'All']] as [val, label]}
          <button
            onclick={() => proposalFilter = val}
            class="px-3 py-1.5 transition-colors
                   {proposalFilter === val
                     ? 'bg-[var(--accent)] text-on-accent'
                     : 'bg-[var(--bg-surface)] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)]'}"
          >
            {label}
          </button>
        {/each}
      </div>

      <!-- Owner filter -->
      <select
        bind:value={ownerFilter}
        class="px-3 py-1.5 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
               focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
      >
        <option value="">All owners</option>
        {#each owners as owner}
          <option value={owner}>{owner}</option>
        {/each}
      </select>

      <!-- Status filter -->
      <select
        bind:value={statusFilter}
        class="px-3 py-1.5 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)]
               focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
      >
        <option value="all">All status</option>
        <option value="open">Open</option>
        <option value="done">Completed</option>
      </select>
    </div>
  </div>

  <!-- Backlog-clear admin: confirm every still-proposed action from before a
       chosen date. Compact one-liner that opens an inline date picker; only
       useful right after the proposal-state migration brought historical
       meetings into the review queue. -->
  <div class="mb-4">
    {#if !bulkConfirmOpen}
      <button
        onclick={() => { bulkConfirmOpen = true; bulkConfirmDate = new Date().toISOString().slice(0, 10); }}
        class="text-xs text-[var(--text-muted)] hover:text-[var(--accent)] hover:underline"
      >
        Confirm all proposals from before a date…
      </button>
    {:else}
      <div class="p-3 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] flex items-center gap-2 flex-wrap">
        <span class="text-sm text-[var(--text-secondary)]">Confirm every still-proposed action from meetings on or before</span>
        <input
          type="date"
          bind:value={bulkConfirmDate}
          class="text-sm px-2 py-1 rounded border border-[var(--border-subtle)] bg-[var(--bg-primary)] text-[var(--text-primary)]"
        />
        <button
          onclick={runBulkConfirm}
          disabled={bulkConfirming || !bulkConfirmDate}
          class="text-xs px-3 py-1.5 rounded bg-[var(--accent)] text-on-accent hover:opacity-90 disabled:opacity-40"
        >
          {bulkConfirming ? 'Confirming…' : 'Confirm all'}
        </button>
        <button
          onclick={() => { bulkConfirmOpen = false; bulkConfirmDate = ''; }}
          disabled={bulkConfirming}
          class="text-xs px-2 py-1 rounded border border-[var(--border-subtle)] hover:bg-[var(--bg-surface-hover)]"
        >
          Cancel
        </button>
      </div>
    {/if}
  </div>

  {#if loading}
    <div class="space-y-3">
      {#each Array(5) as _}
        <Skeleton type="text" lines={2} />
      {/each}
    </div>
  {:else if loadError && items.length === 0}
    <LoadError what="the action items" message={loadError} onRetry={() => loadItems()} />
  {:else if shown.length === 0}
    <EmptyState
      title={proposalFilter === 'proposed' ? 'No proposals to review' : 'No action items'}
      description={proposalFilter === 'proposed'
        ? 'Open a meeting to triage its proposed actions, or switch the filter to Confirmed.'
        : 'Action items from your meetings will appear here once you confirm them.'}
    />
  {:else}
    <div class="space-y-6">
      {#each groups as group (group.key)}
        {@const open = !isFolded(group.key)}
        <section>
          <h2>
            <button
              onclick={() => toggleGroup(group.key)}
              aria-expanded={open}
              class="w-full flex items-center gap-2 pb-2 mb-1 border-b border-[var(--border-subtle)] text-sm font-semibold
                     {group.key === 'overdue' ? 'text-[var(--warning-text)]' : 'text-[var(--text-primary)]'}"
            >
              <svg
                class="w-4 h-4 text-[var(--text-muted)] transition-transform duration-150 {open ? 'rotate-90' : ''}"
                fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true"
              >
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7"/>
              </svg>
              {group.label}
              <span class="text-xs font-normal text-[var(--text-muted)]">{group.items.length}</span>
            </button>
          </h2>
          {#if open}
            <div class="space-y-1">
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
