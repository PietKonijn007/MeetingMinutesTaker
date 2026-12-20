<script>
  /**
   * Shown on every page while recording: time, sound level and Stop. Warns when
   * the recording is about to stop because of silence.
   */
  import { page } from '$app/stores';
  import { formatElapsed } from '$lib/format.js';
  import { recording } from '$lib/stores/recording.js';

  let { shortcut = '' } = $props();

  const onRecordPage = $derived($page.url.pathname === '/record');
  const warning = $derived($recording.stopsIn != null);

  function remaining(seconds) {
    return seconds > 60 ? `in ${Math.ceil(seconds / 60)} minutes` : 'in less than a minute';
  }
</script>

<section
  aria-label="Recording in progress"
  class="shrink-0 flex items-center gap-x-4 gap-y-2 flex-wrap px-4 py-2 border-b
         {warning ? 'bg-yellow-500/10 border-yellow-500/50' : 'bg-red-500/10 border-red-500/30'}"
>
  <div class="flex items-center gap-2 text-sm font-medium text-[var(--danger-text)]">
    <span class="w-2.5 h-2.5 rounded-full bg-red-500 {$recording.connected ? 'recording-pulse' : 'opacity-40'}"></span>
    Recording
  </div>

  {#if $recording.connected}
    <span class="text-base font-mono font-semibold tabular-nums text-[var(--text-primary)]">
      {formatElapsed($recording.elapsedSeconds)}
    </span>
    <div class="hidden sm:flex items-end gap-0.5 h-6" aria-hidden="true" title="Sound level">
      {#each $recording.levels as level}
        <div
          class="w-1 rounded-full transition-all duration-100"
          style="height: {Math.max(2, level * 24)}px;
                 background-color: {level > 0.02 ? 'var(--accent)' : 'var(--text-muted)'};
                 opacity: {level > 0.02 ? 0.5 + level * 0.5 : 0.4}"
        ></div>
      {/each}
    </div>
  {:else}
    <span class="text-sm text-[var(--text-secondary)]">Connection lost. Reconnecting…</span>
  {/if}

  {#if warning}
    <p role="alert" class="text-sm text-[var(--text-primary)]">
      It's been quiet for a while. Recording stops {remaining($recording.stopsIn)}.
    </p>
  {/if}

  <div class="ml-auto flex items-center gap-2">
    {#if warning}
      <button
        onclick={() => recording.keep()}
        class="px-3 py-1.5 rounded-lg text-sm font-medium bg-[var(--accent)] text-on-accent hover:opacity-90"
      >
        Keep recording
      </button>
    {/if}
    {#if !onRecordPage}
      <a
        href="/record"
        class="px-3 py-1.5 rounded-lg text-sm text-[var(--text-secondary)] hover:bg-[var(--bg-surface-hover)] hover:text-[var(--text-primary)]"
      >
        Open notes
      </a>
    {/if}
    <button
      onclick={() => recording.stop()}
      disabled={$recording.busy || !$recording.connected}
      title="Stop and process{shortcut ? ` (${shortcut})` : ''}"
      class="px-4 py-1.5 rounded-lg text-sm font-medium bg-red-600 hover:bg-red-700 text-white disabled:opacity-50 flex items-center gap-2"
    >
      <svg class="w-3.5 h-3.5" fill="currentColor" viewBox="0 0 24 24" aria-hidden="true">
        <rect x="5" y="5" width="14" height="14" rx="2"/>
      </svg>
      {$recording.busy === 'stopping' ? 'Stopping…' : 'Stop'}
    </button>
  </div>
</section>
