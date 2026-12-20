<script>
  import PageHeader from '$lib/components/PageHeader.svelte';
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

<PageHeader title="Decisions">
  <label class="relative w-56">
    <span class="sr-only">Search decisions</span>
    <svg class="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-[var(--text-muted)]" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
      <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z"/>
    </svg>
    <input
      bind:value={searchQuery}
      placeholder="Search decisions"
      class="w-full h-[30px] pl-8 pr-3 bg-[var(--bg-primary)] border border-[var(--border-subtle)]
             rounded-lg text-[0.8125rem] text-[var(--text-primary)] placeholder-[var(--text-muted)]
             focus:outline-none focus:ring-2 focus:ring-[var(--ring)]"
    />
  </label>
</PageHeader>

<div class="max-w-[1060px] mx-auto">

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
        <h2 class="text-sm font-semibold text-[var(--text-primary)] pb-1.5">{date}</h2>
        <div>
          {#each items as decision (decision.decision_id)}
            <DecisionCard {decision} />
          {/each}
        </div>
      </div>
    {/each}
  {/if}
</div>
