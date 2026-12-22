"""Structural validation of the generated dataset.

Hard errors (exit 1): unparseable YAML, id/filename mismatches, votes referencing
unknown justices, malformed vote tokens, index/file drift, a pending case that is
already decided or listed twice, two forecasts for one case.

Soft findings (reported, non-fatal): vote tallies that disagree with SCDB's
majVotes/minVotes, decision dates far from the term year, majority authors not
among the recorded voters. Some disagreement is expected — SCDB itself carries
coding quirks — the point is to know the rates.
"""

import sys
from collections import Counter
from pathlib import Path

import yaml

from . import codes
from .dockets import decided_cases, docket_slug, slug_of_id

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def check_docket():
    """Pending cases and forecasts, matched by docket number (see dockets.py)."""
    problems, seen = [], {}
    pending = sorted((DATA / "docket").glob("[0-9]*/*.yaml"))
    decided = decided_cases(min((int(p.parent.name) for p in pending), default=2024) - 2)
    for path in pending:
        case = yaml.load(path.read_text(encoding="utf-8"), Loader=Loader)
        slug = docket_slug(case.get("docket"))
        if case.get("id") != path.stem or slug_of_id(path.stem) != slug:
            problems.append(f"{path}: id, docket and filename disagree")
        if slug in decided:
            problems.append(f"{path}: pending, but decided as {decided[slug]['id']}")
        if slug in seen:
            problems.append(f"{path}: also pending as {seen[slug]}")
        seen[slug] = path.stem
    for pattern in ("[0-9]*/*.yaml", "[0-9]*/post-argument/*.yaml"):
        forecasts = {}
        for path in sorted((DATA / "forecasts").glob(pattern)):
            other = forecasts.setdefault(slug_of_id(path.stem), path.stem)
            if other != path.stem:
                problems.append(f"{path}: the same case also has a forecast as {other}")
    print(f"checked {len(pending)} pending cases")
    return problems


def main():
    hard = check_docket()
    soft = Counter()

    index = yaml.load((DATA / "justices" / "index.yaml").read_text(encoding="utf-8"),
                      Loader=Loader)
    known = {j["scdb_name"] for j in index}
    slugs = {j["slug"] for j in index}
    jfiles = {p.stem for p in (DATA / "justices").glob("*.yaml")} - {"index"}
    if jfiles != slugs:
        hard.append(f"justices index/files drift: {sorted(jfiles ^ slugs)[:10]}")

    vote_tokens = {t for t, _ in codes.VOTE.values()}
    files = sorted((DATA / "cases").glob("*/*.yaml"))
    print(f"validating {len(files):,} case files ...")
    n_votes = 0

    for i, path in enumerate(files, 1):
        case = yaml.load(path.read_text(encoding="utf-8"), Loader=Loader)
        if case.get("id") != path.stem:
            hard.append(f"{path}: id != filename")
            continue
        if str(case.get("term")) != path.parent.name:
            hard.append(f"{path}: term {case.get('term')} != folder {path.parent.name}")
        if not case.get("name"):
            soft["case without a name"] += 1

        votes = case.get("votes") or []
        n_votes += len(votes)
        for v in votes:
            if v.get("justice") not in known:
                hard.append(f"{path}: unknown justice {v.get('justice')!r}")
            tok = v.get("vote")
            if tok is not None and tok not in vote_tokens and not isinstance(tok, int):
                hard.append(f"{path}: malformed vote token {tok!r}")
        if not votes:
            soft["case without vote records"] += 1

        dec = case.get("decision") or {}
        if votes and isinstance(dec.get("majority_votes"), int):
            maj = sum(1 for v in votes if v.get("in_majority") is True)
            mnr = sum(1 for v in votes if v.get("in_majority") is False)
            if maj != dec["majority_votes"]:
                soft["in_majority tally != majority_votes"] += 1
            if isinstance(dec.get("minority_votes"), int) and mnr != dec["minority_votes"]:
                soft["dissent tally != minority_votes"] += 1

        decided = (case.get("dates") or {}).get("decided")
        term = case.get("term")
        if decided and isinstance(term, int):
            year = int(decided[:4])
            if not (term - 1 <= year <= term + 2):
                soft["decided year far from term"] += 1

        author = (case.get("opinions") or {}).get("majority_author")
        if isinstance(author, str) and votes and \
                author not in {v.get("justice") for v in votes}:
            soft["majority author not among voters"] += 1

        if i % 5000 == 0:
            print(f"  ... {i:,}")
        if len(hard) > 50:
            print("  aborting: too many hard errors")
            break

    print(f"\ncases: {len(files):,}   vote records: {n_votes:,}   justices: {len(known)}")
    if soft:
        print("soft findings (informational):")
        for k, v in soft.most_common():
            print(f"  {k}: {v:,} ({v / len(files):.2%})")
    if hard:
        print(f"\nHARD ERRORS ({len(hard)}), first 20:")
        for h in hard[:20]:
            print(" ", h)
        sys.exit(1)
    print("no hard errors.")


if __name__ == "__main__":
    main()
