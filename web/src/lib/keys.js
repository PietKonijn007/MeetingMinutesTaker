/**
 * Whether a key press is a shortcut of the page: not typed in a field, not
 * together with Cmd, Ctrl or Alt, and not while a dialog is open.
 */
export function isShortcut(e) {
  if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || e.repeat) return false;
  if (e.target.closest?.('input, textarea, select, [contenteditable], [role="menu"]')) return false;
  return !document.querySelector('[aria-modal="true"]');
}
