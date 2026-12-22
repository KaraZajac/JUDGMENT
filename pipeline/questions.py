"""Harvest question-presented text for the historical corpus -> data/text/.

The question presented is fixed when certiorari is granted, so unlike SCDB's
post-hoc issue coding it is genuinely knowable pre-decision — a legitimate
forecasting feature. Source: Oyez case records (solid coverage of argued cases
since the mid-1950s; earlier terms are spotty and simply yield fewer matches).
Oyez's facts/conclusion narratives are deliberately NOT harvested — they are
editor-written, often post-decision, and would leak.

Joins to SCDB caseIds by (term, normalized docket), checked against the name and
decision day (dockets.same_case). Fetches share the sources/interim/ cache with
pipeline.interim, so re-runs and interim runs never refetch the same case.

Only the terms asked for are replaced in the file, and a term that can't be fetched
completely keeps what it had. models.yearly runs this for each new SCDB term.

  python3 -m pipeline.questions                         # every term since 1946 (~1h uncached)
  python3 -m pipeline.questions --start 2025 --end 2025 # just this one
"""

import argparse
import datetime
from urllib.error import HTTPError, URLError

import yaml

from .build import DATA, SOURCES, clean, read_rows, to_date, to_int
from .dockets import Loader, docket_slug, same_case
from .interim import oyez_detail, oyez_term_stubs, strip_html


def scdb_cases():
    """(term, normalized docket) -> {id, name, decided}, from the modern case-centered file."""
    manifest = yaml.safe_load((SOURCES / "manifest.yaml").read_text())
    out = {}
    for row in read_rows(manifest["files"]["modern_case"]):
        cid = clean(row.get("caseId"))
        term = to_int(row.get("term"))
        docket = clean(row.get("docket"))
        if cid and term is not None and docket:
            out[(term, docket_slug(docket))] = {
                "id": cid, "name": clean(row.get("caseName")), "decided": to_date(row.get("dateDecision"))}
    return out


def on_file():
    """caseId -> question, as last written."""
    path = DATA / "text" / "questions.yaml"
    if not path.exists():
        return {}
    return (yaml.load(path.read_text(encoding="utf-8"), Loader=Loader) or {}).get("questions") or {}


def of_term(term, scdb):
    """caseId -> question for one term. Raises if Oyez doesn't answer."""
    found = {}
    for stub in oyez_term_stubs(term, refresh=False):
        case = scdb.get((term, docket_slug(stub["docket_number"])))
        if case is None or not same_case(stub, case["name"], case["decided"]):
            continue
        try:
            detail = oyez_detail(term, stub, refresh=False)
            if not same_case(detail, case["name"], case["decided"]):
                # two cases with one docket number share a saved file, and this is the other's
                detail = oyez_detail(term, stub, refresh=True)
            q = strip_html(detail.get("question"))
        except HTTPError as e:
            if e.code != 404:
                raise
            continue
        if q and len(q) > 40:  # empty/stub questions carry no signal
            found[case["id"]] = q
    return found


def harvest(first, last=None):
    scdb, questions = scdb_cases(), on_file()
    for term in range(first, (last or max(t for t, _ in scdb)) + 1):
        try:
            found = of_term(term, scdb)
        except (HTTPError, URLError, TimeoutError, ValueError) as e:
            print(f"  term {term}: {type(e).__name__}, so it keeps what's on file; run it again later", flush=True)
            continue
        questions = {cid: q for cid, q in questions.items() if not cid.startswith(f"{term}-")} | found
        print(f"  term {term}: {len(found)} questions for {sum(t == term for t, _ in scdb)} cases", flush=True)

    decades = {}
    for (term, _), case in scdb.items():
        d = decades.setdefault(term // 10 * 10, [0, 0])
        d[0] += case["id"] in questions
        d[1] += 1
    dest = DATA / "text"
    dest.mkdir(exist_ok=True)
    payload = {
        "generated": datetime.datetime.now(datetime.timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "Oyez question presented (api.oyez.org), joined by term+docket; "
                  "cert-stage text, safe as a pre-decision feature",
        "coverage_by_decade": {f"{d}s": f"{v[0]}/{v[1]}" for d, v in sorted(decades.items())},
        "questions": dict(sorted(questions.items())),
    }
    with open(dest / "questions.yaml", "w", encoding="utf-8") as f:
        yaml.dump(payload, f, sort_keys=False, allow_unicode=True, width=110)
    print(f"wrote data/text/questions.yaml: {len(questions):,} questions")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=1946)
    ap.add_argument("--end", type=int, default=None)
    args = ap.parse_args()
    harvest(args.start, args.end)


if __name__ == "__main__":
    main()
