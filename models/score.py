"""Score issued forecasts against decided outcomes.

Forecast files under data/forecasts/ are the preregistration record, with every
version in the git history; this module compares them with decided case records and
writes data/forecasts/scorecard.yaml. A forecast is matched to its result by docket
number, because case ids change (see pipeline/dockets.py).

Outcome resolution, strictest source first:
- canonical SCDB record: disposition token in the reverse family vs "affirmed"
- provisional record: decision.winning_party == petitioner as a reversal proxy
  (flagged `basis: winning-party-proxy`); records with neither are unscoreable

Per-justice scoring uses the decided record's in_majority flags: a justice
voted to reverse iff (in majority) == (case reversed).

  .venv/bin/python -m models.score            # score + write scorecard
  .venv/bin/python -m models.score --selftest # exercise the scoring logic
"""

import argparse
import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from pipeline.dockets import closed_cases, decided_cases, slug_of_id

ROOT = Path(__file__).resolve().parent.parent
FORECASTS = ROOT / "data" / "forecasts"
ET = ZoneInfo("America/New_York")

REVERSE_TOKENS = {
    "reversed", "reversed-and-remanded", "vacated-and-remanded", "vacated",
    "affirmed-and-reversed-in-part", "affirmed-and-reversed-in-part-and-remanded",
}
AFFIRM_TOKENS = {"affirmed"}


def outcome_of(case):
    """(reversed: bool, basis: str) or (None, reason)."""
    dec = case.get("decision") or {}
    dispo = dec.get("disposition")
    if isinstance(dispo, str):
        if dispo in REVERSE_TOKENS:
            return True, "scdb-disposition" if not case.get("provisional") else "provisional-disposition"
        if dispo in AFFIRM_TOKENS:
            return False, "scdb-disposition" if not case.get("provisional") else "provisional-disposition"
    winner = dec.get("winning_party")
    if winner == "petitioner":
        return True, "winning-party-proxy"
    if winner == "respondent":
        return False, "winning-party-proxy"
    return None, "no scoreable outcome"


def registered_too_late(forecast, case):
    """Preregistration guard: a forecast written on or after decision day was not an
    ex-ante prediction, so it stays out of the track record. Decision day is a day in
    Washington. Same-day used to pass, on the assumption that forecasts are written
    before the Court rules at 10 a.m., but GitHub often starts the job hours late."""
    decided = str((case.get("dates") or {}).get("decided") or "")
    try:
        written = datetime.datetime.fromisoformat(str(forecast.get("generated")))
    except ValueError:
        return False
    return bool(decided) and written.astimezone(ET).date().isoformat() >= decided


def score_justices(forecast, case, case_reversed):
    """Brier + hits over justices with a decided in_majority flag."""
    actual = {}
    for v in case.get("votes") or []:
        if isinstance(v.get("in_majority"), bool):
            actual[v["justice"]] = v["in_majority"] == case_reversed
    rows, hits, brier = [], 0, 0.0
    for v in forecast.get("votes") or []:
        jn = v["justice"]
        if jn not in actual:
            continue
        y = 1.0 if actual[jn] else 0.0
        p = float(v["p_reverse"])
        rows.append({"justice": jn, "p_reverse": p, "voted_reverse": actual[jn],
                     "hit": (p >= 0.5) == actual[jn]})
        hits += (p >= 0.5) == actual[jn]
        brier += (p - y) ** 2
    if not rows:
        return None
    return {"n": len(rows), "hits": int(hits),
            "brier": round(brier / len(rows), 4), "votes": rows}


def forecast_files(stage_subdir=None):
    """One registration track's forecasts by docket, newest term's id last: the flat
    per-term files (cert stage) or a per-term subdirectory ('post-argument')."""
    found = {}
    for tdir in sorted(d for d in FORECASTS.iterdir() if d.is_dir() and d.name.isdigit()):
        for path in sorted((tdir / stage_subdir if stage_subdir else tdir).glob("*.yaml")):
            slug = slug_of_id(path.stem)
            if slug in found:
                print(f"  WARNING: two forecasts for docket {slug}; scoring {path.stem}")
            found[slug] = path
    return found


def collect(stage_subdir=None):
    """Score one registration track -> (scored, unscoreable, how many still wait)."""
    scored, unscoreable, pending = [], [], 0
    files = forecast_files(stage_subdir)
    if not files:
        return scored, unscoreable, pending
    decided = decided_cases(min(int(p.stem[:4]) for p in files.values()) - 1)
    closed = closed_cases()
    for slug, path in files.items():
        fc = yaml.safe_load(path.read_text(encoding="utf-8"))
        if slug not in decided:
            if slug in closed:
                unscoreable.append({
                    "id": fc["id"], "name": fc["name"],
                    "reason": f"ended {closed[slug]['ended']} without a ruling "
                              f"({closed[slug]['how'].rstrip('.')})"})
            else:
                pending += 1
            continue
        case = yaml.safe_load(decided[slug]["path"].read_text(encoding="utf-8"))
        decided_as = case["id"] if case["id"] != fc["id"] else None
        if registered_too_late(fc, case):
            entry = {"id": fc["id"], "name": fc["name"],
                     "reason": f"decided {(case.get('dates') or {}).get('decided')} "
                               f"but forecast registered "
                               f"{str(fc.get('generated'))[:10]} — not ex-ante"}
            if decided_as:
                entry["decided_as"] = decided_as
            unscoreable.append(entry)
            continue
        reversed_, basis = outcome_of(case)
        if reversed_ is None:
            entry = {"id": fc["id"], "name": fc["name"], "reason": basis}
            if decided_as:
                entry["decided_as"] = decided_as
            unscoreable.append(entry)
            continue
        p = float(fc["prediction"]["p_reverse"])
        y = 1.0 if reversed_ else 0.0
        entry = {
            "id": fc["id"],
            "name": fc["name"],
            "term": fc["term"],
            "forecast_generated": fc.get("generated"),
            "decided": (case.get("dates") or {}).get("decided"),
            "p_reverse": p,
            "outcome": "reversed" if reversed_ else "affirmed",
            "basis": basis,
            "hit": (p >= 0.5) == reversed_,
            "brier": round((p - y) ** 2, 4),
        }
        if decided_as:
            entry["decided_as"] = decided_as
        js = score_justices(fc, case, reversed_)
        if js:
            entry["justice_votes"] = js
        scored.append(entry)
    return scored, unscoreable, pending


def summarize_track(scored):
    if not scored:
        return None
    n = len(scored)
    jn = sum(s["justice_votes"]["n"] for s in scored if "justice_votes" in s)
    jh = sum(s["justice_votes"]["hits"] for s in scored if "justice_votes" in s)
    return {
        "cases_scored": n,
        "case_accuracy": round(sum(s["hit"] for s in scored) / n, 4),
        "case_brier": round(sum(s["brier"] for s in scored) / n, 4),
        "mean_p_reverse": round(sum(s["p_reverse"] for s in scored) / n, 4),
        "share_reversed": round(
            sum(s["outcome"] == "reversed" for s in scored) / n, 4),
        "justice_votes_scored": jn,
        "justice_vote_accuracy": round(jh / jn, 4) if jn else None,
    }


def write_scorecard(scored, unscoreable, pending, post_argument=None):
    payload = {
        "generated": datetime.datetime.now(datetime.timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ"),
        "summary": summarize_track(scored),
        "scored": scored,
        "unscoreable": unscoreable,
        "awaiting_decision": pending,
    }
    if post_argument is not None:
        # the second registration track (paper §6): argued cases re-forecast
        # with transcript features, scored separately so the live record
        # measures what argument information is worth
        pa_scored, pa_unscoreable, pa_pending = post_argument
        payload["post_argument"] = {
            "summary": summarize_track(pa_scored),
            "scored": pa_scored,
            "unscoreable": pa_unscoreable,
            "awaiting_decision": pa_pending,
        }
    with open(FORECASTS / "scorecard.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(payload, f, sort_keys=False, width=100)
    return payload


def selftest():
    forecast = {"id": "x", "name": "T v. U", "term": 2025, "generated": "t0",
                "prediction": {"p_reverse": 0.8},
                "votes": [{"justice": "A", "p_reverse": 0.9},
                          {"justice": "B", "p_reverse": 0.3}]}
    decided = {"provisional": True,
               "decision": {"winning_party": "petitioner"},
               "dates": {"decided": "2026-01-01"},
               "votes": [{"justice": "A", "in_majority": True},
                         {"justice": "B", "in_majority": False}]}
    rev, basis = outcome_of(decided)
    assert rev is True and basis == "winning-party-proxy", (rev, basis)
    js = score_justices(forecast, decided, rev)
    # A: in majority of a reversal -> voted reverse, p=.9 hit; B: dissent -> affirm, p=.3 hit
    assert js["n"] == 2 and js["hits"] == 2, js
    canonical = {"decision": {"disposition": "affirmed"}}
    assert outcome_of(canonical) == (False, "scdb-disposition")
    canonical2 = {"decision": {"disposition": "vacated-and-remanded"}}
    assert outcome_of(canonical2) == (True, "scdb-disposition")
    dig = {"decision": {"winning_party_name": "dismissal"}}
    assert outcome_of(dig)[0] is None
    ruled = {"dates": {"decided": "2026-06-30"}}
    for generated, late in (("2026-07-04T05:50:24Z", True), ("2026-06-30T09:00:00Z", True),
                            ("2026-06-30T03:00:00Z", False), ("2026-06-29T12:00:00Z", False), (None, False)):
        assert registered_too_late({"generated": generated}, ruled) is late, generated
    assert not registered_too_late({"generated": "2026-07-04T05:50:24Z"}, {"dates": {}})
    print("selftest: PASS (outcome resolution, proxy basis, per-justice scoring, "
          "preregistration guard)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        selftest()
        return
    scored, unscoreable, pending = collect()
    pa = collect(stage_subdir="post-argument")
    payload = write_scorecard(scored, unscoreable, pending,
                              post_argument=pa if any(
                                  (pa[0], pa[1], pa[2])) else None)
    if payload["summary"]:
        s = payload["summary"]
        print(f"cert: scored {s['cases_scored']} cases: accuracy {s['case_accuracy']}, "
              f"Brier {s['case_brier']}; justice votes {s['justice_votes_scored']} "
              f"at {s['justice_vote_accuracy']}")
    else:
        print(f"cert: no decided forecasts yet ({pending} awaiting decision, "
              f"{len(unscoreable)} unscoreable); scorecard written")
    if payload.get("post_argument"):
        ps = payload["post_argument"]["summary"]
        if ps:
            print(f"post-argument: scored {ps['cases_scored']} cases: "
                  f"accuracy {ps['case_accuracy']}, Brier {ps['case_brier']}")
        else:
            print(f"post-argument: {pa[2]} awaiting decision")


if __name__ == "__main__":
    main()
