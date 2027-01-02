import { writable } from 'svelte/store';
import { browser } from '$app/environment';

// Widths, in pixels, of the panes you have dragged: the sidebar, the list of
// meetings and the details beside a meeting. A pane that is missing here has
// never been dragged and keeps its own width, which follows the window.
const KEY = 'mm_pane_widths';

function load() {
  if (!browser) return {};
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) || '{}');
    return saved && typeof saved === 'object' ? saved : {};
  } catch {
    return {};
  }
}

function createPaneStore() {
  const { subscribe, update } = writable(load());

  function save(widths) {
    try { localStorage.setItem(KEY, JSON.stringify(widths)); } catch {}
    return widths;
  }

  return {
    subscribe,
    set: (pane, width) => update((w) => save({ ...w, [pane]: Math.round(width) })),
    reset: (pane) => update((w) => {
      const { [pane]: _, ...rest } = w;
      return save(rest);
    }),
  };
}

export const paneWidths = createPaneStore();
