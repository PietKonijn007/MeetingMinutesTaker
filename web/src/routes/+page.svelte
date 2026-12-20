<script>
  import { onMount, tick, untrack } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/stores';
  import { api } from '$lib/api.js';
  import { dateKey, toMeeting } from '$lib/meetings.js';
  import { addToast } from '$lib/stores/toasts.js';
  import CalendarMonth from '$lib/components/CalendarMonth.svelte';
  import ConfirmModal from '$lib/components/ConfirmModal.svelte';
  import DayMeetingList from '$lib/components/DayMeetingList.svelte';
  import EmptyState from '$lib/components/EmptyState.svelte';
  import MeetingDetail from '$lib/components/MeetingDetail.svelte';
  import MeetingList from '$lib/components/MeetingList.svelte';
  import MeetingTypeBadge from '$lib/components/MeetingTypeBadge.svelte';
  import Skeleton from '$lib/components/Skeleton.svelte';
  import UploadModal from '$lib/components/UploadModal.svelte';

  // How meetings are shown on the left: 'list' (all, newest first) or 'calendar'
  const VIEW_KEY = 'mm_meetings_view';
  let view = $state(savedView());

  function savedView() {
    try {
      return localStorage.getItem(VIEW_KEY) === 'calendar' ? 'calendar' : 'list';
    } catch {
      return 'list';
    }
  }

  let selectedMeetingId = $state(null);
  // Narrow windows show the list or the meeting, not both. Only opening a
  // meeting switches; one that is preselected doesn't hide the list.
  let detailOpen = $state(false);
  let leftPanel = $state(null);

  // List
  const LIST_PAGE = 50;
  let meetings = $state([]);
  let total = $state(0);
  let loadingOlder = $state(false);

  // Calendar
  let currentYear = $state(new Date().getFullYear());
  let currentMonth = $state(new Date().getMonth()); // 0-based
  let selectedDate = $state(dateKey(new Date()));
  let meetingsForMonth = $state([]);

  // Either view
  let loading = $state(true);
  let loadError = $state('');
  let pendingDelete = $state(null); // meeting to confirm deleting
  let deleteOpen = $state(false);

  // Upload modal
  let showUploadModal = $state(false);
  let uploadToastMsg = $state('');

  // Search state
  let searchQuery = $state('');
  let searchResults = $state([]);
  let searchTotal = $state(0);
  let loadingMore = $state(false);
  let isSearching = $state(false);
  let searchActive = $state(false);
  let searchTimer = null;
  let searchError = $state('');
  let searchSeq = 0; // ignore answers to older queries
  let searchedFor = ''; // last ?q= this page searched for

  const SEARCH_PAGE = 50;

  // The address holds the search, so the search box at the top, refresh and
  // the back button all lead here.
  $effect(() => {
    const q = $page.url.searchParams.get('q') ?? '';
    if (q === searchedFor) return;
    searchedFor = q;
    untrack(() => {
      searchQuery = q;
      handleSearch();
    });
  });

  function putSearchInAddress() {
    const q = searchQuery.trim();
    if (q === searchedFor) return;
    searchedFor = q;
    goto(q ? `/?q=${encodeURIComponent(q)}` : '/', {
      keepFocus: true, noScroll: true, replaceState: true,
    });
  }

  // Derived: group meetings by date string
  const meetingsByDate = $derived(groupByDate(meetingsForMonth));

  // Derived: meetings for the selected day
  const meetingsForDay = $derived(meetingsByDate[selectedDate] || []);

  function groupByDate(meetings) {
    const map = {};
    for (const m of meetings) {
      const d = m.date;
      if (!d) continue;
      // Normalize date: take first 10 chars (YYYY-MM-DD)
      const key = d.substring(0, 10);
      if (!map[key]) map[key] = [];
      map[key].push(m);
    }
    return map;
  }

  function load() {
    return view === 'list' ? loadList() : loadMonth();
  }

  async function loadList() {
    loading = meetings.length === 0;
    loadError = '';
    try {
      const data = await api.getMeetings({ limit: LIST_PAGE });
      meetings = data.items.map(toMeeting);
      total = data.total;
      selectedMeetingId ??= meetings[0]?.id ?? null;
    } catch (e) {
      loadError = e.message || 'Unknown error';
    } finally {
      loading = false;
    }
  }

  async function loadOlder() {
    if (loadingOlder || meetings.length >= total) return;
    loadingOlder = true;
    try {
      const data = await api.getMeetings({ limit: LIST_PAGE, offset: meetings.length });
      // A meeting added meanwhile moves the rest down one place.
      const known = new Set(meetings.map(m => m.id));
      meetings = [...meetings, ...data.items.map(toMeeting).filter(m => !known.has(m.id))];
      total = data.total;
    } catch (e) {
      addToast(`Failed to load more meetings: ${e.message}`, 'error');
    } finally {
      loadingOlder = false;
    }
  }

  async function loadMonth() {
    loading = true;
    loadError = '';
    // Match the 42-cell grid in CalendarMonth so trailing/leading days of
    // adjacent months also have their meetings available.
    const firstOfMonth = new Date(currentYear, currentMonth, 1);
    const startDow = firstOfMonth.getDay();
    const firstVisible = new Date(currentYear, currentMonth, 1 - startDow);
    const dayAfterLast = new Date(currentYear, currentMonth, 1 - startDow + 42);
    const after = dateKey(firstVisible);
    const before = dateKey(dayAfterLast); // means midnight, so the last day is included

    try {
      const data = await api.getMeetings({ after, before, limit: '500' });
      meetingsForMonth = data.items.map(toMeeting);
      selectedMeetingId ??= meetingsByDate[selectedDate]?.[0]?.id ?? null;
    } catch (e) {
      meetingsForMonth = [];
      loadError = e.message || 'Unknown error';
    } finally {
      loading = false;
    }
  }

  function setView(next) {
    if (next === view) return;
    view = next;
    try { localStorage.setItem(VIEW_KEY, next); } catch {}
    if (next === 'calendar') {
      // Open the calendar where the selected meeting is, not on an empty today.
      const date = [...meetings, ...searchResults].find(m => m.id === selectedMeetingId)?.date;
      if (date) {
        selectedDate = date.slice(0, 10);
        currentYear = Number(date.slice(0, 4));
        currentMonth = Number(date.slice(5, 7)) - 1;
      }
    }
    load();
  }

  function handleSelectDate(date) {
    selectedDate = date;
    selectedMeetingId = meetingsByDate[date]?.[0]?.id ?? null;
  }

  function openMeeting(id) {
    selectedMeetingId = id;
    detailOpen = true;
  }

  async function closeDetail() {
    detailOpen = false;
    await tick();
    rows().find(r => r.dataset.meetingRow === selectedMeetingId)?.focus();
  }

  // -- keyboard: J/K or the arrow keys move between rows, Enter opens one ---

  function rows() {
    return [...(leftPanel?.querySelectorAll('[data-meeting-row]') ?? [])];
  }

  function moveToRow(step) {
    const all = rows();
    let at = all.indexOf(document.activeElement);
    if (at < 0) at = all.findIndex(r => r.dataset.meetingRow === selectedMeetingId);
    all[Math.min(Math.max(at + step, 0), all.length - 1)]?.focus();
  }

  function handleKeydown(e) {
    if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.target.closest?.('input, textarea, select, [contenteditable], [aria-modal="true"]')) return;
    if (document.querySelector('[aria-modal="true"]')) return;
    const onRow = !!document.activeElement?.dataset?.meetingRow;
    if (e.key === 'j' || (e.key === 'ArrowDown' && onRow)) moveToRow(1);
    else if (e.key === 'k' || (e.key === 'ArrowUp' && onRow)) moveToRow(-1);
    else if (e.key === 'Escape' && detailOpen) closeDetail();
    else return;
    e.preventDefault();
  }

  // -- keep the lists right after a change ----------------------------------

  function handleMeetingChanged(change) {
    const patch = (list) => list.map(m => (m.id === change.id ? { ...m, ...change } : m));
    meetings = patch(meetings);
    meetingsForMonth = patch(meetingsForMonth);
    searchResults = patch(searchResults);
  }

  function handleMeetingDeleted(id) {
    const without = (list) => list.filter(m => m.id !== id);
    if (meetings.some(m => m.id === id)) total--;
    if (searchResults.some(m => m.id === id)) searchTotal--;
    meetings = without(meetings);
    meetingsForMonth = without(meetingsForMonth);
    searchResults = without(searchResults);
    if (selectedMeetingId === id) {
      selectedMeetingId = null;
      detailOpen = false;
    }
  }

  function requestDelete(meeting) {
    pendingDelete = meeting;
    deleteOpen = true;
  }

  async function confirmDelete() {
    const { id } = pendingDelete;
    try {
      await api.deleteMeeting(id);
      handleMeetingDeleted(id);
      addToast('Meeting deleted', 'success');
    } catch (e) {
      addToast(`Failed to delete meeting: ${e.message}`, 'error');
    }
  }

  function handleUploadClick() {
    showUploadModal = true;
  }

  function handleUploadClose() {
    showUploadModal = false;
  }

  function handleUploaded(meetingId) {
    showUploadModal = false;
    uploadToastMsg = 'Transcript uploaded! Processing...';
    // Reload to show the new meeting once pipeline finishes
    load();
    // Clear toast after a few seconds
    setTimeout(() => { uploadToastMsg = ''; }, 4000);
  }

  function handlePrevMonth() {
    if (currentMonth === 0) {
      currentYear--;
      currentMonth = 11;
    } else {
      currentMonth--;
    }
    loadMonth();
  }

  function handleNextMonth() {
    if (currentMonth === 11) {
      currentYear++;
      currentMonth = 0;
    } else {
      currentMonth++;
    }
    loadMonth();
  }

  // Search functions
  function fetchResults(offset) {
    return api.search({ q: searchedFor, limit: SEARCH_PAGE, offset }).then((data) => ({
      total: data.total,
      items: (data.items || []).map(r => ({
        id: r.meeting_id,
        title: r.title,
        date: r.date,
        type: r.meeting_type,
        snippet: r.snippet || '',
      })),
    }));
  }

  async function loadMoreResults() {
    loadingMore = true;
    const seq = searchSeq;
    try {
      const { items } = await fetchResults(searchResults.length);
      if (seq === searchSeq) searchResults = [...searchResults, ...items];
    } catch (e) {
      if (seq === searchSeq) searchError = e.message || 'Unknown error';
    } finally {
      loadingMore = false;
    }
  }

  async function handleSearch() {
    if (!searchQuery.trim()) {
      searchSeq++;
      isSearching = false;
      searchError = '';
      searchActive = false;
      searchResults = [];
      return;
    }
    isSearching = true;
    searchActive = true;
    detailOpen = false; // in a narrow window the results would stay hidden
    searchError = '';
    const seq = ++searchSeq;
    try {
      const { items, total } = await fetchResults(0);
      if (seq !== searchSeq) return;
      searchResults = items;
      searchTotal = total;
    } catch (e) {
      if (seq !== searchSeq) return;
      searchResults = [];
      searchError = e.message || 'Unknown error';
    } finally {
      if (seq === searchSeq) isSearching = false;
    }
  }

  // The server marks matches with <b>…</b>. Split instead of rendering HTML:
  // the text around it comes from transcripts and documents.
  function snippetParts(snippet) {
    return snippet.split(/(<b>.*?<\/b>)/s).filter(Boolean).map((part) => {
      const match = part.match(/^<b>(.*)<\/b>$/s);
      return match ? { text: match[1], hit: true } : { text: part, hit: false };
    });
  }

  function clearSearch() {
    searchSeq++;
    isSearching = false;
    searchError = '';
    searchQuery = '';
    searchActive = false;
    searchResults = [];
    if (searchTimer) clearTimeout(searchTimer);
    putSearchInAddress();
  }

  function onSearchInput() {
    if (searchTimer) clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      putSearchInAddress();
      handleSearch();
    }, 300);
  }

  function formatSearchDate(dateStr) {
    if (!dateStr) return '';
    const d = new Date(dateStr.length === 10 ? dateStr + 'T12:00:00' : dateStr);
    if (isNaN(d.getTime())) return dateStr;
    return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
  }

  onMount(load);
</script>

<svelte:window onkeydown={handleKeydown} />

<div class="flex h-[calc(100%+3rem)] -m-6">
  <!-- Left panel: search and view on top, meetings below -->
  <div
    bind:this={leftPanel}
    class="{detailOpen ? 'hidden lg:flex' : 'flex'} flex-col w-full lg:w-80 xl:w-96 shrink-0
           border-r border-[var(--border-subtle)] bg-[var(--bg-surface)]"
  >
    <div class="shrink-0 px-4 pt-4 pb-3 space-y-3 border-b border-[var(--border-subtle)]">
      <div class="relative">
        <svg class="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-[var(--text-muted)]" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z"/>
        </svg>
        <input
          bind:value={searchQuery}
          oninput={onSearchInput}
          placeholder="Filter meetings..."
          class="w-full pl-10 pr-8 py-2 bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg text-sm text-[var(--text-primary)] placeholder-[var(--text-muted)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
        />
        {#if searchQuery}
          <button onclick={clearSearch} aria-label="Clear search" class="absolute right-2 top-1/2 -translate-y-1/2 text-[var(--text-muted)] hover:text-[var(--text-primary)]">
            <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"/>
            </svg>
          </button>
        {/if}
      </div>
      <div class="flex items-center justify-between">
        <div role="group" aria-label="Show meetings as" class="inline-flex rounded-lg border border-[var(--border-subtle)] overflow-hidden text-xs font-medium">
          {#each [['list', 'List'], ['calendar', 'Calendar']] as [key, label]}
            <button
              onclick={() => setView(key)}
              aria-pressed={view === key}
              class="px-3 py-1.5 transition-colors {view === key
                ? 'bg-accent/10 text-[var(--accent)]'
                : 'text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)]'}"
            >{label}</button>
          {/each}
        </div>
        <button
          onclick={handleUploadClick}
          class="inline-flex items-center gap-1 px-2 py-1.5 rounded-md text-xs text-[var(--text-secondary)] hover:text-[var(--accent)] hover:bg-[var(--bg-surface-hover)] transition-colors"
          title="Add a meeting from a transcript file"
        >
          <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4"/>
          </svg>
          Upload transcript
        </button>
      </div>
    </div>

    <div class="flex-1 overflow-y-auto">
      {#if view === 'calendar'}
        <div class="border-b border-[var(--border-subtle)]">
          <CalendarMonth
            year={currentYear}
            month={currentMonth}
            {meetingsByDate}
            {selectedDate}
            onSelectDate={handleSelectDate}
            onPrevMonth={handlePrevMonth}
            onNextMonth={handleNextMonth}
          />
        </div>
      {/if}

      {#if searchActive}
        <!-- Search results -->
        <div class="px-4 py-2">
          <div class="flex items-center justify-between mb-2">
            <span class="text-xs text-[var(--text-muted)] uppercase tracking-wide">
              Search Results{isSearching || searchError ? '' : ` (${searchTotal})`}
            </span>
            <button onclick={clearSearch} class="text-xs text-[var(--accent)] hover:underline">Clear</button>
          </div>
          {#if isSearching}
            <p class="text-sm text-[var(--text-muted)] py-4 text-center">Searching...</p>
          {:else if searchError}
            <p class="text-sm text-[var(--danger-text)] py-4 text-center" role="alert">Search failed: {searchError}</p>
          {:else if searchResults.length === 0}
            <p class="text-sm text-[var(--text-muted)] py-4 text-center">No results found</p>
          {:else}
            <div class="space-y-2">
              {#each searchResults as result (result.id)}
                <button
                  onclick={() => openMeeting(result.id)}
                  data-meeting-row={result.id}
                  class="w-full text-left p-3 rounded-lg border transition-colors duration-150
                         {selectedMeetingId === result.id
                             ? 'border-[var(--accent)] bg-accent/5'
                             : 'border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:bg-[var(--bg-surface-hover)]'}"
                >
                  <div class="text-sm font-medium text-[var(--text-primary)] truncate">{result.title || 'Untitled'}</div>
                  <div class="flex items-center gap-2 mt-1">
                    <MeetingTypeBadge type={result.type} />
                    <span class="text-xs text-[var(--text-muted)]">{formatSearchDate(result.date)}</span>
                  </div>
                  {#if result.snippet}
                    <p class="text-xs text-[var(--text-secondary)] mt-1 line-clamp-2">{#each snippetParts(result.snippet) as part}{#if part.hit}<mark class="bg-transparent font-semibold text-[var(--text-primary)]">{part.text}</mark>{:else}{part.text}{/if}{/each}</p>
                  {/if}
                </button>
              {/each}
            </div>
            {#if searchResults.length < searchTotal}
              <button
                onclick={loadMoreResults}
                disabled={loadingMore}
                class="w-full mt-3 py-2 text-sm text-[var(--accent)] hover:underline disabled:opacity-50"
              >
                {loadingMore ? 'Loading…' : `Show more (${searchResults.length} of ${searchTotal})`}
              </button>
            {/if}
          {/if}
        </div>
      {:else if loadError}
        <p class="px-4 py-8 text-sm text-[var(--danger-text)] text-center" role="alert">Couldn't load your meetings: {loadError}</p>
      {:else if loading}
        <div class="p-4 space-y-3">
          <Skeleton type="text" lines={3} />
          <Skeleton type="card" />
        </div>
      {:else if view === 'calendar'}
        <DayMeetingList
          date={selectedDate}
          meetings={meetingsForDay}
          {selectedMeetingId}
          onSelectMeeting={openMeeting}
          onDelete={requestDelete}
        />
      {:else if meetings.length === 0}
        <EmptyState
          title="No meetings yet"
          description="Press Record at the top when your next meeting starts, or add one from a transcript."
          ctaLabel="Upload transcript"
          onCta={handleUploadClick}
        />
      {:else}
        <MeetingList
          {meetings}
          {total}
          loadingMore={loadingOlder}
          {selectedMeetingId}
          onSelectMeeting={openMeeting}
          onDelete={requestDelete}
          onLoadMore={loadOlder}
        />
      {/if}
    </div>
  </div>

  <!-- Right panel: Meeting detail -->
  <div class="{detailOpen ? 'block' : 'hidden lg:block'} flex-1 min-w-0 overflow-y-auto">
    {#if selectedMeetingId}
      <button
        onclick={closeDetail}
        class="lg:hidden inline-flex items-center gap-1.5 px-6 pt-4 text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
      >
        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" aria-hidden="true">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7"/>
        </svg>
        All meetings
      </button>
      <MeetingDetail
        meetingId={selectedMeetingId}
        onDelete={handleMeetingDeleted}
        onChange={handleMeetingChanged}
      />
    {:else}
      <div class="flex flex-col items-center justify-center h-full text-[var(--text-muted)]">
        <svg class="w-12 h-12 mb-3 opacity-30" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2"/>
        </svg>
        <p class="text-sm">Select a meeting to view details</p>
      </div>
    {/if}
  </div>
</div>

<UploadModal
  bind:open={showUploadModal}
  date={view === 'calendar' ? selectedDate : dateKey(new Date())}
  onClose={handleUploadClose}
  onUploaded={handleUploaded}
/>

<ConfirmModal
  bind:open={deleteOpen}
  title="Delete Meeting"
  message={`This will permanently delete "${pendingDelete?.title || 'Untitled Meeting'}" and all associated data. This action cannot be undone.`}
  confirmLabel="Delete"
  danger={true}
  onConfirm={confirmDelete}
/>

{#if uploadToastMsg}
  <div class="fixed bottom-4 right-4 z-40 px-4 py-2 rounded-lg bg-[var(--accent)] text-on-accent text-sm shadow-lg">
    {uploadToastMsg}
  </div>
{/if}
