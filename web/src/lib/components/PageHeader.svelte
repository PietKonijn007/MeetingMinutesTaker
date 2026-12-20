<script>
  /**
   * The bar at the top of a page: its name, and the filters or buttons on the
   * right. It reaches the edges of the page and stays in view.
   *
   * Without `bleed` it is part of a page that lays itself out to the edges.
   *
   * @type {{ title: string, bleed?: boolean, children?: import('svelte').Snippet }}
   */
  let { title, bleed = true, children } = $props();
</script>

<!-- The page has padding, which a sticky element keeps: -top-9 makes up for it -->
<header class="{bleed ? 'sticky -top-9 z-20 -mx-8 -mt-9 mb-7' : 'shrink-0'} min-h-12 px-5 py-1.5 flex items-center gap-2 flex-wrap bg-[var(--bg-primary)] border-b border-[var(--border-soft)]">
  <h1 class="flex-1 text-[0.9375rem] font-semibold text-[var(--text-primary)]">{title}</h1>
  {@render children?.()}
</header>
