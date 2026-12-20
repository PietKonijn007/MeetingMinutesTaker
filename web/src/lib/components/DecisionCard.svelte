<script>
  /**
   * @type {{
   *   decision: {
   *     id: string,
   *     description: string,
   *     made_by: string,
   *     rationale?: string,
   *     meeting_id: string,
   *     meeting_title: string,
   *     date: string
   *   }
   * }}
   */
  import MarkdownRenderer from './MarkdownRenderer.svelte';

  let { decision } = $props();
</script>

<div class="bg-[var(--bg-surface)] border border-[var(--border-subtle)] rounded-lg p-4 hover:bg-[var(--bg-surface-hover)] transition-colors duration-150">
  <!-- The description is markdown: it can carry the options considered as a nested list. -->
  <div class="decision-text text-[var(--text-primary)]">
    <MarkdownRenderer content={decision.description} />
  </div>
  {#if decision.rationale}
    <p class="text-sm text-[var(--text-secondary)] mt-1.5">
      <span class="font-medium">Why:</span> {decision.rationale}
    </p>
  {/if}
  <div class="flex items-center gap-2 mt-2 text-xs text-[var(--text-secondary)]">
    {#if decision.made_by}
      <span>Made by: {decision.made_by}</span>
      <span class="text-[var(--text-muted)]">-</span>
    {/if}
    {#if decision.meeting_title}
      <a
        href="/meeting/{decision.meeting_id}"
        class="text-[var(--accent)] hover:underline"
      >
        {decision.meeting_title}
      </a>
    {/if}
  </div>
</div>

<style>
  /* The decision itself (first paragraph) stands out from the options under it. */
  .decision-text :global(.markdown-content) { font-size: 0.875rem; }
  .decision-text :global(.markdown-content > p:first-child) { font-weight: 500; }
</style>
