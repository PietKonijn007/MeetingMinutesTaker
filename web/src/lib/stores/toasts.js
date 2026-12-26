import { writable } from 'svelte/store';

export const toasts = writable([]);

let toastId = 0;

export function addToast(message, type = 'info', duration = 3000) {
  const id = ++toastId;
  toasts.update((all) => [...all, { id, message, type }]);
  if (duration > 0) {
    setTimeout(() => {
      toasts.update((all) => all.filter((t) => t.id !== id));
    }, duration);
  }
  return id;
}

export function removeToast(id) {
  toasts.update((all) => all.filter((t) => t.id !== id));
}

/** Tell the user a meeting is deleted, and which files are still on the disk. */
export function toastDeleted({ not_deleted: left = [] }) {
  if (left.length === 0) return addToast('Meeting deleted', 'success');
  // Stays until closed: the meeting is gone, so this is not shown again.
  return addToast(
    `Meeting deleted, but these could not be removed: ${left.join(', ')}`, 'warning', 0,
  );
}
