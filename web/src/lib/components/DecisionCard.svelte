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

<div class="py-3.5 border-t border-[var(--border-soft)]">
  <!-- The description is markdown: it can carry the options considered as a nested list. -->
  <div class="decision-text text-[var(--text-primary)]">
    <MarkdownRenderer content={decision.description} />
  </div>
  {#if decision.rationale}
    <p class="max-w-3xl mt-1 text-[0.9375rem] leading-normal text-[var(--text-secondary)]">{decision.rationale}</p>
  {/if}
  <div class="flex items-center gap-2 mt-1.5 text-[0.8125rem] text-[var(--text-muted)]">
    {#if decision.made_by}
      <span>{decision.made_by}</span>
      {#if decision.meeting_title}<span aria-hidden="true">·</span>{/if}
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
  .decision-text :global(.markdown-content) { font-size: 1rem; line-height: 1.45; max-width: 48rem; }
  .decision-text :global(.markdown-content > p:first-child) { font-weight: 500; }
</style>
