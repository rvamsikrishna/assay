// What you paste into the Analyse box: PR links, and anything else you typed, which becomes
// the reviewers' focus note. Pure, so the splitting is unit-tested.

/** A github.com PR link on any tab (/files, /commits/…), with or without the scheme. */
const PR_URL =
  /(?:https?:\/\/)?(?:www\.)?github\.com\/[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})\/[A-Za-z0-9._-]{1,100}\/pull\/\d{1,9}(?:\/[A-Za-z0-9/_-]*)?(?:[?#][^\s)\]]*)?/g;
/** The short form owner/repo#123. */
const PR_SHORT = /(?<![\w/.-])[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})\/[A-Za-z0-9._-]{1,100}#\d{1,9}(?!\w)/g;
/** A line left with nothing but punctuation or a list marker once its links are taken out. */
const EMPTY_LINE = /^[\s\-*•·,;:.()[\]&+|/]*(?:and)?[\s\-*•·,;:.()[\]&+|/]*$/i;

export interface Pasted {
  /** The links, each once, in the order they appear. */
  links: string[];
  /** The rest of the text, tidied: the focus for the reviewers. */
  note: string;
}

export function splitPaste(text: string): Pasted {
  const found: { start: number; end: number; link: string }[] = [];
  for (const pattern of [PR_URL, PR_SHORT]) {
    for (const match of text.matchAll(pattern)) {
      const start = match.index;
      const end = start + match[0].length;
      if (!found.some((f) => start < f.end && f.start < end)) found.push({ start, end, link: match[0] });
    }
  }
  found.sort((a, b) => a.start - b.start);
  const links: string[] = [];
  for (const { link } of found) {
    if (!links.includes(link)) links.push(link);
  }
  let rest = "";
  let at = 0;
  for (const { start, end } of found) {
    rest += text.slice(at, start) + " ";
    at = end;
  }
  rest += text.slice(at);
  const lines = rest
    .split(/\r?\n/)
    .map((line) =>
      line
        .replace(/[ \t]+/g, " ")
        .replace(/ ([,.;:])/g, "$1")
        .trim(),
    )
    // Blank lines stay, as paragraph breaks; lines left with only "-", "," or "and" go.
    .filter((line) => line === "" || !EMPTY_LINE.test(line));
  const note = lines
    .join("\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
  return { links, note };
}
