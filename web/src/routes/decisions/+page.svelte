<script>
  import { onMount } from 'svelte';
  import { api } from '$lib/api.js';
  import { formatDay } from '$lib/format.js';
  import DecisionCard from '$lib/components/DecisionCard.svelte';
  import Skeleton from '$lib/components/Skeleton.svelte';
  import EmptyState from '$lib/components/EmptyState.svelte';
  import LoadError from '$lib/components/LoadError.svelte';

  let decisions = $state([]);
  let loading = $state(true);
  let loadError = $state('');
  let searchQuery = $state('');

  const shown = $derived.by(() => {
    const query = searchQuery.trim().toLowerCase();
    if (!query) return decisions;
    return decisions.filter((d) =>
      [d.description, d.made_by, d.meeting_title].some((text) => text?.toLowerCase().includes(query)));
  });

  // By meeting date: [["Dec 18, 2026", [decision, …]], …]
  const groups = $derived.by(() => {
    const byDay = new Map();
    for (const d of shown) {
      const day = formatDay(d.meeting_date || d.date) || 'Unknown date';
      if (!byDay.has(day)) byDay.set(day, []);
      byDay.get(day).push(d);
    }
    return [...byDay];
  });

  async function loadDecisions() {
    loading = true;
    loadError = '';
    try {
      decisions = await api.getAllDecisions();
    } catch (e) {
      console.error('Failed to load decisions:', e);
      loadError = e.message || 'Unknown error';
    } finally {
      loading = false;
    }
  }

  onMount(loadDecisions);
</script>

<div class="max-w-5xl mx-auto">
  <div class="flex items-center justify-between mb-6">
    <h1 class="text-2xl font-semibold text-[var(--text-primary)]">Decision Log</h1>

    <!-- Search -->
    <div class="relative w-64">
      <svg
        class="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-[var(--text-muted)]"
        fill="none" stroke="currentColor" viewBox="0 0 24 24"
      >
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z"/>
      </svg>
      <input
        bind:value={searchQuery}
        placeholder="Search decisions..."
        class="w-full pl-10 pr-4 py-1.5 bg-[var(--bg-surface)] border border-[var(--border-subtle)]
               rounded-lg text-sm text-[var(--text-primary)] placeholder-[var(--text-muted)]
               focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
      />
    </div>
  </div>

  {#if loading}
    <div class="space-y-4">
      {#each Array(4) as _}
        <Skeleton type="card" />
      {/each}
    </div>
  {:else if loadError}
    <LoadError what="the decisions" message={loadError} onRetry={loadDecisions} />
  {:else if decisions.length === 0}
    <EmptyState
      title="No decisions yet"
      description="Decisions from your meetings will appear here."
    />
  {:else}
    {#if !shown.length}
      <p class="py-8 text-sm text-center text-[var(--text-muted)]">No decision matches “{searchQuery.trim()}”.</p>
    {/if}
    {#each groups as [date, items] (date)}
      <div class="mb-8">
        <h2 class="text-sm font-medium text-[var(--text-muted)] mb-3">{date}</h2>
        <div class="space-y-3">
          {#each items as decision (decision.decision_id)}
            <DecisionCard {decision} />
          {/each}
        </div>
      </div>
    {/each}
  {/if}
</div>
