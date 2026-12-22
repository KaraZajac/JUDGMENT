"""Cert-grant dates from the Oyez case-detail cache -> data/timing/<term>.yaml.

SCDB records argument and decision dates but not cert-grant dates. The
oral-argument harvest (pipeline.oral_args) already caches the full Oyez case
detail — timeline included — for every argued case it touches, so grant
dates come from disk, no network. Coverage is honest about the source:
Oyez's "Granted" timeline event is dependable from the mid-2000s onward and
sparse before (~7% pre-2000); the site's timeline renders whatever exists.

Output: data/timing/<term>.yaml — {case_id: 'YYYY-MM-DD'} for cases whose
own record lacks dates.granted (provisional records already carry it).

  python3 -m pipeline.timing            # all cached terms
  python3 -m pipeline.timing 2025       # only these terms

Naming the terms matters where the cache is partial, as on the weekly job's machine:
a term is written from whatever is cached for it.
"""

import datetime
import gzip
import json
import sys
from zoneinfo import ZoneInfo

import yaml

from .build import DATA, SOURCES, dump_yaml
from .dockets import Loader, docket_slug, same_case

CACHE = SOURCES / "oral-args"
ET = ZoneInfo("America/New_York")


def granted_date(detail):
    for e in detail.get("timeline") or []:
        if e and e.get("event") == "Granted":
            ts = (e.get("dates") or [None])[0]
            if ts:
                return datetime.datetime.fromtimestamp(
                    int(ts), tz=ET).date().isoformat()
    return None


def possible(granted, case):
    """Oyez has typos: a grant after the argument, or nine years before it. Only original
    cases, which the Court tries itself, really take more than a couple of years."""
    dates = case.get("dates") or {}
    first = min(d for d in (dates.get("argued"), dates.get("decided"), "9999-12-31") if d)
    days = (datetime.date.fromisoformat(first) - datetime.date.fromisoformat(granted)).days
    return 0 <= days < 1000 or (days > 0 and "orig" in str(case.get("docket")).lower())


def main(terms=()):
    if not CACHE.exists():
        raise SystemExit("no sources/oral-args cache — run pipeline.oral_args first")
    out_root = DATA / "timing"
    out_root.mkdir(exist_ok=True)
    terms_written = entries = 0
    by_term = {}
    for f in sorted(CACHE.glob("case-*.json.gz")):
        stem = f.name[len("case-"):-len(".json.gz")]
        term, dslug = stem.split("-", 1)
        by_term.setdefault(int(term), []).append((dslug, f))
    for term, files in sorted(by_term.items()):
        if terms and term not in terms:
            continue
        tdir = DATA / "cases" / str(term)
        if not tdir.exists():
            continue
        ours = {}
        for cf in tdir.glob("*.yaml"):
            case = yaml.load(cf.read_text(encoding="utf-8"), Loader=Loader)
            if case.get("docket") and not (case.get("dates") or {}).get("granted"):
                ours[docket_slug(str(case["docket"]))] = case
        grants = {}
        for dslug, f in files:
            case = ours.get(dslug)
            if not case:
                continue
            try:
                detail = json.load(gzip.open(f, "rt", encoding="utf-8"))
            except Exception:
                continue
            g = granted_date(detail)
            if g and possible(g, case) and same_case(detail, case.get("name"), (case.get("dates") or {}).get("decided")):
                grants[case["id"]] = g
        if grants:
            dump_yaml(dict(sorted(grants.items())), out_root / f"{term}.yaml")
            terms_written += 1
            entries += len(grants)
    print(f"wrote {entries:,} grant dates across {terms_written} terms -> data/timing/")


if __name__ == "__main__":
    main([int(t) for t in sys.argv[1:]])
