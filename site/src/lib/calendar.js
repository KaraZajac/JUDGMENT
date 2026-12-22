// When the Court hears its next cases, worked out from the docket's argument dates.

const utc = (iso) => new Date(`${iso}T00:00:00Z`);
const show = (iso, options) => utc(iso).toLocaleDateString("en-US", { timeZone: "UTC", ...options });

/** The first Monday in October, when a term opens (YYYY-MM-DD). */
function opening(year) {
  const weekday = utc(`${year}-10-01`).getUTCDay();
  return `${year}-10-0${1 + ((8 - weekday) % 7)}`;
}

/** The argument dates still ahead of `today` (YYYY-MM-DD): how many are set, and what to say about the next one. */
export function nextArguments(cases, today) {
  const ahead = cases.map((c) => String(c.dates?.scheduled_argument ?? "")).filter((d) => d >= today).sort();
  const day = { year: "numeric", month: "short", day: "numeric" };
  if (ahead.length > 0) {
    const same = ahead.filter((d) => d === ahead[0]).length;
    return { set: ahead.length, label: "Next arguments", value: show(ahead[0], day),
             sub: `${show(ahead[0], { weekday: "long" })} · ${same} ${same === 1 ? "case" : "cases"}` };
  }
  // Nothing is set over the summer, but the opening day is known.
  const opens = opening(today.slice(0, 4));
  if (today >= `${today.slice(0, 4)}-05-01` && today <= opens) {
    return { set: 0, label: "Arguments resume", value: show(opens, day), sub: `Monday · OT${opens.slice(0, 4)} opens` };
  }
  return { set: 0, label: "Next arguments", value: "Not set", sub: "no argument dates ahead yet" };
}
