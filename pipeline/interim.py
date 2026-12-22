"""Provisional current-term ingest: Oyez + CourtListener -> data/cases/<term>/.

SCDB is released annually (~October), so the term that just ended is invisible to
the canonical dataset for months. This module fills the gap with *provisional*
case records carrying only source-verifiable facts:

- spine: Oyez (api.oyez.org) — decided merits cases with per-justice votes,
  opinion authorship, joins, party names, vote counts, and timeline dates
- supplement: CourtListener search (free tier) — decided SCOTUS opinions Oyez
  does not list (e.g. signed emergency-docket opinions), as thin records, plus
  citations for matched cases

It also keeps data/docket/, the cases waiting for a decision. Those come from Oyez and
from the Court's own list of granted cases, because Oyez can be months late.

Provisional records are marked `provisional: true`, use docket-derived ids
(`2025-d24-539`) rather than SCDB caseIds, and carry NO SCDB coding (no issue,
direction, disposition, or formal vote typology beyond majority/dissent).
They exist to be replaced: once an SCDB release covers the term, this module
skips it and `pipeline.build` regenerates the term canonically.

`pipeline.build` deletes all of data/cases/, so re-run this after every build:

    python3 -m pipeline.download && python3 -m pipeline.build
    python3 -m pipeline.interim      # provisional gap terms (cached; --refresh to refetch)
    python3 -m pipeline.aggregates   # term rollups, incl. provisional terms

The CourtListener search needs COURTLISTENER_TOKEN (its v4 API answers
anonymous requests with 401); without it the supplement is skipped. Its pages
count against the account's 125 requests a day (see pipeline/courtlistener.py).
"""

import datetime
import html
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zlib
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo

import yaml

from . import _env  # noqa: F401  (loads .env: COURTLISTENER_TOKEN etc.)
from . import courtlistener as cl
from .build import DATA, SOURCES, dump_yaml, put
from .dockets import closed_cases, decided_cases, docket_slug

CACHE = SOURCES / "interim"
COURT = "https://www.supremecourt.gov"
UA = "JUDGMENT-pipeline/0.1 (academic research)"
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"  # supremecourt.gov blocks bot UAs
ET = ZoneInfo("America/New_York")
SET_FOR_ARGUMENT_RE = re.compile(
    r"SET FOR ARGUMENT on\s+\w+,\s+(\w+ \d{1,2}, \d{4})", re.IGNORECASE)
# Entries on the Court's own docket that end a case. Matched from the start of the
# entry: a question presented can also say "dismissed" or "affirmed".
DISMISSED_RE = re.compile(
    r"(?:case|petition|appeal|(?:the )?writ of certiorari)(?: is)? dismissed\b", re.IGNORECASE)
RULED_RE = re.compile(
    r"judgment(?: and mandate)? issued\b|adjudged to be\b"
    r"|(?:petition granted\. )?judgment (?:reversed|affirmed|vacated)\b", re.IGNORECASE)
GRANTED_RE = re.compile(
    r"petition granted\b|probable jurisdiction noted\b"
    r"|.{0,120}\bpetition for a writ of certiorari(?: before judgment)?,?(?: is)? granted\b", re.IGNORECASE)
# Both halves of a consolidated pair say this, naming the first
LEAD_RE = re.compile(r"reflected on the docket of No\. (\d\d-\d+)")

# Oyez member identifier -> SCDB justiceName mnemonic. Extend when the bench changes;
# unknown identifiers pass through raw and are reported.
OYEZ_MNEMONIC = {
    "john_g_roberts_jr": "JGRoberts",
    "clarence_thomas": "CThomas",
    "samuel_a_alito_jr": "SAAlito",
    "sonia_sotomayor": "SSotomayor",
    "elena_kagan": "EKagan",
    "neil_gorsuch": "NMGorsuch",
    "brett_m_kavanaugh": "BMKavanaugh",
    "amy_coney_barrett": "ACBarrett",
    "ketanji_brown_jackson": "KBJackson",
}

unknown_members = set()


# ---------------------------------------------------------------- fetching

def fetch_json(url, cache_name, refresh=False, headers=None):
    CACHE.mkdir(parents=True, exist_ok=True)
    cached = CACHE / cache_name
    if cached.exists() and not refresh:
        return json.loads(cached.read_text(encoding="utf-8"))
    req_headers = {"User-Agent": UA, "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    # one slow response must not kill a several-hundred-request chain (the
    # 2026-07-06 weekly refresh died on a single Oyez read timeout): retry
    # transient failures with backoff before letting the error propagate
    for attempt, backoff in enumerate((2, 5, 10), start=1):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                payload = json.load(resp)
            break
        except (HTTPError, URLError, TimeoutError) as e:
            if isinstance(e, HTTPError) and e.code == 404:
                raise  # missing is a fact, not a flake
            if attempt == 3:
                raise
            print(f"  retry {attempt} after {type(e).__name__}: {url[:80]}")
            time.sleep(backoff)
    cached.write_text(json.dumps(payload), encoding="utf-8")
    time.sleep(0.2)  # be polite to free APIs
    return payload


def oyez_term_stubs(term, refresh):
    listing = fetch_json(
        f"https://api.oyez.org/cases?filter=term:{term}&per_page=300",
        f"oyez-term-{term}.json", refresh)
    return [s for s in listing
            if (s.get("docket_number") or "").strip() and s.get("href")]


def _is_decided(stub):
    return any(t and t.get("event") == "Decided" for t in (stub.get("timeline") or []))


def oyez_detail(term, stub, refresh):
    docket = stub["docket_number"].strip()
    return fetch_json(stub["href"], f"oyez-case-{term}-{docket_slug(docket)}.json",
                      refresh)


def oyez_decided_cases(term, refresh):
    """Oyez term list filtered to cases with a Decided event, with full details."""
    return [oyez_detail(term, s, refresh)
            for s in oyez_term_stubs(term, refresh) if _is_decided(s)]


def cl_search(term, refresh):
    """CourtListener v4 search: published SCOTUS opinion clusters in the term window."""
    start, end = f"{term}-10-01", f"{term + 1}-09-30"
    params = urllib.parse.urlencode({
        "type": "o", "court": "scotus", "order_by": "dateFiled desc",
        "filed_after": start, "filed_before": end,
    })
    url = f"{cl.API}/search/?{params}"
    # Authenticated, and counted against the account's daily allowance by
    # pipeline.courtlistener: CourtListener stopped serving these searches
    # anonymously (HTTP 401). Each page is one request.
    results, page = [], 0
    while url and page < 12:
        try:
            payload = cl.get(url, f"cl-search-{term}-p{page}.json", refresh)
        except (cl.Exhausted, OSError, ValueError) as e:
            print(f"  CL search stopped at page {page}: {e}")
            break
        results.extend(payload.get("results") or [])
        url = payload.get("next")
        page += 1
    # client-side window filter (belt and suspenders) + dedupe by docket,
    # preferring the shortest case name (revision clusters carry suffixed names)
    by_docket = {}
    for r in results:
        d = (r.get("docketNumber") or "").strip()
        filed = r.get("dateFiled") or ""
        if not d or not (start <= filed <= end):
            continue
        prev = by_docket.get(d)
        if prev is None or len(r.get("caseName") or "") < len(prev.get("caseName") or ""):
            by_docket[d] = r
    return by_docket


# ---------------------------------------------------------------- mapping

def case_id(term, docket):
    return f"{term}-d{docket_slug(docket)}"


def ts_to_date(ts):
    if not ts:
        return None
    return datetime.datetime.fromtimestamp(int(ts), tz=ET).date().isoformat()


def timeline_dates(detail):
    dates = {}
    for entry in detail.get("timeline") or []:
        if not entry:
            continue
        event = (entry.get("event") or "").lower()
        ts = (entry.get("dates") or [None])[0]
        iso = ts_to_date(ts)
        if not iso:
            continue
        if event == "granted":
            dates.setdefault("granted", iso)
        elif event == "argued":
            dates.setdefault("argued", iso)
        elif event == "reargued":
            dates.setdefault("reargued", iso)
        elif event == "decided":
            dates["decided"] = iso
    return dates


def mnemonic_for(member):
    ident = (member or {}).get("identifier") or ""
    if ident in OYEZ_MNEMONIC:
        return OYEZ_MNEMONIC[ident]
    name = (member or {}).get("name") or ident or "unknown"
    unknown_members.add(name)
    return name


def map_votes(decision):
    """Oyez decision.votes -> (votes list, majority_author).

    Coarse by design: majority/dissent only, plus authorship and joins.
    Oyez concurrences are split regular/special by whether the justice also
    joined the majority author's opinion (SCDB's own definition)."""
    votes_raw = decision.get("votes") or []
    majority_author = None
    for v in votes_raw:
        if (v.get("opinion_type") or "") in ("majority", "plurality"):
            majority_author = mnemonic_for(v.get("member"))
            break
    votes = []
    for v in votes_raw:
        side = (v.get("vote") or "").lower()
        entry = {"justice": mnemonic_for(v.get("member"))}
        opinion_type = (v.get("opinion_type") or "none").lower()
        joined = [mnemonic_for(m) for m in (v.get("joining") or []) if m]
        if side == "majority":
            if opinion_type == "concurrence":
                entry["vote"] = ("regular-concurrence"
                                 if majority_author and majority_author in joined
                                 else "special-concurrence")
            else:
                entry["vote"] = "majority"
            entry["in_majority"] = True
        elif side == "minority":
            entry["vote"] = "dissent"
            entry["in_majority"] = False
        else:
            entry["participated"] = False
            votes.append(entry)
            continue
        if opinion_type != "none":
            entry["opinion"] = "wrote"
        put(entry, "joined", joined)
        votes.append(entry)
    return votes, majority_author


def oyez_citation(detail):
    cit = detail.get("citation") or {}
    vol, page = cit.get("volume"), cit.get("page")
    if vol and page:
        return f"{vol} U.S. {page}"
    return None


def cl_citations(cl_row):
    """CourtListener search `citation` is a list of cite strings."""
    out = {}
    for c in cl_row.get("citation") or []:
        if not isinstance(c, str):
            continue
        if " U.S. " in c and "us" not in out:
            out["us"] = c
        elif " S. Ct. " in c and "sct" not in out:
            out["sct"] = c
        elif " L. Ed. " in c and "led" not in out:
            out["led"] = c
    if cl_row.get("lexisCite"):
        out.setdefault("lexis", cl_row["lexisCite"])
    return out


def party_fields(detail):
    """first/second party + labels -> petitioner/respondent names where labels say so."""
    first, second = detail.get("first_party"), detail.get("second_party")
    fl = (detail.get("first_party_label") or "").lower()
    sl = (detail.get("second_party_label") or "").lower()
    parties = {}
    pet_words = ("petitioner", "appellant", "plaintiff")
    if any(w in fl for w in pet_words) or "respondent" in sl or "appellee" in sl:
        put(parties, "petitioner_name", first)
        put(parties, "respondent_name", second)
    elif any(w in sl for w in pet_words) or "respondent" in fl:
        put(parties, "petitioner_name", second)
        put(parties, "respondent_name", first)
    else:
        put(parties, "first_party", first)
        put(parties, "second_party", second)
    return parties


def winning_token(decision, parties):
    winner = (decision.get("winning_party") or "").strip()
    if not winner:
        return None, None
    w = winner.casefold()
    pet = (parties.get("petitioner_name") or "").casefold()
    res = (parties.get("respondent_name") or "").casefold()
    if pet and (w in pet or pet in w):
        return "petitioner", None
    if res and (w in res or res in w):
        return "respondent", None
    return None, winner


DECISION_TYPE_MAP = {
    "majority opinion": "opinion-of-the-court",
    "plurality opinion": "judgment-of-the-court",
    "equally divided": "equally-divided",
}


def build_from_oyez(term, detail, cl_by_docket):
    docket = (detail.get("docket_number") or "").strip()
    cid = case_id(term, docket)
    dates = timeline_dates(detail)
    decision = (detail.get("decisions") or [{}])[0] or {}
    votes, majority_author = map_votes(decision)
    parties = party_fields(detail)
    win_token, win_name = winning_token(decision, parties)

    cl_row = cl_by_docket.pop(docket, None)
    sources = ["oyez"] + (["courtlistener"] if cl_row else [])

    case = {
        "id": cid,
        "name": detail.get("name"),
        "term": term,
        "provisional": True,
        "sources": sources,
    }
    put(case, "docket", docket)

    citation = cl_citations(cl_row) if cl_row else {}
    citation.setdefault("us", oyez_citation(detail))
    put(case, "citation", {k: v for k, v in citation.items() if v})
    put(case, "dates", dates)

    dec = {}
    dtype = (decision.get("decision_type") or "").lower()
    if dtype == "per curiam":
        dec["type"] = "per-curiam-argued" if dates.get("argued") else "per-curiam-no-argument"
    else:
        put(dec, "type", DECISION_TYPE_MAP.get(dtype))
    put(dec, "winning_party", win_token)
    put(dec, "winning_party_name", win_name)
    maj, mnr = decision.get("majority_vote"), decision.get("minority_vote")
    if isinstance(maj, int) and isinstance(mnr, int) and (maj or mnr):
        dec["majority_votes"] = maj
        dec["minority_votes"] = mnr
    put(case, "decision", dec)

    lower = detail.get("lower_court") or {}
    if isinstance(lower, dict) and lower.get("name"):
        case["lower_court"] = {"name": lower["name"]}
    put(case, "parties", parties)
    put(case, "question", strip_html(detail.get("question")))
    href = detail.get("href") or ""
    put(case, "oyez_url", href.replace("api.oyez.org", "www.oyez.org") or None)
    if majority_author:
        case["opinions"] = {"majority_author": majority_author}
    put(case, "votes", votes)
    return case


def court_file(url, cache_name, refresh):
    """A PDF from supremecourt.gov, as bytes. Raises OSError if it can't be had."""
    CACHE.mkdir(parents=True, exist_ok=True)
    cached = CACHE / cache_name
    if cached.exists() and not refresh:
        return cached.read_bytes()
    for wait in (0, 5, 20):
        time.sleep(wait)
        try:
            request = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
            with urllib.request.urlopen(request, timeout=60) as resp:
                data = resp.read()
            break
        except OSError as e:
            if wait == 20 or getattr(e, "code", None) == 404:
                raise
    cached.write_bytes(data)
    time.sleep(0.2)
    return data


def court_list(term, refresh):
    """Docket numbers on the Court's own list of the cases granted for a term, or None if it
    can't be read. The Court updates it within days, while Oyez took 135 to list Jouppi v.
    Alaska, the day after its argument. The numbers come from the list's links to each
    question presented; a new companion case may not have one yet."""
    try:
        pdf = court_file(f"{COURT}/orders/{term % 100:02d}grantednotedlist.pdf", f"granted-{term}.pdf", refresh)
    except OSError as e:
        if getattr(e, "code", None) == 404:
            return []  # next term's isn't out yet
        print(f"  term {term}: no answer for the Court's list of granted cases ({type(e).__name__})")
        return None
    parts = [pdf]
    for m in re.finditer(rb"stream\r?\n", pdf):
        try:
            parts.append(zlib.decompressobj().decompress(pdf[m.end():]))
        except zlib.error:
            pass  # an image or a font
    numbers = {(int(year), int(number)) for part in parts
               for year, number in re.findall(rb"/qp/(\d\d)-(\d{5})qp\.pdf", part)}
    return [f"{year:02d}-{number}" for year, number in sorted(numbers)]


def scotus_docket(docket, refresh):
    """Official per-docket JSON (proceedings and orders) from supremecourt.gov."""
    url = f"{COURT}/RSS/Cases/JSON/{urllib.parse.quote(docket)}.json"
    try:
        return fetch_json(url, f"scotus-docket-{docket_slug(docket)}.json", refresh,
                          headers={"User-Agent": BROWSER_UA})
    except (HTTPError, URLError, TimeoutError, ValueError):
        return None


def iso_date(text, fmt):
    try:
        return datetime.datetime.strptime(" ".join((text or "").split()), fmt).date().isoformat()
    except ValueError:
        return None


def docket_events(docket_json):
    """What the Court's own docket says about a case, from its entries in order:
    `granted`, `scheduled` (latest argument date set), `argued`, and `dismissed` or
    `ruled` once it's over, each an ISO date, plus `how`, the text of the entry that
    ended it, and `lead`, the docket number that stands for a consolidated pair.
    The Court posts these the same day; Oyez can take weeks to mark an argument."""
    events = {}
    for entry in (docket_json or {}).get("ProceedingsandOrder") or []:
        text = " ".join((entry.get("Text") or "").split())
        day = iso_date(entry.get("Date"), "%b %d %Y")
        m = SET_FOR_ARGUMENT_RE.search(text)
        if m:
            put(events, "scheduled", iso_date(m.group(1), "%B %d, %Y"))
        elif re.match(r"argued\.", text, re.IGNORECASE):
            put(events, "argued", day)
        elif GRANTED_RE.match(text) and "granted" not in events:
            put(events, "granted", day)
        if m := LEAD_RE.search(text):
            events["lead"] = m[1]
        for kind, pattern in (("dismissed", DISMISSED_RE), ("ruled", RULED_RE)):
            # "Case dismissed under Rule 46.2 only as to petitioner X": the rest goes on
            if day and pattern.match(text) and not re.search(r"\bas to\b", text[:90]):
                events[kind], events["how"] = day, text[:120]
    return events


def strip_html(s):
    """Plain text. Inline tags just go, so "<em>in camera</em>?" keeps its question mark
    where it was; the others leave a space. Twice, because a few texts are escaped twice."""
    for _ in range(2):
        s = re.sub(r"</?(?:a|b|em|i|span|strong|sub|sup|u)\b[^>]*>", "", s or "", flags=re.IGNORECASE)
        s = html.unescape(re.sub(r"</?[a-zA-Z][^>]*>|<!--.*?-->", " ", s))
    return re.sub(r"\s+", " ", s).strip() or None


def build_pending(term, detail, events):
    """Granted/argued-but-undecided case -> data/docket/ record (a forecasting target)."""
    docket = (detail.get("docket_number") or "").strip()
    case = {
        "id": case_id(term, docket),
        "name": detail.get("name"),
        "term": term,
        "pending": True,
        "sources": ["oyez"],
    }
    put(case, "docket", docket)
    dates = timeline_dates(detail)
    if not dates.get("argued"):
        known = (("argued", events.get("argued")) if events.get("argued")
                 else ("scheduled_argument", events.get("scheduled")))
        if known[1]:
            dates[known[0]] = known[1]
            case["sources"].append("supremecourt.gov")
    if events.get("granted") and not dates.get("granted"):
        dates = {"granted": events["granted"], **dates}
    put(case, "dates", dates)
    lower = detail.get("lower_court") or {}
    if isinstance(lower, dict) and lower.get("name"):
        case["lower_court"] = {"name": lower["name"]}
    put(case, "parties", party_fields(detail))
    put(case, "question", strip_html(detail.get("question")))
    href = detail.get("href") or ""
    put(case, "oyez_url", href.replace("api.oyez.org", "www.oyez.org") or None)
    return case


def party(title):
    """The name from a docket's title: "Jennifer Davenport, Attorney General of New Jersey,
    et al., Petitioners" -> "Jennifer Davenport". "Simplot Company, LLC" stays whole."""
    title = re.sub(r",? (?:petitioner|respondent|appellant|appellee|applicant)s?$", "", " ".join((title or "").split()), flags=re.IGNORECASE)
    name, *rest = re.sub(r",? et al\.?$", "", title).split(", ")
    if rest and re.match(r"(?:Inc|Incorporated|LLC|L\.L\.C|LLP|L\.L\.P|LP|L\.P|Ltd|Corp|Co|N\.A|P\.C|S\.A|Jr|Sr|II|III|IV)\b", rest[0]):
        name += f", {rest[0]}"
    return name


def question_presented(link):
    """The question as the Court prints it, or None. `link` is the docket's QPLink."""
    name = (link or "").rsplit("/", 1)[-1]
    if not name:
        return None
    try:
        court_file(f"{COURT}/qp/{name}", name, refresh=False)
        text = subprocess.run(["pdftotext", str(CACHE / name), "-"],
                              capture_output=True, text=True, timeout=60).stdout
    except OSError:  # no such page yet, or no pdftotext here
        return None
    found = re.search(r"QUESTIONS? PRESENTED:?(.*?)(?:CERT\. GRANTED|CONSOLIDATED WITH|$)", text, re.DOTALL)
    question = " ".join(found[1].split()) if found else ""
    # some start with a page of background: "The question presented is as follows: Whether ..."
    return re.split(r"\bThe questions? presented (?:is|are)(?: as follows)?: ?", question)[-1] or question or None


def build_from_court(term, docket, court, events):
    """The same record for a case Oyez doesn't list yet, from the Court's own docket."""
    first, second = party(court.get("PetitionerTitle")), party(court.get("RespondentTitle"))
    case = build_pending(term, {
        "docket_number": docket, "name": " v. ".join(p for p in (first, second) if p),
        "first_party": first, "first_party_label": "Petitioner", "second_party": second,
        "lower_court": {"name": court.get("LowerCourt")},
        "question": html.escape(question_presented(court.get("QPLink")) or "")}, events)
    case["sources"] = ["supremecourt.gov"]
    case["court_url"] = f"{COURT}/docket/docketfiles/html/public/{docket}.html"
    return case


def build_from_cl(term, row, oyez=None):
    """Thin decided record from CourtListener search, enriched with Oyez case
    metadata (question, parties, grant date) when Oyez lists the case but has
    not yet coded the decision."""
    docket = (row.get("docketNumber") or "").strip()
    case = {
        "id": case_id(term, docket),
        "name": row.get("caseName"),
        "term": term,
        "provisional": True,
        "sources": ["courtlistener"] + (["oyez"] if oyez else []),
    }
    put(case, "docket", docket)
    put(case, "citation", cl_citations(row))
    dates = {}
    if oyez:
        put(dates, "granted", timeline_dates(oyez).get("granted"))
    put(dates, "argued", row.get("dateArgued"))
    put(dates, "reargued", row.get("dateReargued"))
    put(dates, "decided", row.get("dateFiled"))
    put(case, "dates", dates)
    if oyez:
        lower = oyez.get("lower_court") or {}
        if isinstance(lower, dict) and lower.get("name"):
            case["lower_court"] = {"name": lower["name"]}
        put(case, "parties", party_fields(oyez))
        put(case, "question", strip_html(oyez.get("question")))
        href = oyez.get("href") or ""
        put(case, "oyez_url", href.replace("api.oyez.org", "www.oyez.org") or None)
    return case


# ---------------------------------------------------------------- main

def target_terms():
    meta_path = DATA / "meta.yaml"
    if not meta_path.exists():
        raise SystemExit("data/meta.yaml missing — run `python3 -m pipeline.build` first")
    last_scdb = yaml.safe_load(meta_path.read_text())["counts"]["last_term"]
    today = datetime.date.today()
    current_ot = today.year if today.month >= 10 else today.year - 1
    return list(range(last_scdb + 1, current_ot + 1))


def ingest_decided(term, refresh):
    print(f"term {term}: fetching Oyez + CourtListener (cache: sources/interim/)")
    stubs = oyez_term_stubs(term, refresh)
    oyez_cases = [oyez_detail(term, s, refresh) for s in stubs if _is_decided(s)]
    # Oyez records not yet marked decided still enrich CL-only records
    oyez_undecided = {docket_slug(s["docket_number"].strip()): s
                      for s in stubs if not _is_decided(s)}
    cl_by_docket = cl_search(term, refresh)
    print(f"  {len(oyez_cases)} decided Oyez cases, "
          f"{len(cl_by_docket)} CL clusters in window")

    tdir = DATA / "cases" / str(term)
    tdir.mkdir(parents=True, exist_ok=True)
    written = skipped = 0

    records = [build_from_oyez(term, d, cl_by_docket) for d in oyez_cases]
    for row in cl_by_docket.values():
        stub = oyez_undecided.get(docket_slug((row.get("docketNumber") or "").strip()))
        oyez = oyez_detail(term, stub, refresh) if stub else None
        records.append(build_from_cl(term, row, oyez))

    for case in records:
        if not case.get("docket"):
            continue
        path = tdir / f"{case['id']}.yaml"
        if path.exists():
            existing = yaml.safe_load(path.read_text(encoding="utf-8"))
            if not existing.get("provisional"):
                skipped += 1  # canonical SCDB record wins, always
                continue
        dump_yaml(case, path)
        written += 1

    with_votes = sum(1 for r in records if r.get("votes"))
    print(f"  wrote {written} provisional case files "
          f"({with_votes} with per-justice votes); skipped {skipped} canonical")


def ingest_pending(term, refresh, leave_out, closed, known):
    """Granted/argued cases awaiting decision -> data/docket/<term>/ (wiped each run): the
    ones Oyez lists, then any others on the Court's own list. `leave_out` holds the docket
    slugs of cases that are already decided or listed for a later term. A case the Court's
    docket shows as over is left out too, and noted in `closed` if it was dismissed. When
    the Court's site doesn't answer, `closed` and `known` (docket slug -> the record from
    last time) say how things stood. Returns the slugs written."""
    tdir = DATA / "docket" / str(term)
    shutil.rmtree(tdir, ignore_errors=True)
    written, seen, argued, over = set(), set(), 0, 0

    def settled(docket, events, name):
        """Whether the case is over, or was joined to another whose docket stands for both."""
        nonlocal over
        if events.get("lead", docket) != docket:
            print(f"  left out {docket}: consolidated with {events['lead']}")
            return True
        if "dismissed" not in events and "ruled" not in events:
            return False
        over += 1
        if "ruled" not in events:
            closed[docket_slug(docket)] = {"id": case_id(term, docket), "name": (name or "").strip(),
                                           "ended": events["dismissed"], "how": events["how"]}
        print(f"  left out {docket}: {events['how'][:70]}")
        return True

    def write(case):
        nonlocal argued
        tdir.mkdir(parents=True, exist_ok=True)
        dump_yaml(case, tdir / f"{case['id']}.yaml")
        written.add(docket_slug(case["docket"]))
        argued += bool((case.get("dates") or {}).get("argued"))

    for stub in oyez_term_stubs(term, refresh):
        docket = stub["docket_number"].strip()
        slug = docket_slug(docket)
        # Oyez keeps some decided cases open indefinitely: companions decided under
        # another docket, and summary reversals, which it also lists a second time
        if _is_decided(stub) or slug in leave_out or slug in seen:
            continue
        seen.add(slug)
        court = scotus_docket(docket, refresh)
        events = docket_events(court)
        if court is None:
            if slug in closed:
                continue
            dates = known.get(slug, {}).get("dates") or {}
            for event, date in (("granted", "granted"), ("argued", "argued"), ("scheduled", "scheduled_argument")):
                put(events, event, dates.get(date))
        detail = oyez_detail(term, stub, refresh)
        if not settled(docket, events, detail.get("name")):
            write(build_pending(term, detail, events))

    from_oyez = len(written)
    listed = court_list(term, refresh)
    if listed is None:
        listed = [case["docket"] for case in known.values()
                  if case["term"] == term and case["sources"] == ["supremecourt.gov"]]
    for docket in listed:
        slug = docket_slug(docket)
        if slug in leave_out or slug in seen:
            continue
        court = scotus_docket(docket, refresh)
        if court is None:
            if slug in known and slug not in closed:
                write(known[slug])
            continue
        events = docket_events(court)
        case = build_from_court(term, docket, court, events)
        if not settled(docket, events, case["name"]):
            write(case)
    print(f"term {term}: {len(written)} pending docket cases ({argued} argued, awaiting "
          f"decision; {over} over per supremecourt.gov; {len(written) - from_oyez} not on Oyez yet) "
          f"-> data/docket/{term}/")
    return written


def main():
    refresh = "--refresh" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    decided_terms = [int(a) for a in args] if args else target_terms()

    for term in decided_terms:
        ingest_decided(term, refresh)

    # Pending docket: the current OT, grants already stacked for the next one, and last
    # term's, in case Oyez hasn't moved a held-over case yet. Newest first, so a case
    # listed twice is kept once, under its latest id.
    today = datetime.datetime.now(ET).date()
    current_ot = today.year if today.month >= 10 else today.year - 1
    leave_out, closed = set(decided_cases(current_ot - 2)), closed_cases()
    known = {}
    for path in sorted((DATA / "docket").glob("[0-9]*/*.yaml")):
        case = yaml.safe_load(path.read_text(encoding="utf-8"))
        known[docket_slug(case.get("docket"))] = case
    terms = (current_ot + 1, current_ot, current_ot - 1)
    for term in terms:
        leave_out |= ingest_pending(term, refresh, leave_out, closed, known)
    for tdir in (DATA / "docket").iterdir():
        if tdir.name.isdigit() and int(tdir.name) not in terms:
            shutil.rmtree(tdir)
    if closed:
        path = DATA / "docket" / "closed.yaml"
        path.write_text("# Granted cases that ended without a ruling, by docket number.\n"
                        "# Written by pipeline.interim from supremecourt.gov's dockets.\n"
                        + yaml.safe_dump(closed, sort_keys=True, allow_unicode=True, width=110),
                        encoding="utf-8")

    if not decided_terms:
        print("note: SCDB already covers all completed terms; only the docket was refreshed.")

    if unknown_members:
        print(f"  WARNING: unmapped Oyez members kept as raw names: {sorted(unknown_members)}")
        print("  -> add them to OYEZ_MNEMONIC in pipeline/interim.py")


if __name__ == "__main__":
    main()
