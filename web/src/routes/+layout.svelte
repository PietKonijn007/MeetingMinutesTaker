<script>
  import '../app.css';
  import { page } from '$app/stores';
  import { theme } from '$lib/stores/theme.js';
  import { recording } from '$lib/stores/recording.js';
  import { pageTitle } from '$lib/stores/title.js';
  import { onMount } from 'svelte';
  import { authHeaders } from '$lib/api.js';
  import { formatElapsed } from '$lib/format.js';
  import { refreshReviewCount, reviewCount } from '$lib/stores/review.js';
  import Icon from '$lib/components/Icon.svelte';
  import Key from '$lib/components/Key.svelte';
  import SearchBar from '$lib/components/SearchBar.svelte';
  import RecordingBar from '$lib/components/RecordingBar.svelte';
  import Toast from '$lib/components/Toast.svelte';
  import ResizeHandle from '$lib/components/ResizeHandle.svelte';
  import { paneWidths } from '$lib/stores/panes.js';
  import { toasts } from '$lib/stores/toasts.js';
  import { afterNavigate, goto } from '$app/navigation';

  let { children } = $props();

  let sidebarOpen = $state(true);
  let sidebarEl = $state();
  let isMobile = $state(false);

  const navItems = [
    { label: 'Meetings', icon: 'list', href: '/' },
    { label: 'Action items', icon: 'check', href: '/actions' },
    { label: 'Decisions', icon: 'bookmark', href: '/decisions' },
    { label: 'Brief', icon: 'document', href: '/brief' },
    { label: 'Chat', icon: 'chat', href: '/chat' },
    { label: 'People', icon: 'people', href: '/people' },
    { label: 'Series', icon: 'repeat', href: '/series' },
    { label: 'Stats', icon: 'chart', href: '/stats' },
  ];

  const bottomItems = [
    { label: 'Templates', icon: 'template', href: '/templates' },
    { label: 'Settings', icon: 'settings', href: '/settings' },
  ];

  const allItems = [...navItems, ...bottomItems, { label: 'Record', href: '/record' }];

  function isActive(href, pathname) {
    if (href === '/') return pathname === '/';
    return pathname.startsWith(href);
  }

  // The browser tab: the meeting or person that is open, or else the page.
  const APP = 'Meeting Minutes';
  const tabTitle = $derived.by(() => {
    const path = $page.url.pathname;
    const name = $pageTitle || (path !== '/' && allItems.find((i) => i.href !== '/' && isActive(i.href, path))?.label);
    return name ? `${name} · ${APP}` : APP;
  });

  // The search box follows ?q= in the address, and the home page shows its
  // results. `searchedFor` is the last value this box sent, so that typing on
  // while the address catches up isn't overwritten.
  let searchText = $state('');
  let searchedFor = '';

  $effect(() => {
    const q = $page.url.searchParams.get('q') ?? '';
    if (q === searchedFor) return;
    searchedFor = q;
    searchText = q;
  });

  function handleSearch(query) {
    const q = query.trim();
    const onHome = $page.url.pathname === '/';
    if (!q && !onHome) return;
    searchedFor = q;
    // On the Meetings page, what is open stays open.
    const params = new URLSearchParams(onHome ? $page.url.searchParams : '');
    if (q) params.set('q', q);
    else params.delete('q');
    const search = params.toString();
    goto(search ? `/?${search}` : '/', { keepFocus: true, noScroll: true, replaceState: onHome });
  }

  const isMac = typeof navigator !== 'undefined' && /Mac|iP(hone|ad)/.test(navigator.platform);
  const recordShortcut = isMac ? '⌥⇧R' : 'Alt+Shift+R';

  // The Record page does the starting: it knows the device and language, and
  // shows the warning when disk space is low.
  function startRecording() {
    if ($recording.meetingId || $recording.busy) return;
    recording.requestStart();
    goto('/record');
  }

  function handleShortcut(e) {
    // By position (code): with Option held, `key` is a special character.
    if (e.code !== 'KeyR' || !e.altKey || !e.shiftKey || e.metaKey || e.ctrlKey) return;
    e.preventDefault();
    if (e.repeat) return;
    if ($recording.meetingId) recording.stop();
    else startRecording();
  }

  async function maybeRedirectToOnboarding() {
    // ONB-1 — only on the root path and only if the user hasn't dismissed
    // onboarding this session.
    if (typeof window === 'undefined') return;
    if (window.location.pathname !== '/') return;
    try {
      if (sessionStorage.getItem('mm_onboarding_seen') === '1') return;
    } catch {}
    try {
      const stats = await fetch('/api/stats', { headers: { ...authHeaders() } }).then(r => r.ok ? r.json() : null);
      if (stats && (stats.total_meetings === 0 || stats.meetings_total === 0)) {
        try { sessionStorage.setItem('mm_onboarding_seen', '1'); } catch {}
        goto('/onboarding');
      }
    } catch {
      // silent — the onboarding redirect is best-effort
    }
  }

  // Other pages can accept or add actions, so count again on every page.
  afterNavigate(({ from, to }) => {
    if (from?.url?.pathname !== to?.url?.pathname) refreshReviewCount();
  });

  onMount(() => {
    recording.connect();
    maybeRedirectToOnboarding();

    const mq = window.matchMedia('(max-width: 1024px)');
    isMobile = mq.matches;
    if (isMobile) sidebarOpen = false;

    function onResize(e) {
      isMobile = e.matches;
      if (isMobile) sidebarOpen = false;
      else sidebarOpen = true;
    }

    mq.addEventListener('change', onResize);
    return () => {
      recording.disconnect();
      mq.removeEventListener('change', onResize);
    };
  });
</script>

<svelte:head><title>{tabTitle}</title></svelte:head>

<svelte:window onkeydown={handleShortcut} />

{#snippet navLink(item)}
  {@const active = isActive(item.href, $page.url.pathname)}
  <a
    href={item.href}
    onclick={() => { if (isMobile) sidebarOpen = false; }}
    aria-current={active ? 'page' : undefined}
    class="flex items-center gap-2.5 h-8 px-2 rounded-lg text-sm transition-colors duration-150
           {active
             ? 'bg-[var(--bg-surface-hover)] font-medium text-[var(--text-primary)]'
             : 'text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)]'}"
  >
    <Icon name={item.icon} class="w-[15px] h-[15px]" />
    <span class="flex-1">{item.label}</span>
    {#if item.href === '/actions' && $reviewCount}
      <span
        class="text-[0.8125rem] text-[var(--accent)]"
        title={$reviewCount === 1 ? '1 proposed action needs review' : `${$reviewCount} proposed actions need review`}
      >{$reviewCount > 99 ? '99+' : $reviewCount}</span>
    {/if}
  </a>
{/snippet}

{#snippet search()}
  <SearchBar bind:value={searchText} placeholder="Search" onSearch={handleSearch} />
{/snippet}

<!-- The sidebar lies on the background; the page is a framed panel beside it -->
<div class="flex h-screen overflow-hidden bg-app">
  {#if sidebarOpen}
    <!-- Mobile backdrop -->
    {#if isMobile}
      <!-- svelte-ignore a11y_click_events_have_key_events -->
      <!-- svelte-ignore a11y_no_static_element_interactions -->
      <div
        class="fixed inset-0 bg-black/50 z-30 lg:hidden"
        onclick={() => sidebarOpen = false}
      ></div>
    {/if}

    <aside
      bind:this={sidebarEl}
      style={!isMobile && $paneWidths.sidebar ? `width: ${$paneWidths.sidebar}px` : undefined}
      class="
      {isMobile ? 'fixed inset-y-0 left-0 z-40 border-r border-[var(--border-soft)]' : 'relative'}
      w-[212px] pl-3 pr-2.5 pt-3.5 pb-3 gap-3.5 bg-app flex flex-col shrink-0 overflow-y-auto overflow-x-hidden
    ">
      <div class="flex items-center justify-between pl-2">
        <a href="/" class="flex items-center gap-2.5 text-sm font-semibold text-[var(--text-primary)]">
          <svg class="w-5 h-5" viewBox="0 0 32 32" fill="none" aria-hidden="true">
            <rect width="32" height="32" rx="8" fill="var(--fill)"/>
            <path d="M8 10h16M8 16h12M8 22h14" stroke="white" stroke-width="2.8" stroke-linecap="round"/>
          </svg>
          Meeting Minutes
        </a>
        <button
          onclick={() => sidebarOpen = false}
          class="p-1.5 rounded-md text-[var(--text-muted)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)] transition-colors"
          aria-label="Hide sidebar"
          title="Hide sidebar"
        >
          <Icon name="sidebar" class="w-[15px] h-[15px]" />
        </button>
      </div>

      {#if !isMobile}{@render search()}{/if}

      <nav aria-label="Main" class="flex-1 flex flex-col">
        <div class="space-y-px">
          {#each navItems as item}{@render navLink(item)}{/each}
        </div>
        <div class="mt-auto pt-3 space-y-px">
          {#each bottomItems as item}{@render navLink(item)}{/each}
          <button
            onclick={() => theme.toggle()}
            class="w-full flex items-center gap-2.5 h-8 px-2 rounded-lg text-sm text-left text-[var(--text-secondary)]
                   hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)] transition-colors duration-150"
          >
            <Icon name={$theme === 'dark' ? 'sun' : 'moon'} class="w-[15px] h-[15px]" />
            {$theme === 'dark' ? 'Light theme' : 'Dark theme'}
          </button>
        </div>
      </nav>

      <!-- Record: the button starts at once, the part beside it opens the page with the choices -->
      <div class="flex h-9 shrink-0 rounded-lg border border-[var(--border-subtle)] bg-raised text-sm font-medium text-[var(--text-primary)]">
        {#if $recording.meetingId}
          <a href="/record" class="flex-1 flex items-center gap-2.5 px-2.5 rounded-lg hover:bg-[var(--bg-surface-hover)] transition-colors">
            <span class="w-[9px] h-[9px] rounded-full bg-[#E5484D] {$recording.connected ? 'recording-pulse' : 'opacity-40'}" aria-hidden="true"></span>
            <span class="flex-1">Recording</span>
            <span class="font-mono text-[0.8125rem]">{formatElapsed($recording.elapsedSeconds)}</span>
          </a>
        {:else}
          <button
            onclick={startRecording}
            disabled={!$recording.known || $recording.busy || $recording.startRequested}
            title="Start recording ({recordShortcut})"
            class="flex-1 flex items-center gap-2.5 px-2.5 rounded-l-lg hover:bg-[var(--bg-surface-hover)] transition-colors disabled:cursor-default"
          >
            <span class="w-[9px] h-[9px] rounded-full bg-[#E5484D]" aria-hidden="true"></span>
            <span class="flex-1 text-left">Record</span>
            <Key>{recordShortcut}</Key>
          </button>
          <a
            href="/record"
            title="Recording options"
            aria-label="Recording options"
            class="flex items-center px-2 rounded-r-lg border-l border-[var(--border-subtle)] text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)] transition-colors"
          >
            <Icon name="settings" class="w-[15px] h-[15px]" />
          </a>
        {/if}
      </div>
    </aside>
    {#if !isMobile}
      <div class="relative w-0 shrink-0">
        <ResizeHandle
          class="-left-[9px]"
          label="Resize sidebar"
          width={() => sidebarEl?.offsetWidth ?? 212}
          min={180}
          max={360}
          onresize={(w) => paneWidths.set('sidebar', w)}
          onreset={() => paneWidths.reset('sidebar')}
        />
      </div>
    {/if}
  {/if}

  <!-- The page -->
  <div
    class="flex-1 flex flex-col min-w-0 my-2 mr-2 rounded-xl border border-[var(--border-soft)] bg-[var(--bg-primary)] overflow-hidden
           {sidebarOpen && !isMobile ? '' : 'ml-2'}"
  >
    <!-- Only without the sidebar, which has the search and the Record button -->
    {#if isMobile || !sidebarOpen}
      <div class="h-12 px-3 flex items-center gap-3 shrink-0 border-b border-[var(--border-soft)]">
        <button
          onclick={() => sidebarOpen = true}
          class="p-2 rounded-md text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)] transition-colors"
          aria-label="Show sidebar"
          title="Show sidebar"
        >
          <Icon name="sidebar" />
        </button>
        <div class="flex-1 max-w-sm">{@render search()}</div>
        {#if $recording.known && !$recording.meetingId}
          <button
            onclick={startRecording}
            disabled={$recording.busy || $recording.startRequested}
            title="Start recording ({recordShortcut})"
            class="ml-auto flex items-center gap-2 h-8 px-3 rounded-lg border border-[var(--border-subtle)] text-sm font-medium text-[var(--text-primary)] hover:bg-[var(--bg-surface-hover)] transition-colors disabled:opacity-50"
          >
            <span class="w-[9px] h-[9px] rounded-full bg-[#E5484D]" aria-hidden="true"></span>
            Record
          </button>
        {/if}
      </div>
    {/if}

    {#if $recording.meetingId}
      <RecordingBar shortcut={recordShortcut} />
    {/if}

    <!-- Content -->
    <main class="flex-1 overflow-y-auto px-8 py-9">
      {@render children()}
    </main>
  </div>
</div>

<!-- Toast container -->
<Toast items={$toasts} />
