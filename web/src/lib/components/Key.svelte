<script>
  /** A key to press, as in "A Accept". `onFill` is for on a colored button. */
  let { children, onFill = false } = $props();
</script>

<kbd
  class="inline-grid place-items-center min-w-[18px] h-[18px] px-1 rounded border font-mono text-xs leading-none
         {onFill ? 'border-white/50 text-on-fill' : 'border-[var(--border-subtle)] text-[var(--text-secondary)]'}"
>{@render children()}</kbd>
