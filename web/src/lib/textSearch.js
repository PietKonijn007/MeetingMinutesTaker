/**
 * Lower case and without accents, so "equipe" finds "Équipe". The result has
 * the same length as `text`, so a position in one is a position in the other.
 */
function fold(text) {
  return text.replace(/[\u00C0-\u024F]/g, (c) => c.normalize('NFD')[0]).toLowerCase();
}

/** Whether `text` contains `query`. An empty query is in every text. */
export function hasMatch(text, query) {
  return fold(text ?? '').includes(fold(query.trim()));
}

/** Split `text` around each match of `query`: [{ text, hit }]. */
export function matchParts(text, query) {
  const needle = fold(query.trim());
  if (!text || !needle) return [{ text: text ?? '', hit: false }];
  const haystack = fold(text);
  const parts = [];
  let from = 0;
  for (let at = haystack.indexOf(needle); at >= 0; at = haystack.indexOf(needle, from)) {
    if (at > from) parts.push({ text: text.slice(from, at), hit: false });
    from = at + needle.length;
    parts.push({ text: text.slice(at, from), hit: true });
  }
  if (from < text.length) parts.push({ text: text.slice(from), hit: false });
  return parts;
}
