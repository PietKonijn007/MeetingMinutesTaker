<script>
  // A strip on the edge of a pane: drag it, or focus it and use the arrow
  // keys, to change the pane's width; double-click it to go back to the
  // standard width. The parent places it (`class`) and keeps the width.
  //
  //   width()   the pane's width now, in pixels
  //   edge      'right' when the strip is on the pane's right edge (dragging
  //             right widens it), 'left' when it is on the left edge
  //   min, max  limits in pixels; max may be a function, read at drag time
  let {
    width,
    edge = 'right',
    min = 160,
    max = 800,
    label = 'Resize',
    onresize,
    onreset,
    class: className = '',
  } = $props();

  let dragging = $state(false);
  let startX = 0;
  let startWidth = 0;

  const limit = () => (typeof max === 'function' ? max() : max);
  const clamp = (w) => Math.max(min, Math.min(Math.max(min, limit()), w));
  const sign = () => (edge === 'right' ? 1 : -1);

  function down(e) {
    if (e.button !== 0) return;
    e.preventDefault();
    dragging = true;
    startX = e.clientX;
    startWidth = width();
    e.currentTarget.setPointerCapture(e.pointerId);
    document.body.classList.add('resizing');
  }

  function move(e) {
    if (!dragging) return;
    onresize?.(clamp(startWidth + (e.clientX - startX) * sign()));
  }

  function up(e) {
    if (!dragging) return;
    dragging = false;
    e.currentTarget.releasePointerCapture?.(e.pointerId);
    document.body.classList.remove('resizing');
  }

  function key(e) {
    const step = e.shiftKey ? 64 : 16;
    let delta = 0;
    if (e.key === 'ArrowLeft') delta = -step;
    else if (e.key === 'ArrowRight') delta = step;
    else if (e.key === 'Home' || e.key === 'Enter') { e.preventDefault(); onreset?.(); return; }
    else return;
    e.preventDefault();
    e.stopPropagation();
    onresize?.(clamp(width() + delta * sign()));
  }
</script>

<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
<div
  role="separator"
  aria-orientation="vertical"
  aria-label={label}
  aria-valuemin={min}
  tabindex="0"
  title="Drag to resize · double-click to reset"
  class="handle {className}"
  class:dragging
  onpointerdown={down}
  onpointermove={move}
  onpointerup={up}
  onpointercancel={up}
  ondblclick={() => onreset?.()}
  onkeydown={key}
></div>

<style>
  .handle {
    position: absolute;
    top: 0;
    bottom: 0;
    width: 9px;
    z-index: 30;
    cursor: col-resize;
    touch-action: none;
    outline: none;
  }
  /* A thin line in the middle of the strip, shown on hover, focus and drag */
  .handle::after {
    content: '';
    position: absolute;
    top: 0;
    bottom: 0;
    left: 4px;
    width: 1px;
    background: var(--accent);
    opacity: 0;
    transition: opacity 120ms;
  }
  .handle:hover::after,
  .handle:focus-visible::after,
  .handle.dragging::after { opacity: 1; width: 2px; left: 3.5px; }
  :global(body.resizing) { cursor: col-resize; user-select: none; }
  :global(body.resizing iframe) { pointer-events: none; }
</style>
