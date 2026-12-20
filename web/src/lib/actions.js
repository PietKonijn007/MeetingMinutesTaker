import { DATE_LOCALE } from './format.js';
import { dateKey, daysFrom } from './meetings.js';

/**
 * The day an action is due, as "2026-01-05". Empty without a date, or when it
 * is text: the minutes can say "next week" or "before the launch".
 */
function dueDay(item) {
  return /^\d{4}-\d{2}-\d{2}/.exec(item.due_date ?? '')?.[0] ?? '';
}

export function isClosed(item) {
  return item.status === 'done' || item.status === 'cancelled';
}

/** Due before today and still open. Something due today is not overdue. */
export function isOverdue(item, now = new Date()) {
  const day = dueDay(item);
  return !!day && day < dateKey(now) && !isClosed(item);
}

/** "Tue 5 Jan", with the year from 11 months away. Text is shown as it is. */
export function formatDue(item, now = new Date()) {
  const day = dueDay(item);
  if (!day) return item.due_date || '';
  const [year, month, date] = day.split('-').map(Number);
  const due = new Date(year, month - 1, date);
  const far = Math.abs(due - now) > 335 * 24 * 3600 * 1000;
  // In British English this has a comma after the weekday: "Tue, 5 Jan".
  return due.toLocaleDateString(DATE_LOCALE, {
    weekday: 'short', month: 'short', day: 'numeric', ...(far ? { year: 'numeric' } : {}),
  }).replace(',', '');
}

/**
 * Split actions by when they are due, soonest first. Without a date, the ones
 * from the latest meeting come first. Returns [{ key, label, items }], without
 * empty groups.
 */
export function groupByDue(items, now = new Date()) {
  const today = dateKey(now);
  const soon = dateKey(daysFrom(now, 7));
  const groups = [
    { key: 'overdue', label: 'Overdue', items: [] },
    { key: 'soon', label: 'Next 7 days', items: [] },
    { key: 'later', label: 'Later', items: [] },
    { key: 'undated', label: 'No date', items: [] },
  ];
  const [overdue, next, later, undated] = groups;
  for (const item of items) {
    const day = dueDay(item);
    const group = !day ? undated : day < today ? overdue : day <= soon ? next : later;
    group.items.push(item);
  }
  for (const group of groups) {
    group.items.sort((a, b) =>
      dueDay(a).localeCompare(dueDay(b)) || (b.meeting_date ?? '').localeCompare(a.meeting_date ?? ''));
  }
  return groups.filter((g) => g.items.length);
}
