# Data sources

## 1. Supreme Court Database (SCDB) — in use, primary

The canonical, justice-vote-level database of every Supreme Court decision, maintained
by Spaeth, Epstein, Martin, Segal, Ruger & Benesh. Two eras, four files ingested:

| file | unit | coverage |
|---|---|---|
| `SCDB_2026_01_caseCentered_Citation` | case | 1946 term – 2025 term |
| `SCDB_2026_01_justiceCentered_Citation` | justice × case | 1946 – 2025 |
| `SCDB_Legacy_07_caseCentered_Citation` | case | 1791 – 1945 |
| `SCDB_Legacy_07_justiceCentered_Citation` | justice × case | 1791 – 1945 |

- Mirrors: http://scdb.wustl.edu (brick files under `/_brickFiles/<release>/`; used by
  `pipeline/download.py`) and https://scdb.la.psu.edu/ (current maintenance home).
- Unit choice: *Citation* = one record per case citation (consolidated dockets and
  split votes collapsed). The finer-grained Docket/LegalProvision/Vote units exist
  upstream if we ever need them.
- New releases land roughly annually (release `<year>_01`); the downloader probes for
  the newest, and keeps the one on file when the site is down. `models.yearly` redoes
  what depends on a new term.
- License/terms: free for research with attribution; see the SCDB site for terms.
- **Required citation:** Harold J. Spaeth, Lee Epstein, Andrew D. Martin, Jeffrey A.
  Segal, Theodore J. Ruger, and Sara C. Benesh. *Supreme Court Database*, Version 2026
  Release 1 (modern) and Legacy Release 7. URL: http://scdb.wustl.edu

## 2. Curated justice background — in use

`pipeline/curated/justices.yaml`, hand-maintained in this repo: full names, appointing
president + party, oath/departure dates, confirmation votes, birth/death, law school,
prior roles. Coverage: all 40 justices of the modern era (every justice serving during
the 1946+ terms). Legacy-era justices currently get mechanically-derived names and
computed voting records only; enriching them from the Epstein et al. *U.S. Supreme
Court Justices Database* is a roadmap item.

## 3. Oyez (api.oyez.org) — in use (interim ingest + question text + oral-argument transcripts)

Spine of `pipeline.interim`: decided merits cases for the term SCDB hasn't reached,
with per-justice votes, opinion authorship and joins, party names/labels, winner,
vote counts, and grant/argue/decide dates. Free JSON API, no key. Vote coding lags
decisions by days-to-weeks. Member identifiers are mapped to SCDB mnemonics in
`pipeline/interim.py` (`OYEZ_MNEMONIC` — extend when the bench changes).

Also the source of the historical **question-presented corpus**
(`pipeline/questions.py` → `data/text/questions.yaml`), used for the text features
in `models/` — cert-stage text only; facts/conclusion narratives excluded as
potentially post-decision.

And of the **oral-argument questioning corpus** (`pipeline/oral_args.py` →
`data/oral/<term>.yaml`): Oyez's structured per-speaker transcripts, 1955 term
onward, reduced to per-justice side-attributed turn/word counts (7,023 argued
cases, 96% of 1955–2024; raw transcript JSON gzip-cached under `sources/`,
not committed). Side attribution uses advocate descriptions, with a
section-order fallback for the pre-1970s metadata gap (flagged
`side_basis: section-order`). Powers the post-argument forecast stage —
walk-forward gate result in docs/postargument-gate.md. supremecourt.gov
argument-transcript PDFs (1968+) are the documented fallback source.

**supremecourt.gov** backs it up, because Oyez can be late: `pipeline.interim` reads the
Court's list of granted cases (`/orders/<yy>grantednotedlist.pdf`) and each case's docket
(`/RSS/Cases/JSON/<docket>.json`). They supply argument dates and dismissals the same
day, and whole pending records for cases Oyez doesn't list yet, with the question from
`/qp/`. The site refuses scripts that don't send a browser's User-Agent.

## 4. CourtListener / Free Law Project — in use (interim ingest, lower-court opinions)

Two uses, both through `pipeline/courtlistener.py` with the account token
(`COURTLISTENER_TOKEN`; the v4 API answers anonymous requests with 401):

- `pipeline.interim`: the v4 search API lists published SCOTUS opinion clusters
  near-real-time, catching decisions Oyez doesn't list (e.g. signed emergency-docket
  opinions) as thin records, and supplying citations.
- `pipeline.lc_opinions`: the dockets, clusters and opinions endpoints (and a quoted
  citation search for state courts) supply the lower-court opinion behind each
  docket case and each 2017–2024 SCDB case, the training pairs for the
  lower-court-direction classifier. See docs/data-model.md for the files.

The free tier allows 5 requests a minute, 50 an hour and 125 a day per account, as
rolling windows. The client asks the account's usage API before spending (that API
is free), leaves 25 of the 125 for interactive use, caps a run at 100 requests
counting retries, stops at the first 429, and spaces requests at no more than 4 a
minute and 45 an hour. Every case's outcome is committed, so each daily run resumes
where the last one stopped rather than fetching again. Also the planned source for
machine-readable opinion text (phase 4).

## 5. Martin–Quinn scores — planned (source currently unreachable)

Dynamic ideal-point estimates per justice-term (Martin & Quinn 2002, *Political
Analysis* 10:134–153), the standard "ideology over time" measure. As of 2026-07 the
distribution site (mqscores.wustl.edu) serves no data files; the old
`/media/justices.csv` path 404s. `ideology.martin_quinn` is reserved in the justice
schema. Interim substitute (already computed): per-term liberal vote share from SCDB
directions. Longer term we intend to re-estimate ideal points ourselves
(docs/modeling.md, phase 2), which also removes the dependency.

## 6. Segal–Cover scores — ingested; tested, not deployed

Perceived qualifications/ideology of nominees from pre-confirmation newspaper
editorials (Segal & Cover 1989, *APSR* 83:557–565). Ingested and hand-checked:
`pipeline/curated/segal_cover.yaml` (41 confirmed nominees, 1937–2020; KBJackson
unpublished). Walk-forward gate verdict: directionally positive on the first-term
cold-start slice (+0.7–0.9pp) but underpowered and Brier-flat — NOT in the
deployed configuration (docs/coldstart-segal-cover.md). Retained as the
cold-start covariate of last resort for justices with no prior judicial record,
pending the behavioral pre-SCOTUS-records tier.

## 7. Opinion texts — planned (modeling phase 4)

- U.S. Reports bound-volume PDFs: https://www.supremecourt.gov/opinions/USReports.aspx
  (authoritative, but PDF; slip and in-chambers opinions also on supremecourt.gov)
- CourtListener / Free Law Project API and the Caselaw Access Project: machine-readable
  full text, better suited to feature extraction than the PDFs.
- Oyez (api.oyez.org): oral-argument audio/transcripts and justice bios.

Text is deliberately out of scope for the v0.1 dataset; the YAML schema keeps case
files citation-keyed (`us`, `docket`) so texts can be joined later without rework.
