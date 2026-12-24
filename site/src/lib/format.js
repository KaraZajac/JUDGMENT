// Display helpers: SCDB stores case names in ALL CAPS and enums as kebab tokens.

const SMALL_WORDS = new Set([
  "a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or",
  "the", "to", "et", "al.", "al", "de", "la", "ex", "rel.", "re", "parte",
]);
// Short words with no vowel are initials (LLC, NLRB, BNSF), apart from these abbreviations.
const ABBREVIATIONS = new Set([
  "bd", "bldg", "cty", "dr", "ft", "jr", "ltd", "md", "mfg", "mfrs", "mgmt", "mktg", "mr", "mrs", "mt", "plff", "pty", "sch",
  "sr", "st", "vs", "wm",
]);
const INITIALS = new Set([
  "aclu", "afl", "cio", "eeoc", "epa", "fda", "fec", "ibm", "ii", "iii", "iv", "naacp", "sec", "uaw", "usa", "vii",
]);

function capitalize(word) {
  if (/^\W*(gmbh|\d+(st|nd|rd|th))\W*$/.test(word)) return word.replace("gmbh", "GmbH");
  const letters = word.replace(/[^a-z]/g, "");
  const initials = INITIALS.has(letters) || /^\W*[a-z]&[a-z]\W*$/.test(word) || /^\W*at&t\W*$/.test(word) ||
    (/^[^aeiouy]{2,5}$/.test(letters) && !ABBREVIATIONS.has(letters) && !/['’.]\w/.test(word));
  if (initials) return word.toUpperCase();
  return word
    .replace(/[a-z]/, (c) => c.toUpperCase())                        // the first letter, past any bracket
    .replace(/^(\W*[ODL]['’])([a-z])/, (_, o, c) => o + c.toUpperCase()) // O'Connor, but not Nat'l
    .replace(/^(\W*Mc)(.)/, (_, mc, c) => mc + c.toUpperCase());
}

export function caseTitle(name) {
  if (!name) return "(untitled case)";
  // Oyez and CourtListener write names normally; lowercasing those would spoil FCC and PepsiCo.
  // SCDB's capitals come with stray lowercase ("Ex parte BAIN"), so compare whole words.
  const words = name.split(/\s+/).filter((w) => !/^(ex|in|matter)$/i.test(w));
  const normal = words.filter((w) => /^\W*[A-Z][a-z]{2}/.test(w)).length;
  const shouted = words.filter((w) => /^\W*[A-Z'’]{4}/.test(w)).length;
  if (normal > 0 && normal >= shouted) return name.trim().replace(/\s+/g, " ");
  return name
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .map((w, i) => {
      if (w === "v." || w === "vs." || w === "versus") return "v.";
      if (/^([a-z]\.)+$/.test(w)) return w.toUpperCase(); // u.s., n.l.r.b.
      if ((SMALL_WORDS.has(w.replace(/[,;:)]+$/, "")) || /^(&c|'n)\b/.test(w)) && i !== 0) return w;
      // hyphenated names (Miller-El), but not co-partners, ex-officio, 200-ft. or Latter-day
      if (/^\W*(co|ex|re|\d+)-|^latter-/.test(w)) return capitalize(w);
      return w.split("-").map(capitalize).join("-");
    })
    .join(" ");
}

export const pct = (x, digits = 0) =>
  x == null ? "—" : (x * 100).toFixed(digits) + "%";

export const label = (token) =>
  token == null ? null : String(token).replaceAll("-", " ");

export function fmtDate(iso) {
  if (!iso) return null;
  const [y, m, d] = String(iso).split("-").map(Number);
  if (!y || !m || !d) return String(iso);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString("en-US", {
    year: "numeric", month: "long", day: "numeric", timeZone: "UTC",
  });
}

export const num = (n) => (n == null ? "—" : n.toLocaleString("en-US"));
/** A number with its word: "1 case", "2 cases". */
export const count = (n, word) => `${num(n)} ${word}${n === 1 ? "" : "s"}`;

/** Base-aware internal URL (GitHub Pages serves under /JUDGMENT/). */
export const url = (p) =>
  import.meta.env.BASE_URL.replace(/\/$/, "") + p;
