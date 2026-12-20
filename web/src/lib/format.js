/** Minutes from what the API sends: a number, or text like "13 minutes" or "1h 5m". */
function toMinutes(value) {
  if (value == null || value === '') return 0;
  const asNumber = Number(value);
  if (!Number.isNaN(asNumber)) return asNumber;
  const hours = /([\d.]+)\s*h/i.exec(value);
  const minutes = /([\d.]+)\s*m(?!o)/i.exec(value); // not "months"
  return (hours ? parseFloat(hours[1]) * 60 : 0) + (minutes ? parseFloat(minutes[1]) : 0);
}

/** "45 min", "1h 5m", or '' when unknown. */
export function formatDuration(value) {
  const total = Math.round(toMinutes(value));
  if (!total) return '';
  if (total < 60) return `${total} min`;
  const h = Math.floor(total / 60);
  const m = total % 60;
  return m > 0 ? `${h}h ${m}m` : `${h}h`;
}

/** "05:09", or "1:05:09" from an hour on. */
export function formatElapsed(seconds) {
  const total = Math.floor(seconds || 0);
  const h = Math.floor(total / 3600);
  const m = String(Math.floor((total % 3600) / 60)).padStart(2, '0');
  const s = String(total % 60).padStart(2, '0');
  return h ? `${h}:${m}:${s}` : `${m}:${s}`;
}

/** How dates are written everywhere: the day first, as in "18 Dec 2026". */
export const DATE_LOCALE = 'en-GB';

/** "18 Dec 2026" for what the API sends: a day, or a day and time. */
export function formatDay(value, options = { month: 'short', day: 'numeric', year: 'numeric' }) {
  if (!value) return '';
  // A day alone would be read as midnight in London, which can be the day before.
  const date = new Date(value.length === 10 ? `${value}T12:00:00` : value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString(DATE_LOCALE, options);
}

/** "1 meeting", "3 meetings". */
export function countOf(number, noun) {
  return `${number} ${noun}${number === 1 ? '' : 's'}`;
}
