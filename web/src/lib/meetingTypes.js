// Single source of truth for meeting-type labels, groups and colors: badges,
// calendar dots, charts and the type pickers all read it.
//
// Keep in sync with src/meeting_minutes/models.py:MeetingType and the color
// table in specs/04-web-ui.md §4.2. Unknown types fall back to `other`.

// A type has the color of its group: 23 separate colors can't be told apart.
// The values are in app.css, for light and dark.
const GROUP_COLORS = {
  'Team meetings': 'var(--type-team)',
  '1-on-1s': 'var(--type-one-on-one)',
  'Leadership & reviews': 'var(--type-leadership)',
  'Customers, vendors & interviews': 'var(--type-external)',
  'Other': 'var(--type-other)'
};

// `short` is for the meeting list, where it stands before the names.
export const MEETING_TYPES = [
  // Team meetings
  { value: 'standup',                   label: 'Daily standup',                  short: 'Standup',         group: 'Team meetings' },
  { value: 'team_meeting',              label: 'Team meeting',                   short: 'Team',            group: 'Team meetings' },
  { value: 'retrospective',             label: 'Retrospective',                  short: 'Retro',           group: 'Team meetings' },
  { value: 'planning',                  label: 'Planning session',               short: 'Planning',        group: 'Team meetings' },
  { value: 'brainstorm',                label: 'Brainstorm',                     short: 'Brainstorm',      group: 'Team meetings' },
  { value: 'decision_meeting',          label: 'Decision meeting',               short: 'Decision',        group: 'Team meetings' },

  // 1-on-1s (perspective-aware)
  { value: 'one_on_one_direct_report',  label: '1-on-1 with my report',          short: 'My report',       group: '1-on-1s' },
  { value: 'one_on_one_leader',         label: '1-on-1 with my manager',         short: 'My manager',      group: '1-on-1s' },
  { value: 'one_on_one_peer',           label: '1-on-1 with a peer',             short: 'Peer',            group: '1-on-1s' },
  { value: 'one_on_one',                label: '1-on-1 (other)',                 short: '1-on-1',          group: '1-on-1s' },

  // Leadership & reviews
  { value: 'leadership_meeting',        label: 'Leadership / staff meeting',     short: 'Leadership',      group: 'Leadership & reviews' },
  { value: 'board_meeting',             label: 'Board meeting',                  short: 'Board',           group: 'Leadership & reviews' },
  { value: 'business_review',           label: 'Business review (QBR)',          short: 'Business review', group: 'Leadership & reviews' },
  { value: 'performance_review',        label: 'Performance review',             short: 'Performance',     group: 'Leadership & reviews' },
  { value: 'architecture_review',       label: 'Architecture / design review',   short: 'Architecture',    group: 'Leadership & reviews' },
  { value: 'incident_review',           label: 'Incident review / post-mortem',  short: 'Incident',        group: 'Leadership & reviews' },

  // Customers, vendors & interviews
  { value: 'customer_meeting',          label: 'Customer meeting',               short: 'Customer',        group: 'Customers, vendors & interviews' },
  { value: 'account_strategy',          label: 'Account / deal strategy',        short: 'Account',         group: 'Customers, vendors & interviews' },
  { value: 'partner_meeting',           label: 'Partner meeting',                short: 'Partner',         group: 'Customers, vendors & interviews' },
  { value: 'vendor_meeting',            label: 'Vendor meeting',                 short: 'Vendor',          group: 'Customers, vendors & interviews' },
  { value: 'interview',                 label: 'Interview',                      short: 'Interview',       group: 'Customers, vendors & interviews' },
  { value: 'interview_debrief',         label: 'Interview debrief',              short: 'Debrief',         group: 'Customers, vendors & interviews' },

  // Other
  { value: 'other',                     label: 'Something else',                 short: 'Other',           group: 'Other' }
].map((t) => ({ ...t, color: GROUP_COLORS[t.group] }));

// Lookup map keyed by value for O(1) access.
export const MEETING_TYPE_MAP = Object.fromEntries(MEETING_TYPES.map(t => [t.value, t]));

// Groups in display order, each with its members. Used by the recording
// picker's <optgroup> rendering.
export const MEETING_TYPE_GROUPS = MEETING_TYPES.reduce((acc, t) => {
  const bucket = acc.find(g => g.group === t.group);
  if (bucket) bucket.items.push(t);
  else acc.push({ group: t.group, items: [t] });
  return acc;
}, []);

export function getMeetingTypeDisplay(value) {
  return MEETING_TYPE_MAP[value] || MEETING_TYPE_MAP.other;
}

/** The name to show for a type. Types from own templates keep their own name. */
export function meetingTypeLabel(value) {
  return MEETING_TYPE_MAP[value]?.label ?? value ?? '';
}
