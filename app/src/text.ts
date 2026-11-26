/** Turn chat text into something the G2's single firmware font can show. */

const REPLACEMENTS: [RegExp, string][] = [
  [/[‘’‚′]/g, "'"],
  [/[“”„″]/g, '"'],
  [/[–—―−]/g, "-"],
  [/…/g, "..."],
  [/[•●◦‣⁃]/g, "*"],
  [/[→⟶]/g, "->"],
  [/[←⟵]/g, "<-"],
  [/ /g, " "],
  [/[✓✔✅]/g, "[x]"],
  [/[❌✖✗]/g, "[ ]"],
];

/** Strip markdown decoration but keep the words. */
export function flattenMarkdown(s: string): string {
  return s
    .replace(/```[^\n]*\n?/g, "") // code fences
    .replace(/^\s{0,3}#{1,6}\s+/gm, "") // headings
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "[img $1]")
    .replace(/\[([^\]]+)\]\(([^)]+)\)/g, "$1") // links -> text
    .replace(/(\*\*|__)(.+?)\1/g, "$2")
    .replace(/(^|[\s(])[*_]([^*_\n]+)[*_](?=[\s).,;:!?]|$)/g, "$1$2")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/^\s*[-*+]\s+/gm, "* ")
    .replace(/^\s*>\s?/gm, "| ")
    .replace(/^\s*\|?(\s*:?-{3,}:?\s*\|)+\s*:?-*:?\s*$/gm, "") // table separator rows
    .replace(/<\/?[a-z][^>]*>/gi, "") // stray html tags
    .replace(/\n{3,}/g, "\n\n");
}

/** Map typographic characters to ASCII and drop what the font can't draw (emoji etc.). */
export function toLensCharset(s: string): string {
  let out = s;
  for (const [re, rep] of REPLACEMENTS) out = out.replace(re, rep);
  return out.replace(/[^\n\x20-\x7E¡-ÿ]/g, "");
}

export function clean(s: string): string {
  return toLensCharset(flattenMarkdown(s)).trim();
}

/** Word-wrap to `cols`; preserves explicit newlines; hard-breaks long words. */
export function wrap(text: string, cols: number): string[] {
  const out: string[] = [];
  for (const para of text.split("\n")) {
    if (!para.trim()) {
      out.push("");
      continue;
    }
    let line = "";
    for (let word of para.split(/\s+/).filter(Boolean)) {
      while (word.length > cols) {
        if (line) out.push(line);
        line = "";
        out.push(word.slice(0, cols));
        word = word.slice(cols);
      }
      if (!word) continue;
      if (!line) line = word;
      else if (line.length + 1 + word.length <= cols) line += " " + word;
      else {
        out.push(line);
        line = word;
      }
    }
    if (line) out.push(line);
  }
  return out;
}

export function truncate(s: string, n: number): string {
  return s.length <= n ? s : s.slice(0, Math.max(0, n - 3)) + "...";
}
