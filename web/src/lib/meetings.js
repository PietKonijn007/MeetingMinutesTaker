import { DATE_LOCALE } from './format.js';

/** A meeting from the API, in the shape the lists use. */
export function toMeeting(m) {
  return {
    id: m.meeting_id,
    title: m.title,
    date: m.date,
    type: m.meeting_type,
    duration: m.duration,
    attendees: m.attendee_names || [],
    summary: m.summary,
    proposed_action_count: m.proposed_action_count || 0,
    effectiveness_score: m.effectiveness_score || 0,
  };
}

/** "14:30", or '' when only the day is known (stored as midnight). */
export function timeOf(meeting) {
  const time = meeting.date?.split('T')[1]?.slice(0, 5) ?? '';
  return time === '00:00' ? '' : time;
}

/** "2026-01-05" for a Date, in local time. */
export function dateKey(d) {
  const month = String(d.getMonth() + 1).padStart(2, '0');
  return `${d.getFullYear()}-${month}-${String(d.getDate()).padStart(2, '0')}`;
}

export function daysFrom(d, days) {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + days);
}

/**
 * The name of a day: "Today", "Yesterday" or "Friday 18 December", with the
 * year when it isn't this year.
 */
export function dayLabel(day, now = new Date()) {
  if (!day) return 'No date yet';
  if (day === dateKey(now)) return 'Today';
  if (day === dateKey(daysFrom(now, -1))) return 'Yesterday';
  const [year, month, date] = day.split('-').map(Number);
  return new Date(year, month - 1, date).toLocaleDateString(DATE_LOCALE, {
    weekday: 'long', day: 'numeric', month: 'long', ...(year === now.getFullYear() ? {} : { year: 'numeric' }),
  }).replace(',', '');
}

/** Split meetings, newest first, by day. Returns [{ day, label, meetings }] in the same order. */
export function groupByDay(meetings, now = new Date()) {
  const groups = [];
  for (const meeting of meetings) {
    const day = meeting.date?.slice(0, 10) ?? '';
    if (groups.at(-1)?.day !== day) groups.push({ day, label: dayLabel(day, now), meetings: [] });
    groups.at(-1).meetings.push(meeting);
  }
  return groups;
}

/** "Jonas Weber, Priya Nair and Tom Okafor", or "… and 3 more" from the limit on. */
export function nameList(names, limit = Infinity) {
  const shown = names.length > limit ? [...names.slice(0, limit - 1), `${names.length - limit + 1} more`] : names;
  return shown.length < 2 ? shown.join('') : `${shown.slice(0, -1).join(', ')} and ${shown.at(-1)}`;
}

/** Markdown as plain text on one line, for tooltips and previews. */
export function plainText(markdown) {
  return (markdown || '')
    .replace(/^\s*(?:[-*+]|\d+\.|#+)\s+/gm, '')
    .replace(/(\*\*|__|\*|_|`)(.+?)\1/g, '$2')
    .replace(/\s+/g, ' ')
    .trim();
}
