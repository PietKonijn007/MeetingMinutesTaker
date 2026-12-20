<script>
  /** Shown instead of a page's content when it could not be loaded, so that it never looks empty.
   * @type {{ what: string, message: string, onRetry: () => void }} */
  let { what, message, onRetry } = $props();
</script>

<div class="p-4 bg-danger/10 border border-danger/30 rounded-lg" role="alert">
  <p class="text-sm text-[var(--danger-text)]">Couldn't load {what}: {message}</p>
  <button onclick={onRetry} class="mt-2 text-sm text-[var(--danger-text)] underline">Try again</button>
</div>
