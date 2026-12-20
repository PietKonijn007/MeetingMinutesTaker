<script>
  /** A small switch between a few views, such as List and Calendar. */

  /** @type {{
   *   options: Array<[string, string]>,  // value and label
   *   value: string,
   *   label: string,
   *   onChange: (value: string) => void
   * }} */
  let { options, value, label, onChange } = $props();
</script>

<div role="group" aria-label={label} class="inline-flex p-0.5 rounded-[9px] bg-[var(--bg-surface-hover)] text-[0.8125rem] font-medium">
  {#each options as [key, text] (key)}
    <button
      type="button"
      onclick={() => onChange(key)}
      aria-pressed={value === key}
      class="h-7 px-3 rounded-[7px] transition-colors duration-150 {value === key
        ? 'bg-[var(--bg-primary)] text-[var(--text-primary)] ring-1 ring-[var(--border-subtle)]'
        : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}"
    >{text}</button>
  {/each}
</div>
