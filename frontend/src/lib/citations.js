/** Recognize saved pre-M-09 footers with explicit PDF names and page numbers. */
const SOURCES_HEADING = /(?:^|\n)[ \t]*###[ \t]+(?:📚[ \t]+)?Sources:[ \t]*\n/gu;
const SOURCE_LINE = /^[ \t]*-[ \t]+\*\*(.+\.pdf)\*\*[ \t]+\(Page ([1-9]\d*)\)[ \t]*$/iu;
const EMPTY = Object.freeze([]);

export function splitSources(content) {
  if (typeof content !== 'string') return { body: '', sources: EMPTY };

  const match = Array.from(content.matchAll(SOURCES_HEADING)).at(-1);
  if (!match) return { body: content, sources: EMPTY };

  const sources = [];
  const seen = new Set();
  const tail = content.slice(match.index + match[0].length);
  for (const line of tail.split('\n').filter((entry) => entry.trim())) {
    const parsed = SOURCE_LINE.exec(line);
    if (!parsed) return { body: content, sources: EMPTY };

    const [, filename, page] = parsed;
    const key = JSON.stringify([filename, page]);
    if (seen.has(key)) continue;
    seen.add(key);
    sources.push({ filename, page });
  }

  if (sources.length === 0) return { body: content, sources: EMPTY };
  return { body: content.slice(0, match.index).trimEnd(), sources };
}
