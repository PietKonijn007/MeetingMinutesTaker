<script>
  import { onMount, tick, untrack } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/stores';
  import { api } from '$lib/api.js';
  import { formatDay } from '$lib/format.js';
  import { dateKey, toMeeting } from '$lib/meetings.js';
  import { addToast, toastDeleted } from '$lib/stores/toasts.js';
  import CalendarMonth from '$lib/components/CalendarMonth.svelte';
  import ConfirmModal from '$lib/components/ConfirmModal.svelte';
  import DayMeetingList from '$lib/components/DayMeetingList.svelte';
  import EmptyState from '$lib/components/EmptyState.svelte';
  import MeetingDetail from '$lib/components/MeetingDetail.svelte';
  import MeetingList from '$lib/components/MeetingList.svelte';
  import MeetingTypeBadge from '$lib/components/MeetingTypeBadge.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Key from '$lib/components/Key.svelte';
  import ResizeHandle from '$lib/components/ResizeHandle.svelte';
  import { paneWidths } from '$lib/stores/panes.js';
  import Skeleton from '$lib/components/Skeleton.svelte';
  import UploadModal from '$lib/components/UploadModal.svelte';

  // How meetings are shown on the left: 'list' (all, newest first) or 'calendar'
  const VIEW_KEY = 'mm_meetings_view';
  let view = $state(savedView());

  function savedView() {
    if ($page.url.searchParams.has('day')) return 'calendar';
    try {
      return localStorage.getItem(VIEW_KEY) === 'calendar' ? 'calendar' : 'list';
    } catch {
      return 'list';
    }
  }

  // The address holds the open meeting, the day in the calendar and the search,
  // so refresh, Back, Forward and bookmarks lead to the same view. The open tab
  // is in it too; MeetingDetail takes care of that.
  const inAddress = (name) => $page.url.searchParams.get(name) ?? '';
  const query = $derived(inAddress('q').trim());
  const openedId = $derived(inAddress('meeting') || null);
  const dayInAddress = $derived(/^\d{4}-\d{2}-\d{2}$/.test(inAddress('day')) ? inAddress('day') : '');

  /** Change parts of the address; an empty value removes one. */
  function go(changes, { replaceState = false } = {}) {
    const params = new URLSearchParams($page.url.searchParams);
    for (const [name, value] of Object.entries(changes)) {
      if (value) params.set(name, value);
      else params.delete(name);
    }
    const search = params.toString();
    return goto(search ? `/?${search}` : '/', { keepFocus: true, noScroll: true, replaceState });
  }

  // Shown while no meeting is opened: the latest one, or the first of the day.
  let preselectedId = $state(null);
  const selectedMeetingId = $derived(openedId ?? preselectedId);
  // Narrow windows show the list or the meeting, not both. Only opening a
  // meeting switches, and a new search switches back to its results.
  let resultsFirst = $state(false);
  const detailOpen = $derived(!!openedId && !resultsFirst);
  let leftPanel = $state(null);
  let splitEl = $state(null);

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

  // Search, typed in the box in the sidebar
  let searchResults = $state([]);
  let searchTotal = $state(0);
  let loadingMore = $state(false);
  let isSearching = $state(false);
  let searchError = $state('');
  let searchSeq = 0; // ignore answers to older queries

  const SEARCH_PAGE = 50;

  let started = false;
  $effect(() => {
    query;
    untrack(() => {
      resultsFirst = started && !!query;
      started = true;
      handleSearch();
    });
  });

  $effect(() => {
    const day = dayInAddress;
    untrack(() => {
      if (day && view === 'list') {
        view = 'calendar'; // Back to a day
        showDay(day);
        load();
      } else if (view === 'calendar') {
        showDay(day || dateKey(new Date()));
      }
    });
  });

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
      preselectedId ??= meetings[0]?.id ?? null;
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
      preselectedId ??= meetingsByDate[selectedDate]?.[0]?.id ?? null;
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
      if (date) showDay(date.slice(0, 10));
    }
    go({ day: next === 'calendar' ? selectedDate : '' }, { replaceState: true });
    load();
  }

  /** Select a day in the calendar, and go to its month. */
  function showDay(day) {
    if (day === selectedDate) return;
    selectedDate = day;
    const [year, month] = [Number(day.slice(0, 4)), Number(day.slice(5, 7)) - 1];
    const otherMonth = year !== currentYear || month !== currentMonth;
    currentYear = year;
    currentMonth = month;
    preselectedId = meetingsByDate[day]?.[0]?.id ?? null;
    if (otherMonth && view === 'calendar' && !loading) loadMonth();
  }

  function handleSelectDate(date) {
    showDay(date);
    go({ day: date, meeting: '', tab: '' });
  }

  function openMeeting(id) {
    resultsFirst = false;
    if (id !== openedId) go({ meeting: id, tab: '' });
  }

  async function closeDetail() {
    const id = selectedMeetingId;
    await go({ meeting: '', tab: '' });
    await tick();
    rows().find(r => r.dataset.meetingRow === id)?.focus();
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
    if (preselectedId === id) preselectedId = null;
    if (openedId === id) {
      preselectedId = null;
      go({ meeting: '', tab: '' }, { replaceState: true });
    }
  }

  function requestDelete(meeting) {
    pendingDelete = meeting;
    deleteOpen = true;
  }

  async function confirmDelete() {
    const { id } = pendingDelete;
    try {
      const result = await api.deleteMeeting(id);
      handleMeetingDeleted(id);
      toastDeleted(result);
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
    return api.search({ q: query, limit: SEARCH_PAGE, offset }).then((data) => ({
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
    searchError = '';
    if (!query) {
      searchSeq++;
      isSearching = false;
      searchResults = [];
      return;
    }
    isSearching = true;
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
    go({ q: '' }, { replaceState: true });
  }

  onMount(load);
</script>

<svelte:window onkeydown={handleKeydown} />

<div bind:this={splitEl} class="flex h-[calc(100%+4.5rem)] -mx-8 -my-9">
  <!-- Left panel: search and view on top, meetings below. Its width, once
       dragged, is kept; until then it follows the window. -->
  <div
    bind:this={leftPanel}
    style={$paneWidths.list ? `--list-w: ${$paneWidths.list}px` : undefined}
    class="{detailOpen ? 'hidden lg:flex' : 'flex'} relative flex-col w-full lg:w-[var(--list-w,308px)] min-[1400px]:w-[var(--list-w,376px)] shrink-0
           border-r border-[var(--border-soft)]"
  >
    <ResizeHandle
      class="hidden lg:block -right-[5px]"
      label="Resize meeting list"
      width={() => leftPanel?.offsetWidth ?? 376}
      min={240}
      max={() => Math.min(720, (splitEl?.offsetWidth ?? 1200) - 480)}
      onresize={(w) => paneWidths.set('list', w)}
      onreset={() => paneWidths.reset('list')}
    />
    <div class="shrink-0 flex items-center gap-1 h-12 pl-3.5 pr-2 border-b border-[var(--border-soft)]">
      <h1 class="flex-1 text-sm font-semibold text-[var(--text-primary)]">Meetings</h1>
      <button
        onclick={() => setView(view === 'calendar' ? 'list' : 'calendar')}
        aria-pressed={view === 'calendar'}
        aria-label="Calendar"
        title={view === 'calendar' ? 'Show the list' : 'Show a calendar'}
        class="p-2 rounded-lg transition-colors hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)]
               {view === 'calendar' ? 'bg-[var(--bg-surface-hover)] text-[var(--text-primary)]' : 'text-[var(--text-secondary)]'}"
      >
        <Icon name="calendar" class="w-[15px] h-[15px]" />
      </button>
      <button
        onclick={handleUploadClick}
        aria-label="Upload transcript"
        title="Add a meeting from a transcript file"
        class="p-2 rounded-lg text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)] transition-colors"
      >
        <Icon name="plus" class="w-[15px] h-[15px]" />
      </button>
    </div>

    <div class="flex-1 overflow-y-auto">
      {#if view === 'calendar'}
        <div class="border-b border-[var(--border-soft)]">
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

      {#if query}
        <!-- Search results -->
        <div>
          <div class="sticky top-0 z-10 flex items-center justify-between h-[30px] px-3.5 bg-raised">
            <span class="text-[0.8125rem] font-medium text-[var(--text-muted)]">
              Search results{isSearching || searchError ? '' : ` (${searchTotal})`}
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
            <div>
              {#each searchResults as result (result.id)}
                <button
                  onclick={() => openMeeting(result.id)}
                  data-meeting-row={result.id}
                  class="w-full text-left py-2.5 px-3.5 border-b border-[var(--border-soft)] transition-colors duration-100 hover:bg-[var(--bg-surface-hover)] focus-visible:-outline-offset-2
                         {selectedMeetingId === result.id ? 'bg-[var(--bg-surface-hover)] shadow-[inset_0_0_0_1px_var(--ring)]' : ''}"
                >
                  <div class="text-sm font-medium text-[var(--text-primary)] truncate">{result.title || 'Untitled'}</div>
                  <div class="flex items-center justify-between gap-2 mt-0.5 text-[0.8125rem] text-[var(--text-muted)]">
                    <MeetingTypeBadge type={result.type} />
                    <span class="shrink-0">{formatDay(result.date)}</span>
                  </div>
                  {#if result.snippet}
                    <p class="text-[0.8125rem] text-[var(--text-secondary)] mt-1 line-clamp-2">{#each snippetParts(result.snippet) as part}{#if part.hit}<mark class="bg-transparent font-semibold text-[var(--text-primary)]">{part.text}</mark>{:else}{part.text}{/if}{/each}</p>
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

    <div class="shrink-0 hidden lg:flex flex-wrap gap-x-4 gap-y-2 px-3.5 py-3 border-t border-[var(--border-soft)] text-[0.8125rem] text-[var(--text-muted)]">
      <span class="flex items-center gap-1.5"><Key>J</Key><Key>K</Key>Move</span>
      <span class="flex items-center gap-1.5"><Key>↵</Key>Open</span>
      <span class="flex items-center gap-1.5"><Key>1–6</Key>Tabs</span>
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
  <div class="fixed bottom-4 right-4 z-40 px-4 py-2 rounded-lg bg-fill text-on-fill text-sm shadow-lg">
    {uploadToastMsg}
  </div>
{/if}
