<script>
  import { api } from '$lib/api.js';

  /** Jobs as sent by /ws/recording (see api/job_view.py). */
  let { jobs = [] } = $props();

  const STEPS = [
    { id: 'transcribing', label: 'Transcribe' },
    { id: 'generating', label: 'Generate' },
    { id: 'indexing', label: 'Index' },
  ];
  const BADGES = {
    queued: { label: 'Waiting', cls: 'text-[var(--text-muted)]' },
    running: { label: 'Processing', cls: 'text-[var(--accent)]' },
    retry_wait: { label: 'Will retry', cls: 'text-[var(--warning-text)]' },
    failed: { label: 'Failed', cls: 'text-[var(--danger-text)]' },
    succeeded: { label: 'Done', cls: 'text-[var(--success-text)]' },
  };

  let retrying = $state({});
  let retryErrors = $state({});

  function stepStatus(job, stepId) {
    if (job.status === 'succeeded') return 'done';
    const order = STEPS.map((s) => s.id);
    const diff = order.indexOf(stepId) - order.indexOf(job.step);
    if (diff < 0) return 'done';
    if (diff > 0) return 'pending';
    return { running: 'active', failed: 'error', retry_wait: 'retry' }[job.status] ?? 'pending';
  }

  function duration(seconds) {
    const s = Math.round(seconds);
    if (s < 60) return `${s}s`;
    const m = Math.floor(s / 60);
    return m < 60 ? `${m}m ${s % 60}s` : `${Math.floor(m / 60)}h ${m % 60}m`;
  }

  function retryText(job) {
    const due = job.next_attempt_at ? new Date(job.next_attempt_at) : null;
    if (!due || due <= new Date()) return 'Next attempt: as soon as possible';
    const time = due.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    return `Next attempt at ${time}`;
  }

  async function retry(job) {
    retrying[job.meeting_id] = true;
    delete retryErrors[job.meeting_id];
    try {
      await api.resumePipeline(job.meeting_id);
    } catch (e) {
      retryErrors[job.meeting_id] = e.message;
    } finally {
      retrying[job.meeting_id] = false;
    }
  }
</script>

{#if jobs.length > 0}
  <section class="mt-8 w-full" aria-label="Processing">
    <h3 class="text-sm font-medium text-[var(--text-secondary)] mb-3">Processing</h3>
    {#each jobs as job (job.meeting_id)}
      {@const badge = BADGES[job.status] ?? BADGES.queued}
      <div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-4 mb-3">
        <div class="flex items-center justify-between gap-3 mb-2">
          <span class="text-sm font-medium text-[var(--text-primary)] truncate">
            {job.title || `Meeting ${job.meeting_id.slice(0, 8)}`}
          </span>
          <div class="flex items-center gap-3 shrink-0 text-xs">
            <span class="font-medium {badge.cls}">{badge.label}</span>
            {#if job.status === 'running' || job.status === 'succeeded'}
              <span class="text-[var(--text-muted)]">{duration(job.elapsed_seconds)}</span>
            {/if}
            {#if job.status === 'succeeded'}
              <a href="/meeting/{job.meeting_id}" class="text-[var(--accent)] hover:underline">View</a>
            {:else if job.status === 'failed' || job.status === 'retry_wait'}
              <button
                onclick={() => retry(job)}
                disabled={retrying[job.meeting_id]}
                class="px-2 py-1 rounded border border-[var(--border-subtle)] text-[var(--text-primary)] hover:bg-[var(--bg-surface-hover)] disabled:opacity-50"
              >
                {job.status === 'failed' ? 'Retry' : 'Retry now'}
              </button>
            {/if}
          </div>
        </div>
        <div class="flex items-center gap-2 text-xs">
          {#each STEPS as step, i (step.id)}
            {@const status = stepStatus(job, step.id)}
            <span
              class="flex items-center gap-1 {status === 'active' ? 'text-[var(--accent)] font-medium' : status === 'done' ? 'text-[var(--success-text)]' : status === 'error' ? 'text-[var(--danger-text)]' : status === 'retry' ? 'text-[var(--warning-text)]' : 'text-[var(--text-muted)]'}"
            >
              <span aria-hidden="true" class={status === 'active' ? 'animate-pulse' : ''}>
                {status === 'done' ? '✓' : status === 'error' ? '✗' : status === 'retry' ? '↻' : status === 'active' ? '●' : '○'}
              </span>
              {step.label}
            </span>
            {#if i < STEPS.length - 1}
              <span class="text-[var(--text-muted)]" aria-hidden="true">→</span>
            {/if}
          {/each}
        </div>
        {#if job.detail}
          <p class="mt-2 text-xs text-[var(--text-muted)] first-letter:uppercase">{job.detail}</p>
        {/if}
        {#if job.status === 'retry_wait'}
          <p class="mt-2 text-xs text-[var(--text-muted)]">{retryText(job)}</p>
        {/if}
        {#if job.error}
          <p class="mt-1 text-xs break-words line-clamp-3 {job.status === 'failed' ? 'text-[var(--danger-text)]' : 'text-[var(--text-muted)]'}" title={job.error}>{job.error}</p>
        {/if}
        {#if retryErrors[job.meeting_id]}
          <p class="mt-1 text-xs text-[var(--danger-text)]" role="alert">Could not retry: {retryErrors[job.meeting_id]}</p>
        {/if}
      </div>
    {/each}
  </section>
{/if}
