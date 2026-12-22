"""What a new SCDB release needs, once a year. Run weekly; it usually finds nothing to do.

SCDB adds a term each fall. pipeline.build replaces that term's provisional records under
new case ids, and four things that used to be done by hand have to follow, or the site
quietly stops a year short (as it did for OT2025, found 2026-12):

- data/oral/<term>.yaml is keyed by case id, so it has to be collected again;
- data/timing/<term>.yaml holds the grant dates SCDB lacks, from the same Oyez pages;
- data/text/questions.yaml needs its questions, which only our provisional records had;
- data/scores/ideal-points.yaml has to be refit with the new term's votes.

  python -m models.yearly
"""

import yaml

from pipeline import oral_args, questions, timing
from pipeline.build import DATA

from . import features, ideal_points

BOOTSTRAP = 60  # refits for the ideal points' standard errors


def oral_is_current(term):
    """Whether the term's argument data exists and uses ids that still do."""
    path = DATA / "oral" / f"{term}.yaml"
    if not path.exists():
        return False
    cases = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("cases") or {}
    return bool(cases) and all(any((DATA / kind / str(term) / f"{cid}.yaml").exists()
                                   for kind in ("cases", "docket")) for cid in cases)


def last_scored_term():
    path = DATA / "scores" / "ideal-points.yaml"
    if not path.exists():
        return 0
    justices = yaml.safe_load(path.read_text(encoding="utf-8"))["justices"]
    return max(term for trajectory in justices.values() for term in trajectory)


def main():
    term = yaml.safe_load((DATA / "meta.yaml").read_text())["counts"]["last_term"]
    did = False
    if not oral_is_current(term) or not (DATA / "timing" / f"{term}.yaml").exists():
        print(f"OT{term}: collecting its argument data and grant dates under the SCDB case ids")
        oral_args.harvest_term(term, budget=600, fresh=True)
        timing.main([term])
        did = True
    if not any(cid.startswith(f"{term}-") for cid in questions.on_file()):
        print(f"OT{term}: collecting its questions presented")
        questions.harvest(term, term)
        did = True
    if last_scored_term() < term:
        print(f"OT{term}: refitting the ideal points")
        df = features.build()  # not load(), which could be a table from before the release
        result, _, _ = ideal_points.fit(df)
        ideal_points.write_scores(result)
        ideal_points.face_checks(result)
        ideal_points.write_se(ideal_points.bootstrap(df, B=BOOTSTRAP))
        did = True
    if not did:
        print(f"nothing to do: everything already covers OT{term}")


if __name__ == "__main__":
    main()
