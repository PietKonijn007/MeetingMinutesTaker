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

/** First day of the week by the browser's language: 1 = Monday … 7 = Sunday. */
function firstWeekday() {
  try {
    const locale = new Intl.Locale(navigator.language);
    return (locale.getWeekInfo?.() ?? locale.weekInfo)?.firstDay ?? 1;
  } catch {
    return 1;
  }
}

/**
 * Split meetings, newest first, into Today, Yesterday, This week and months.
 * Returns [{ label, meetings }] in the same order.
 */
export function groupByPeriod(meetings, now = new Date(), weekStartsOn = firstWeekday()) {
  const today = dateKey(now);
  const yesterday = dateKey(daysFrom(now, -1));
  const weekStart = dateKey(daysFrom(now, -((now.getDay() - weekStartsOn + 7) % 7)));

  function label(meeting) {
    const day = meeting.date?.slice(0, 10);
    if (!day) return 'No date yet';
    if (day > today) return 'Upcoming';
    if (day === today) return 'Today';
    if (day === yesterday) return 'Yesterday';
    if (day >= weekStart) return 'This week';
    const [year, month] = day.split('-').map(Number);
    return new Date(year, month - 1, 1).toLocaleDateString('en-US', { month: 'long', year: 'numeric' });
  }

  const groups = [];
  for (const meeting of meetings) {
    const name = label(meeting);
    if (groups.at(-1)?.label !== name) groups.push({ label: name, meetings: [] });
    groups.at(-1).meetings.push(meeting);
  }
  return groups;
}
