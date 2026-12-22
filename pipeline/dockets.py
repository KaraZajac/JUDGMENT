"""Recognizing a case by its docket number, because case ids change.

A pending case is `2026-d25-459`. Its provisional decided record keeps that id, but
the SCDB record that replaces it a year later is `2026-014`, and a case carried into
a new term gets a new id too. Code that matched on ids lost track at both moves:
decided cases stayed on the pending list, forecasts lost their hand-codes and their
results, and the excluded-forecast record emptied (found 2026-12). The docket number
never changes, so anything that has to know a case across those moves asks here.
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def docket_slug(docket):
    return re.sub(r"[^a-z0-9]+", "-", str(docket or "").lower()).strip("-")


def slug_of_id(case_id):
    """'2026-d25-459' -> '25-459'. None for an SCDB id, which doesn't carry the docket."""
    term, sep, slug = str(case_id).partition("-d")
    return slug if sep and term.isdigit() and slug else None


def decided_cases(first_term, data=DATA):
    """docket slug -> {"id", "decided", "path"} for every decided case from first_term
    on, including companions decided by another docket's opinion."""
    found = {}
    for tdir in sorted((data / "cases").iterdir()):
        if not tdir.name.isdigit() or int(tdir.name) < first_term:
            continue
        for path in sorted(tdir.glob("*.yaml")):
            case = yaml.load(path.read_text(encoding="utf-8"), Loader=Loader)
            slug = docket_slug(case.get("docket"))
            if slug:
                found[slug] = {"id": case["id"], "path": path,
                               "decided": (case.get("dates") or {}).get("decided")}
    consolidations = data / "consolidations.yaml"
    if consolidations.exists():
        for companions in (yaml.safe_load(consolidations.read_text(encoding="utf-8")) or {}).values():
            for companion, lead in companions.items():
                if slug_of_id(lead) in found:
                    found.setdefault(companion, found[slug_of_id(lead)])
    return found


def closed_cases(data=DATA):
    """docket slug -> {"id", "name", "ended", "how"} for granted cases that ended
    without a ruling (data/docket/closed.yaml, written by pipeline.interim)."""
    path = data / "docket" / "closed.yaml"
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}
