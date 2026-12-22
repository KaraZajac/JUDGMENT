"""Forecast the pending docket: per-justice vote probabilities + case outcomes.

Deploys exactly the configuration validated by models/walkforward.py ("full"
feature set): HistGradientBoosting trained on every labeled modern-era vote
(terms <= last SCDB term), with the prospective isotonic calibrator fitted on
the walk-forward out-of-sample predictions. For pending cases the available
features are sparser — hand-coded provisional issue areas
(models/pending_issues.yaml), party-name-derived U.S. flags, jurisdiction =
certiorari — and everything unknowable stays missing; the model's native
missing-value handling carries it. Justice features use votes strictly before
the pending term, so nothing leaks.

Output: data/forecasts/<term>/<caseId>.yaml + a console table.

  .venv/bin/python -m models.predict
"""

import datetime
import re
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yaml

from pipeline.dockets import docket_slug, slug_of_id

from .coalition import quadrature, split_distribution as coalition_split
from .features import (ORAL2_FEATURES, ORAL_FEATURES, SG_FEATURES,
                       SHRINK_CAREER, SHRINK_ISSUE, SHRINK_RECENT, eb, load)
from .report import fit_final_calibrator
from .walkforward import PENDING_CONFIG, fit_predict, load_questions

COALITION_PARAMS = Path(__file__).resolve().parent / "coalition-params.yaml"
LOWER_COURT_CODES = (Path(__file__).resolve().parent.parent
                     / "pipeline" / "curated" / "lower_court_codes.yaml")

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "models" / "output"
CACHE = OUT / "cache"
FORECASTS = ROOT / "data" / "forecasts"
PENDING_ISSUES = Path(__file__).resolve().parent / "pending_issues.yaml"
PENDING_LC = Path(__file__).resolve().parent / "pending_lc.yaml"
ET = ZoneInfo("America/New_York")

# name -> (feature subset additions, with_text); subset base is PENDING_CONFIG
CONFIGS = {
    "pending_config": ([], False),
    "pending_config_lc": (["lc_direction"], False),
    "pending_config_lc_text": (["lc_direction"], True),
    "pending_config_lc_issue3t": (["lc_direction", "prior_issue_liberal_3t"], False),
    "pending_config_lc_issue3t_oa": (
        ["lc_direction", "prior_issue_liberal_3t"] + ORAL_FEATURES, False),
    "pending_config_lc_issue3t_sg_oa2": (
        ["lc_direction", "prior_issue_liberal_3t"]
        + SG_FEATURES + ORAL2_FEATURES, False),
}

# The deployed configuration is PINNED to the walk-forward winner, never
# inferred from artifact presence — re-pin only with fresh validation evidence
# (report-reverse.md § deployment configuration). History: text-only REJECTED
# 2026-07 (reverse 64.4% -> 63.9%); lc_direction ADOPTED 2026-07 (64.4% ->
# 67.8%, beats the full research config); lc+text interaction REJECTED
# (67.6% < 67.8%); recent topic-lean (issue3t) ADOPTED 2026-07 on probability
# quality (reverse Brier 0.2076 -> 0.2069, AUC 0.686 -> 0.688; accuracy within
# noise). Segal-Cover REJECTED 2026-07 (flat everywhere; first-term slice
# +0.7pp underpowered — docs/coldstart-segal-cover.md). case_source_cat
# (originating circuit) REJECTED 2026-07: worse on every metric, both targets
# (reverse 67.9% -> 67.1%, Brier 0.2069 -> 0.2131, AUC 0.688 -> 0.680) — the
# lean config already prices circuit effects through lc_direction/issue/court
# trends, and the extra cardinality is pure variance, the same failure mode
# that sank the full research config. The lower_court->code mapper stays (rows
# now carry a truthful case_source_cat instead of a hardcoded missing), but no
# deployed config uses the column. Oral-argument features ADOPTED for the
# POST-ARGUMENT stage only (docs/postargument-gate.md; wiring pending).
# Pending-case lc values hand-coded in pending_lc.yaml.
DEPLOY_CONFIG = "pending_config_lc_issue3t"

# The POST-ARGUMENT stage config (paper §6): argued pending cases with
# transcript features re-register under data/forecasts/<term>/post-argument/,
# separately timestamped and separately scored. History: turn-based oa
# ADOPTED 2026-07-06 (+1.72pp covered; docs/postargument-gate.md), then
# SUPERSEDED 2026-07-07 by sg_oa2 — word-centric questioning (seriatim-
# robust) + within-justice share baseline + SG-as-amicus side: reverse
# 69.61%/Brier 0.1997/AUC 0.7232 overall; +5.2pp on SG-covered rows
# (McNemar p~8e-17; the SG-supported side reverses 75.8% vs 42.3%); 2020s
# covered slice 68.6% -> 72.5%, Brier 0.2045 -> 0.1872 — the seriatim
# format problem is solved. The turn-feature union tested and not taken
# (liberal profile worse; parsimony).
STAGE2_CONFIG = "pending_config_lc_issue3t_sg_oa2"
CALIBRATOR_FILES = {
    "cert": "calibrators-pending.yaml",
    "post-argument": "calibrators-postargument.yaml",
}

SITTING = ["JGRoberts", "CThomas", "SAAlito", "SSotomayor", "EKagan",
           "NMGorsuch", "BMKavanaugh", "ACBarrett", "KBJackson"]


_CIRCUIT_RE = re.compile(r"court of appeals for the ([a-z ]+?) circuit")


def case_source_code(lower_court_name):
    """lower_court.name -> SCDB caseSource code, or None when not confidently
    mappable (scheme + anchors: pipeline/curated/lower_court_codes.yaml)."""
    name = (lower_court_name or "").lower()
    if not name:
        return None
    table = yaml.safe_load(LOWER_COURT_CODES.read_text(encoding="utf-8"))
    m = _CIRCUIT_RE.search(name)
    if m:
        return table["circuits"].get(m.group(1).strip())
    if "appellate division" in name or "appellate term" in name:
        return None  # New York's trial-bench "Supreme Court" trap
    if "supreme court" in name or "district of columbia court of appeals" in name:
        return table["state_court_of_last_resort"]
    return None


def codes_for(cases, coded):
    """Hand-codes by case id, matched on docket number, so a case carried into a new
    term under a new id keeps its coding."""
    by_docket = {slug_of_id(cid): entry for cid, entry in (coded or {}).items()}
    return {c["id"]: by_docket[docket_slug(c.get("docket"))] for c in cases
            if docket_slug(c.get("docket")) in by_docket}


def is_united_states(party):
    """The United States itself (SCDB party code 27), not an agency, an official or a
    United States District Court."""
    return bool(re.fullmatch(r"(?:the )?united states(?: of america)?(?:,? et al\.?)?",
                             (party or "").strip(), re.IGNORECASE))


def forecast_path(term, stage, case_id):
    root = FORECASTS / str(term)
    return (root if stage == "cert" else root / stage) / f"{case_id}.yaml"


def carry_over(cases):
    """A case carried into a new term gets a new id. Move its forecasts along, so what
    was registered under the old id stays on record. Without this, a case argued soon
    after the term began was registered again, late and without its hand-codes."""
    for case in cases:
        for stage in ("cert", "post-argument"):
            path = forecast_path(case["term"], stage, case["id"])
            slug = docket_slug(case.get("docket"))
            old = [p for term in sorted(FORECASTS.glob("[0-9]*")) if int(term.name) < case["term"]
                   for p in [forecast_path(term.name, stage, f"{term.name}-d{slug}")] if p.exists()]
            if path.exists() or not old:
                continue
            fc = yaml.safe_load(old[-1].read_text(encoding="utf-8"))
            fc = {"id": case["id"], "name": fc["name"], "term": case["term"],
                  "registered_as": fc.get("registered_as", fc["id"]), **{
                      k: v for k, v in fc.items() if k not in ("id", "name", "term", "registered_as")}}
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(yaml.safe_dump(fc, sort_keys=False, width=100), encoding="utf-8")
            old[-1].unlink()
            print(f"carried {fc['registered_as']} ({stage}) over to {case['id']}")


def write_forecast(path, payload):
    """Write a forecast unless the one on file already says the same, so `generated` is
    when it was first made in this form, not when the job last ran. Returns whether
    anything changed."""
    old = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    if "registered_as" in old:
        payload = {**payload, "registered_as": old["registered_as"]}
    text = yaml.safe_dump(payload, sort_keys=False, width=100)
    if {**old, "generated": None} == {**yaml.safe_load(text), "generated": None}:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True


def frozen_at_argument(case, path, today):
    """Cert-stage forecasts freeze on argument day, in Washington.

    The day comes from the argument itself or the date set for it: until 2026-12 this
    waited for Oyez to mark a case argued, which can take weeks, and forecasts were
    rewritten in between.

    Once a case is argued, its registered file is never regenerated — the
    cert-stage record must not absorb argument-informed recoding or newer
    model vintages. The post-argument stage re-registers separately
    (data/forecasts/<term>/post-argument/) once argument-derived features
    clear walk-forward validation; until then argued cases simply keep
    their last pre-argument vintage. An argued case with no file at all is
    NOT frozen (a late first registration beats none, and the scorer's
    ex-ante guard polices it against the decision date)."""
    dates = case.get("dates") or {}
    day = str(dates.get("argued") or dates.get("scheduled_argument") or "")
    return bool(day) and day <= today and path.exists()


def justice_profiles(df, pending_term):
    """Per-justice features from votes strictly before the pending term."""
    hist = df[df["term"] < pending_term]
    profiles = {}
    g_rev = hist["y_reverse"].mean()
    g_lib = hist["y_liberal"].mean()
    last3 = hist[hist["term"] >= hist["term"].max() - 2]
    court_rev_3t = last3["y_reverse"].mean()

    for jn in SITTING:
        h = hist[hist["justiceName"] == jn]
        h3 = last3[last3["justiceName"] == jn]
        rev = h["y_reverse"].dropna()
        lib = h["y_liberal"].dropna()
        rev3 = h3["y_reverse"].dropna()
        lib3 = h3["y_liberal"].dropna()
        issue_rates = {}
        for area, gi in h.dropna(subset=["y_liberal", "issue_area"]).groupby("issue_area"):
            r = gi["y_liberal"]
            career = eb(lib.sum(), len(lib), g_lib, SHRINK_CAREER)
            issue_rates[float(area)] = float(eb(r.sum(), len(r), career, SHRINK_ISSUE))
        issue3_rates = {}
        for area, gi in h3.dropna(subset=["y_liberal", "issue_area"]).groupby("issue_area"):
            r = gi["y_liberal"]
            issue3_rates[float(area)] = float(eb(r.sum(), len(r), g_lib, SHRINK_ISSUE))
        profiles[jn] = {
            "justice_cat": float(h["justice_cat"].iloc[-1]) if len(h) else np.nan,
            "tenure": float(pending_term - h["term"].min()) if len(h) else 0.0,
            "is_chief": 1.0 if jn == "JGRoberts" else 0.0,
            "appointer_party": float(h["appointer_party"].iloc[-1]) if len(h) else np.nan,
            "n_prior": float(len(rev)),
            "prior_reverse": float(eb(rev.sum(), len(rev), g_rev, SHRINK_CAREER)),
            "prior_reverse_3t": float(eb(rev3.sum(), len(rev3), g_rev, SHRINK_RECENT)),
            "prior_liberal": float(eb(lib.sum(), len(lib), g_lib, SHRINK_CAREER)),
            "prior_liberal_3t": float(eb(lib3.sum(), len(lib3), g_lib, SHRINK_RECENT)),
            # lagged-through-(pending_term-2): one term stale, still leak-free
            "prior_majority_rate": float(h["prior_majority_rate"].iloc[-1]) if len(h) else np.nan,
            "prior_dissent_rate": float(h["prior_dissent_rate"].iloc[-1]) if len(h) else np.nan,
            "court_prior_reverse_3t": float(court_rev_3t),
            "_issue_liberal": issue_rates,
            "_issue_liberal_3t": issue3_rates,
            "_career_liberal": float(eb(lib.sum(), len(lib), g_lib, SHRINK_CAREER)),
        }
    return profiles


def pending_rows(profiles, pending_cases, issue_map, lc_map=None, source_codes=None):
    lc_map = lc_map or {}
    rows = []
    for case in pending_cases:
        coded = issue_map.get(case["id"], {})
        issue_area = coded.get("issue_area")
        lc_word = (lc_map.get(case["id"]) or {}).get("lc_direction")
        lc_value = {"conservative": 1.0, "liberal": 2.0}.get(lc_word, np.nan)
        pet = (case.get("parties", {}) or {}).get("petitioner_name") or ""
        res = (case.get("parties", {}) or {}).get("respondent_name") or ""
        # originating court: mapped SCDB code when it is one the model was
        # trained on, -1.0 (the "rare" bucket) when mapped but untrained,
        # -2.0 (missing) when unmappable — mirrors topk_cat exactly
        src = case_source_code((case.get("lower_court") or {}).get("name"))
        if src is None:
            src_value = -2.0
        elif source_codes and float(src) in source_codes:
            src_value = float(src)
        else:
            src_value = -1.0
        for jn in SITTING:
            p = profiles[jn]
            row = {
                "caseId": case["id"], "justiceName": jn, "term": float(case["term"]),
                "question": case.get("question"),
                "issue_area": float(issue_area) if issue_area else np.nan,
                "law_type": np.nan, "cert_reason": np.nan, "jurisdiction": 1.0,
                "lc_direction": lc_value,
                "case_source_cat": src_value, "case_origin_cat": -2.0,
                "petitioner_cat": -2.0, "respondent_cat": -2.0,
                "lc_disagreement": np.nan, "three_judge_dc": 0.0,
                "us_petitioner": float(is_united_states(pet)),
                "us_respondent": float(is_united_states(res)),
                "has_admin_action": np.nan,
                "prior_issue_liberal": p["_issue_liberal"].get(
                    float(issue_area) if issue_area else -1.0,
                    p["_career_liberal"]) if issue_area else np.nan,
                "prior_issue_liberal_3t": p["_issue_liberal_3t"].get(
                    float(issue_area) if issue_area else -1.0,
                    p["prior_liberal_3t"]) if issue_area else np.nan,
            }
            for k, v in p.items():
                if not k.startswith("_"):
                    row[k] = v
            rows.append(row)
    return pd.DataFrame(rows)


def split_distribution(probs):
    dist = np.zeros(len(probs) + 1)
    dist[0] = 1.0
    for p in probs:
        dist[1:] = dist[1:] * (1 - p) + dist[:-1] * p
        dist[0] *= 1 - p
    return dist  # dist[k] = P(exactly k reverse votes)


def oral_entries(terms):
    """case_id -> data/oral questioning entry, across the given terms."""
    out = {}
    for term in sorted(set(terms)):
        p = ROOT / "data" / "oral" / f"{term}.yaml"
        if p.exists():
            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            out.update(data.get("cases") or {})
    return out


def share_baselines(df, pending_term):
    """Per-justice lagged mean word-share toward the petitioner (last 3 terms
    strictly before pending_term, EB-shrunk toward the prior-history mean) —
    the deploy-time counterpart of the oa_share_base column features.build
    computes with _last3_lagged. All nine sitting justices have full recent
    coverage, so the shrink barely binds."""
    hist = df[df["term"] < pending_term]
    covered = hist["oa_word_share_pet"].dropna()
    g = float(covered.mean()) if len(covered) else 0.5
    last3 = hist[hist["term"] >= hist["term"].max() - 2]
    out = {}
    for jn in SITTING:
        v = last3.loc[last3["justiceName"] == jn, "oa_word_share_pet"].dropna()
        out[jn] = float(eb(v.sum(), len(v), g, SHRINK_RECENT))
    return out


def attach_oral(X, oral_map, bases=None):
    """Set the stage-2 questioning columns, mirroring features.merge_oral and
    the oa_share_vs_base construction exactly: per-justice values only for
    justices who spoke; case-level values (bench aggregates, SG side) on
    every row of a covered case; NaN elsewhere."""
    for col in set(ORAL_FEATURES + ORAL2_FEATURES + SG_FEATURES):
        X[col] = np.nan
    bases = bases or {}
    for cid, entry in oral_map.items():
        j = entry.get("justices") or {}
        tp = sum(r.get("tp", 0) for r in j.values())
        tr = sum(r.get("tr", 0) for r in j.values())
        wp = sum(r.get("wp", 0) for r in j.values())
        wr = sum(r.get("wr", 0) for r in j.values())
        mask = X["caseId"] == cid
        X.loc[mask, "oa_case_turn_diff"] = float(tp - tr)
        X.loc[mask, "oa_case_word_diff"] = float(wp - wr)
        if wp + wr:
            X.loc[mask, "oa_case_word_share_pet"] = wp / (wp + wr)
        sg = {"pet": 1.0, "resp": 2.0}.get(entry.get("sg_amicus"))
        if sg:
            X.loc[mask, "sg_amicus"] = sg
        for mn, r in j.items():
            m2 = mask & (X["justiceName"] == mn)
            X.loc[m2, "oa_turn_diff"] = float(r.get("tp", 0) - r.get("tr", 0))
            X.loc[m2, "oa_word_diff"] = float(r.get("wp", 0) - r.get("wr", 0))
            X.loc[m2, "oa_turns_total"] = float(r.get("tp", 0) + r.get("tr", 0))
            jw = r.get("wp", 0) + r.get("wr", 0)
            if jw:
                share = r.get("wp", 0) / jw
                X.loc[m2, "oa_word_share_pet"] = share
                if mn in bases:
                    X.loc[m2, "oa_share_vs_base"] = share - bases[mn]
    return X


def by_term(cases):
    """(term, its cases) in order. A justice's history runs up to a case's own term, so
    each term gets its own: with one cutoff for all, a single leftover case from last
    term hid that term's votes from every forecast (2026-09 to 2026-12)."""
    return [(term, [c for c in cases if c["term"] == term])
            for term in sorted({c["term"] for c in cases})]


def main():
    df = load()
    all_pending = []
    docket_root = ROOT / "data" / "docket"
    if docket_root.exists():
        for tdir in sorted(docket_root.iterdir()):
            if tdir.is_dir():
                for f in sorted(tdir.glob("*.yaml")):
                    all_pending.append(yaml.safe_load(f.read_text(encoding="utf-8")))
    if not all_pending:
        print("no pending docket cases (run pipeline.interim to refresh); nothing to forecast")
        return

    today = datetime.datetime.now(ET).date().isoformat()
    issue_map = codes_for(all_pending, yaml.safe_load(PENDING_ISSUES.read_text()))
    lc_map = codes_for(all_pending, yaml.safe_load(PENDING_LC.read_text()))
    uncoded = [c["id"] for c in all_pending if c["id"] not in issue_map]
    if uncoded:
        print(f"no issue coding for {len(uncoded)} case(s), so their forecasts are close to "
              f"the base rate: {', '.join(uncoded)}  [add them to models/pending_issues.yaml "
              f"and pending_lc.yaml]")
    carry_over(all_pending)

    # ---- cert stage: everything not yet argued (frozen files stay frozen)
    frozen = [c for c in all_pending if frozen_at_argument(
        c, forecast_path(c["term"], "cert", c["id"]), today)]
    if frozen:
        print(f"cert-stage frozen at argument ({len(frozen)} not regenerated): "
              + ", ".join(c["id"] for c in frozen))
    frozen_ids = {c["id"] for c in frozen}
    cert_cases = [c for c in all_pending if c["id"] not in frozen_ids]

    # ---- post-argument stage: argued cases whose transcript features exist
    argued = [c for c in all_pending
              if str((c.get("dates") or {}).get("argued") or "")
              and str(c["dates"]["argued"]) <= today]
    oral_map = oral_entries([c["term"] for c in argued]) if argued else {}
    stage2_cases = [c for c in argued if c["id"] in oral_map]
    awaiting_transcript = [c for c in argued if c["id"] not in oral_map]
    if awaiting_transcript:
        print("argued, awaiting transcript features (stage 2 deferred): "
              + ", ".join(c["id"] for c in awaiting_transcript)
              + "  [run pipeline.oral_args --current]")

    if not cert_cases and not stage2_cases:
        print("nothing to forecast at either stage")
        return

    last_term = int(df["term"].max())
    known_sources = set(df["case_source_cat"].dropna().unique()) - {-1.0, -2.0}

    # coalition-aware aggregation (validated: split log-loss 3.75 -> 2.06 vs
    # independence); falls back to independence if the params file is absent
    coalition = None
    if COALITION_PARAMS.exists():
        cp = yaml.safe_load(COALITION_PARAMS.read_text())
        coalition = (cp["lam0_valence"], cp["lam1_ideology"], quadrature())
        aggregation = (f"two-factor coalition (valence {cp['lam0_valence']}, "
                       f"ideology {cp['lam1_ideology']})")
    else:
        aggregation = "independence (Poisson-binomial)"

    generated = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def run_stage(cases, config_name, stage):
        """Train both targets on config_name, forecast `cases`, write files."""
        extra_features, with_text = CONFIGS[config_name]
        if with_text:
            df["question"] = df["caseId"].map(load_questions())
        print(f"\n[{stage}] training on terms <= {last_term} "
              f"({len(df):,} rows, config {config_name}); "
              f"forecasting {len(cases)} case(s)")

        calibs, preds, lean_of = {}, {}, {}
        for target, label in (("reverse", "y_reverse"), ("liberal", "y_liberal")):
            train = df.dropna(subset=[label]).copy()
            train[label] = train[label].astype(float)
            # calibrator fitted on THIS configuration's own out-of-sample
            # predictions; committed step-function export as the fallback
            wf_path = CACHE / f"predictions-{target}-{config_name}.pkl"
            if wf_path.exists():
                calibs[target] = fit_final_calibrator(pd.read_pickle(wf_path)).predict
            else:
                exported = yaml.safe_load(
                    (Path(__file__).resolve().parent / CALIBRATOR_FILES[stage])
                    .read_text())[target]
                xs, ys = np.array(exported["x"]), np.array(exported["y"])
                calibs[target] = lambda p, xs=xs, ys=ys: np.interp(p, xs, ys)

            rows = []
            for term, group in by_term(cases):
                profiles = justice_profiles(train, term)
                if target == "reverse":
                    lean_of[term] = {jn: 2.0 * (0.5 - p["prior_liberal"])
                                     for jn, p in profiles.items()}
                X = pending_rows(profiles, group, issue_map, lc_map,
                                 source_codes=known_sources)
                if stage != "cert":
                    X = attach_oral(X, oral_map, bases=share_baselines(df, term))
                rows.append(X)
            X_pending = pd.concat(rows, ignore_index=True)
            raw = fit_predict(train, X_pending, label,
                              feature_subset=PENDING_CONFIG + extra_features,
                              with_text=with_text)
            X_pending[f"p_{target}"] = calibs[target](raw)
            preds[target] = X_pending[["caseId", "justiceName", f"p_{target}"]]

        merged = preds["reverse"].merge(preds["liberal"], on=["caseId", "justiceName"])

        changed = 0
        for case in cases:
            g = merged[merged["caseId"] == case["id"]]
            probs = g["p_reverse"].to_numpy()
            if coalition:
                lam0, lam1, nodes = coalition
                s = np.array([lean_of[case["term"]].get(jn, 0.0) for jn in g["justiceName"]])
                dist = coalition_split(probs, s, lam0, lam1, nodes)
            else:
                dist = split_distribution(probs)
            need = len(probs) // 2 + 1
            p_case = float(dist[need:].sum())
            coded = issue_map.get(case["id"], {})

            features = {
                "issue_area": coded.get("issue_area"),
                "issue_area_basis": coded.get("basis", "not coded (missing)"),
                "lc_direction": (lc_map.get(case["id"]) or {}).get("lc_direction"),
                "lc_direction_basis": (lc_map.get(case["id"]) or {}).get(
                    "basis", "not coded (missing)"),
                "question_text": bool(case.get("question")) and with_text,
                "argued": (case.get("dates") or {}).get("argued"),
                "note": "lower-court direction, parties, and law type unknown pre-SCDB "
                        "coding; model uses native missing-value handling",
            }
            if stage != "cert":
                entry = oral_map.get(case["id"]) or {}
                j = entry.get("justices") or {}
                features["oral_argument"] = {
                    "sessions": entry.get("sessions"),
                    "bench_turns_to_petitioner": sum(r.get("tp", 0) for r in j.values()),
                    "bench_turns_to_respondent": sum(r.get("tr", 0) for r in j.values()),
                    "bench_words_to_petitioner": sum(r.get("wp", 0) for r in j.values()),
                    "bench_words_to_respondent": sum(r.get("wr", 0) for r in j.values()),
                    "justices_with_turns": len(j),
                    **({"sg_amicus_supports": entry["sg_amicus"]}
                       if entry.get("sg_amicus") else {}),
                    **({"side_basis": entry["side_basis"]}
                       if entry.get("side_basis") else {}),
                }

            payload = {
                "id": case["id"],
                "name": case["name"],
                "term": case["term"],
                "generated": generated,
                "stage": stage,
                "model": {
                    "engine": "HistGradientBoosting, deployment-matched "
                              f"feature subset ({config_name}, walk-forward validated)",
                    "trained_through_term": last_term,
                    "calibration": "isotonic over the configuration's own 1956-2024 "
                                   "out-of-sample predictions",
                    "validated_vote_accuracy": "see models/output/report-reverse.md "
                                               "§ deployment configuration"
                                               if stage == "cert"
                                               else "see docs/postargument-gate.md",
                },
                "features": features,
                "prediction": {
                    "p_reverse": round(p_case, 3),
                    "aggregation": aggregation,
                    "expected_reverse_votes": round(float(probs.sum()), 2),
                    "reverse_vote_distribution": {
                        f"{k}-{len(probs) - k}": round(float(dist[k]), 3)
                        for k in range(len(probs), -1, -1) if dist[k] >= 0.005},
                },
                "votes": [
                    {"justice": r.justiceName,
                     "p_reverse": round(float(r.p_reverse), 3),
                     "p_liberal": round(float(r.p_liberal), 3)}
                    for r in g.itertuples()
                ],
            }
            changed += write_forecast(forecast_path(case["term"], stage, case["id"]), payload)

        print(f"{'case':<44} {'p(reverse)':>10} {'E[rev votes]':>12}")
        for case in cases:
            g = merged[merged["caseId"] == case["id"]]
            probs = g["p_reverse"].to_numpy()
            dist = split_distribution(probs)
            p_case = float(dist[len(probs) // 2 + 1:].sum())
            print(f"{case['name'][:43]:<44} {p_case:>10.2f} {probs.sum():>12.1f}")
        print(f"{stage}: {changed} forecast(s) new or changed, "
              f"{len(cases) - changed} the same as on file")

    if cert_cases:
        run_stage(cert_cases, DEPLOY_CONFIG, "cert")
    if stage2_cases:
        run_stage(stage2_cases, STAGE2_CONFIG, "post-argument")


if __name__ == "__main__":
    main()
