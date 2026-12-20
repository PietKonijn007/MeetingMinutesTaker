<script>
  import '../app.css';
  import { page } from '$app/stores';
  import { theme } from '$lib/stores/theme.js';
  import { recording } from '$lib/stores/recording.js';
  import { pageTitle } from '$lib/stores/title.js';
  import { onMount } from 'svelte';
  import { authHeaders } from '$lib/api.js';
  import SearchBar from '$lib/components/SearchBar.svelte';
  import RecordingBar from '$lib/components/RecordingBar.svelte';
  import Toast from '$lib/components/Toast.svelte';
  import { toasts } from '$lib/stores/toasts.js';
  import { goto } from '$app/navigation';

  let { children } = $props();

  let sidebarOpen = $state(true);
  let isMobile = $state(false);

  const navItems = [
    { label: 'Meetings', icon: 'clipboard', href: '/' },
    { label: 'Chat', icon: 'chat', href: '/chat' },
    { label: 'Brief', icon: 'brief', href: '/brief' },
    { label: 'Action Items', icon: 'check', href: '/actions' },
    { label: 'Decisions', icon: 'pin', href: '/decisions' },
    { label: 'People', icon: 'user', href: '/people' },
    { label: 'Series', icon: 'series', href: '/series' },
    { label: 'Stats', icon: 'chart', href: '/stats' },
    { label: 'Templates', icon: 'template', href: '/templates' }
  ];

  const bottomItems = [
    { label: 'Record', icon: 'record', href: '/record' },
    { label: 'Settings', icon: 'settings', href: '/settings' }
  ];

  function isActive(href, pathname) {
    if (href === '/') return pathname === '/';
    return pathname.startsWith(href);
  }

  // The browser tab: the meeting or person that is open, or else the page.
  const APP = 'Meeting Minutes';
  const tabTitle = $derived.by(() => {
    const path = $page.url.pathname;
    const name = $pageTitle || (path !== '/' && [...navItems, ...bottomItems].find((i) => i.href !== '/' && isActive(i.href, path))?.label);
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

<div class="flex h-screen overflow-hidden">
  <!-- Sidebar -->
  {#if sidebarOpen}
    <!-- Mobile backdrop -->
    {#if isMobile}
      <!-- svelte-ignore a11y_click_events_have_key_events -->
      <!-- svelte-ignore a11y_no_static_element_interactions -->
      <div
        class="fixed inset-0 bg-black/40 z-30 lg:hidden"
        onclick={() => sidebarOpen = false}
      ></div>
    {/if}

    <aside class="
      {isMobile ? 'fixed inset-y-0 left-0 z-40' : 'relative'}
      w-60 sidebar
      flex flex-col shrink-0 overflow-y-auto
    ">
      <!-- Logo area -->
      <div class="px-5 py-4 border-b border-[var(--border-subtle)]">
        <a href="/" class="flex items-center gap-2.5 text-[var(--text-primary)] no-underline">
          <svg class="w-7 h-7" viewBox="0 0 32 32" fill="none">
            <rect width="32" height="32" rx="4" fill="#0B8797"/>
            <path d="M8 10h16M8 16h12M8 22h14" stroke="white" stroke-width="2.5" stroke-linecap="round"/>
          </svg>
          <span class="font-semibold text-sm">Meeting Minutes</span>
        </a>
      </div>

      <!-- Main nav -->
      <nav class="flex-1 px-3 py-4 space-y-1">
        {#each navItems as item}
          {@const active = isActive(item.href, $page.url.pathname)}
          <a
            href={item.href}
            onclick={() => { if (isMobile) sidebarOpen = false; }}
            class="flex items-center gap-3 px-3 py-2 rounded-lg text-sm transition-colors duration-150
                   {active
                     ? 'font-medium border-l-2 border-[var(--accent)] -ml-0.5 pl-[10px] text-[var(--accent)] sidebar-active'
                     : 'text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)]'}"
          >
            {#if item.icon === 'clipboard'}
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2"/></svg>
            {:else if item.icon === 'chat'}
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z"/></svg>
            {:else if item.icon === 'check'}
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z"/></svg>
            {:else if item.icon === 'pin'}
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M5 5a2 2 0 012-2h10a2 2 0 012 2v16l-7-3.5L5 21V5z"/></svg>
            {:else if item.icon === 'user'}
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M16 7a4 4 0 11-8 0 4 4 0 018 0zM12 14a7 7 0 00-7 7h14a7 7 0 00-7-7z"/></svg>
            {:else if item.icon === 'chart'}
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m-6 0a2 2 0 002 2h2a2 2 0 002-2m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2z"/></svg>
            {:else if item.icon === 'series'}
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 6h8m0 0l-3-3m3 3l-3 3M20 12h-8m0 0l3-3m-3 3l3 3M4 18h8m0 0l-3-3m3 3l-3 3"/></svg>
            {:else if item.icon === 'template'}
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z"/></svg>
            {:else if item.icon === 'brief'}
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2m-6 9l2 2 4-4"/></svg>
            {/if}
            {item.label}
          </a>
        {/each}

        <hr class="my-4 border-[var(--border-subtle)]" />

        {#each bottomItems as item}
          {@const active = isActive(item.href, $page.url.pathname)}
          <a
            href={item.href}
            onclick={() => { if (isMobile) sidebarOpen = false; }}
            class="flex items-center gap-3 px-3 py-2 rounded-lg text-sm transition-colors duration-150
                   {active
                     ? 'font-medium border-l-2 border-[var(--accent)] -ml-0.5 pl-[10px] text-[var(--accent)] sidebar-active'
                     : 'text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)]'}"
          >
            {#if item.icon === 'record'}
              <span class="relative">
                <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" stroke-width="2"/><circle cx="12" cy="12" r="4" fill="currentColor"/></svg>
                {#if $recording.state === 'recording'}
                  <span class="absolute -top-0.5 -right-0.5 w-2 h-2 rounded-full bg-red-500 recording-pulse"></span>
                {/if}
              </span>
            {:else if item.icon === 'settings'}
              <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.066 2.573c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.573 1.066c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.066-2.573c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.573-1.066z"/><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z"/></svg>
            {/if}
            {item.label}
          </a>
        {/each}
      </nav>
    </aside>
  {/if}

  <!-- Main area -->
  <div class="flex-1 flex flex-col min-w-0 overflow-hidden">
    <!-- Top bar -->
    <header class="h-14 bg-[var(--bg-surface)] border-b border-[var(--border-subtle)] flex items-center gap-4 px-4 shrink-0">
      <!-- Sidebar toggle -->
      <button
        onclick={() => sidebarOpen = !sidebarOpen}
        class="p-1.5 rounded-lg text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)] transition-colors lg:hidden"
        aria-label="Toggle sidebar"
      >
        <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 6h16M4 12h16M4 18h16"/>
        </svg>
      </button>

      <button
        onclick={() => sidebarOpen = !sidebarOpen}
        class="p-1.5 rounded-lg text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)] transition-colors hidden lg:block"
        aria-label="Toggle sidebar"
      >
        <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 6h16M4 12h16M4 18h16"/>
        </svg>
      </button>

      <!-- Search -->
      <div class="flex-1 max-w-lg">
        <SearchBar bind:value={searchText} placeholder="Search meetings..." onSearch={handleSearch} />
      </div>

      <div class="flex items-center gap-2 ml-auto">
        {#if $recording.known && !$recording.meetingId}
          <button
            onclick={startRecording}
            disabled={$recording.busy || $recording.startRequested}
            title="Start recording ({recordShortcut})"
            class="flex items-center gap-2 px-3 py-1.5 rounded-lg text-sm font-medium text-[var(--text-primary)]
                   border border-[var(--border-subtle)] hover:bg-[var(--bg-surface-hover)] transition-colors disabled:opacity-50"
          >
            <span class="w-2.5 h-2.5 rounded-full bg-red-500" aria-hidden="true"></span>
            Record
          </button>
        {/if}

        <!-- Dark mode toggle -->
        <button
          onclick={() => theme.toggle()}
          class="p-2 rounded-lg text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)] transition-colors"
          aria-label="Toggle dark mode"
        >
          {#if $theme === 'dark'}
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 3v1m0 16v1m9-9h-1M4 12H3m15.364 6.364l-.707-.707M6.343 6.343l-.707-.707m12.728 0l-.707.707M6.343 17.657l-.707.707M16 12a4 4 0 11-8 0 4 4 0 018 0z"/></svg>
          {:else}
            <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M20.354 15.354A9 9 0 018.646 3.646 9.003 9.003 0 0012 21a9.003 9.003 0 008.354-5.646z"/></svg>
          {/if}
        </button>

        <!-- Settings -->
        <a
          href="/settings"
          class="p-2 rounded-lg text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)] transition-colors"
          aria-label="Settings"
        >
          <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.066 2.573c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.573 1.066c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.066-2.573c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.573-1.066z"/><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z"/></svg>
        </a>
      </div>
    </header>

    {#if $recording.meetingId}
      <RecordingBar shortcut={recordShortcut} />
    {/if}

    <!-- Content -->
    <main class="flex-1 overflow-y-auto p-6">
      {@render children()}
    </main>
  </div>
</div>

<!-- Toast container -->
<Toast items={$toasts} />
