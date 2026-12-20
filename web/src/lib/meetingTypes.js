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

export const MEETING_TYPES = [
  // Team meetings
  { value: 'standup',                  label: 'Daily standup',             group: 'Team meetings' },
  { value: 'team_meeting',             label: 'Team meeting',              group: 'Team meetings' },
  { value: 'retrospective',            label: 'Retrospective',             group: 'Team meetings' },
  { value: 'planning',                 label: 'Planning session',          group: 'Team meetings' },
  { value: 'brainstorm',               label: 'Brainstorm',                group: 'Team meetings' },
  { value: 'decision_meeting',         label: 'Decision meeting',          group: 'Team meetings' },

  // 1-on-1s (perspective-aware)
  { value: 'one_on_one_direct_report', label: '1-on-1 with my report',     group: '1-on-1s' },
  { value: 'one_on_one_leader',        label: '1-on-1 with my manager',    group: '1-on-1s' },
  { value: 'one_on_one_peer',          label: '1-on-1 with a peer',        group: '1-on-1s' },
  { value: 'one_on_one',               label: '1-on-1 (other)',            group: '1-on-1s' },

  // Leadership & reviews
  { value: 'leadership_meeting',       label: 'Leadership / staff meeting', group: 'Leadership & reviews' },
  { value: 'board_meeting',            label: 'Board meeting',             group: 'Leadership & reviews' },
  { value: 'business_review',          label: 'Business review (QBR)',     group: 'Leadership & reviews' },
  { value: 'performance_review',       label: 'Performance review',        group: 'Leadership & reviews' },
  { value: 'architecture_review',      label: 'Architecture / design review', group: 'Leadership & reviews' },
  { value: 'incident_review',          label: 'Incident review / post-mortem', group: 'Leadership & reviews' },

  // Customers, vendors & interviews
  { value: 'customer_meeting',         label: 'Customer meeting',          group: 'Customers, vendors & interviews' },
  { value: 'account_strategy',         label: 'Account / deal strategy',   group: 'Customers, vendors & interviews' },
  { value: 'partner_meeting',          label: 'Partner meeting',           group: 'Customers, vendors & interviews' },
  { value: 'vendor_meeting',           label: 'Vendor meeting',            group: 'Customers, vendors & interviews' },
  { value: 'interview',                label: 'Interview',                 group: 'Customers, vendors & interviews' },
  { value: 'interview_debrief',        label: 'Interview debrief',         group: 'Customers, vendors & interviews' },

  // Other
  { value: 'other',                    label: 'Something else',            group: 'Other' }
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
