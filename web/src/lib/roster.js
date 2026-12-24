/**
 * The people named in a pasted invite or participant list.
 */
const isLabel = (name) => /^SPEAKER_\d+$/.test(name);
const words = (name) => (name || '').toLowerCase().split(/\s+/).filter(Boolean);

/** Equal names, or a first name on its own next to a full one. Mirrors same_person in invite.py. */
export function samePerson(a, b) {
  const x = words(a);
  const y = words(b);
  if (!x.length || !y.length) return false;
  return x.join(' ') === y.join(' ') || (Math.min(x.length, y.length) === 1 && x[0] === y[0]);
}

/** The people in `roster` who are not in `names`; each name stands for one person. */
export function notIn(roster, names) {
  const key = (name) => words(name).join(' ');
  const known = new Set(names.map(key));
  const listed = new Set(roster.map((p) => key(p.name)));
  // Equal names first, so that "Alice" can't take the place of "Alice Martin"
  const unpaired = names.filter((n) => n && !isLabel(n) && !listed.has(key(n)));
  return roster.filter((person) => {
    if (known.has(key(person.name))) return false;
    const i = unpaired.findIndex((n) => samePerson(n, person.name));
    if (i < 0) return true;
    unpaired.splice(i, 1);
    return false;
  });
}

/**
 * Everyone in what the server stores for a meeting ({ invite, participants }),
 * as [{ name, joined }]: first who joined, then who was only invited.
 */
export function rosterOf(stored) {
  const unique = (names) => {
    const seen = new Set();
    return names.map((n) => (n || '').trim()).filter((n) => {
      const key = n.toLowerCase();
      if (!key || seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  };
  const joined = unique(stored?.participants || []).map((name) => ({ name, joined: true }));
  const invite = stored?.invite;
  const invited = unique([invite?.organizer?.name, ...(invite?.attendees || []).map((p) => p.name)])
    .map((name) => ({ name, joined: false }));
  return [...joined, ...notIn(invited, joined.map((p) => p.name))];
}

/** What the server will store once these pasted lists are applied, in order. */
export function storedFrom(pending) {
  const stored = { invite: null, participants: [] };
  for (const item of pending) {
    if (item.kind === 'participants') stored.participants.push(...(item.attendees || []).map((p) => p.name));
    else stored.invite = item;
  }
  return stored;
}
