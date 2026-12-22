# Methods audit: three committee questions, answered with experiments

*2026-07-07. Prompted by the question "is this defendable as a dissertation?"
— the three sharpest methodological criticisms we could level at ourselves,
each turned into a runnable experiment. Scripts inline in the session record;
all inputs are the committed walk-forward per-row prediction artifacts.*

## 1. Adaptive selection on a reused validation window → nested replay

**The criticism.** Every feature gate (five rejections, four adoptions) was
evaluated on the same 1956–2024 walk-forward window; adopting the best of
~10 comparisons risks overfitting the validation set, inflating the headline.

**The experiment.** Replay the entire adoption sequence making every
adopt/reject decision from metrics computed on **1956–2010 only** (the same
decision rules: accuracy for the lc/text steps, the six-metric two-target
profile rule thereafter), then score the surviving configuration on
**2011–2024, which no decision ever touched.**

**Result: the nested procedure reproduces the actual configuration chain
exactly** — lc adopted, text rejected, issue3t adopted (5/6 profile),
Segal–Cover/circuit/dissent-below rejected (1/6, 0/6, 2/6), oa adopted,
and sg_oa2 winning the stage-2 tournament (6/6 against oa_sg; the union
rejected 2/6) — with no access to the 2020s evidence that informally
motivated parts of the actual choice. On the untouched holdout:

| config | reverse acc | Brier | AUC | liberal acc | Brier | AUC |
|---|---|---|---|---|---|---|
| base pending_config | 64.46% | 0.2295 | 0.534 | 59.55% | 0.2386 | 0.632 |
| cert (nested = actual) | 66.32% | 0.2172 | 0.623 | 64.51% | 0.2212 | 0.700 |
| stage 2 (nested = actual) | **71.47%** | **0.1902** | **0.737** | **69.00%** | **0.2019** | **0.754** |

The selected configuration performs *better* on the untouched window than on
the full window. The adaptive-selection criticism is answered.

## 2. Vote clustering in significance tests → case-clustered bootstrap

**The criticism.** McNemar tests treated the nine votes of a case as
independent; they share an outcome, so naive p-values overstate evidence.

**The experiment.** Case-clustered bootstrap (4,000 draws, resampling
caseIds) of the accuracy difference for every load-bearing claim:

| comparison | Δ accuracy | 95% CI | clustered p |
|---|---|---|---|
| lc_direction vs base | +3.45pp | [+3.02, +3.86] | ≤ 0.0005 |
| issue3t vs lc | +0.07pp | [−0.11, +0.26] | 0.45 |
| oral args vs cert (covered rows) | +1.73pp | [+1.11, +2.33] | ≤ 0.0005 |
| SG-amicus vs oa (SG-covered rows) | +5.19pp | [+3.32, +7.10] | ≤ 0.0005 |
| final sg_oa2 vs oa (all rows) | +0.52pp | [+0.11, +0.92] | 0.015 |
| cert config vs justice baseline | +3.28pp | [+2.72, +3.84] | ≤ 0.0005 |

Every accuracy-based adoption survives clustering. The one null — issue3t's
accuracy — matches its adoption record exactly: it was adopted on
probability quality with accuracy declared "within noise," and the nested
replay independently re-adopts it on the profile rule.

## 3. The pre-1970s order heuristic → validated against ground truth

**The criticism.** Side attribution for pre-1970s arguments uses an order
heuristic (petitioner opens and rebuts) that was asserted, never measured.

**The experiment.** On 527 description-era cases (1985–2023, nine terms),
delete the advocate descriptions, apply the heuristic blind, compare
(1,760 sections, 61,955 justice-turns):

| argument structure | section agreement |
|---|---|
| 2 distinct advocates (the pre-1970s norm) | **99.0%** (861/870) |
| 3 distinct advocates | 61.0% |
| 4+ | 40.9% |
| aggregate (modern mix) | 79.2% |

On the two-advocate structure that dominates the era the heuristic serves,
it is essentially exact. Its errors concentrate in multi-advocate arguments
(amicus participation, divided argument) — a minority of pre-1970s cases —
which quantifies the residual noise behind the 1950s–60s negative deltas in
the questioning features. Optional refinement (not taken; would require
re-gating the corpus): refuse attribution when ≥3 distinct advocates argue,
trading wrong labels for missing ones.

## Pre-commitment kept: our coding against SCDB's

We promised that when SCDB's annual release covered OT2025, we would publish how often
our cert-stage hand-codes (issue area, lower-court direction) agree with SCDB's official
coding of the same cases, whatever the answer. The release came in September 2026 and
this was published on 2026-12-22, three months late. It covers the six hand-coded cases
decided in OT2025:

| case | issue area: ours / SCDB | direction below: ours / SCDB |
|---|---|---|
| Little v. Hecox (as West Virginia v. B.P.J.) | civil rights / civil rights | liberal / liberal |
| District of Columbia v. R.W. | criminal procedure / criminal procedure | liberal / liberal |
| Zorn v. Linton | not coded / civil rights | liberal / liberal |
| Whitton v. Dixon | criminal procedure / criminal procedure | conservative / conservative |
| McCarthy v. Hernandez | criminal procedure / criminal procedure | liberal / liberal |
| Margolin v. Nat'l Ass'n of Immigration Judges | First Amendment / judicial power | liberal / liberal |

**Issue area: 4 of 5. Direction below: 6 of 6.** Six cases is too few to put a number on
the train/deploy gap (paper §7, limitation 1), but the feature the model leans on most,
direction, was never wrong. The one miss is typical of the risk: we coded the
constitutional claim, and SCDB coded the jurisdictional ground the Court decided on. The
OT2026 release will cover nearly 40 more cases, and we will add them here.

## A term the design had never seen: OT2025

The deployed configurations were fixed in July 2026 on terms through 2024, before SCDB's
OT2025 data existed, so that term is a clean test. Trained on terms through 2024, with
the calibrators as deployed (run 2026-12-22):

| stage | votes | model | Brier | AUC | always the base rate |
|---|---|---|---|---|---|
| cert | 575 (64 cases) | **68.0%** | 0.212 | 0.696 | 61.7%, Brier 0.237 |
| post-argument | 486 (55 cases) | **70.6%** | 0.190 | 0.803 | 57.6%, Brier 0.248 |

Per vote, that matches the 1956–2024 validation (67.9% and 69.6%). Per case it does not
beat the simplest rule: the cert stage called 46 of 64 (71.9%), exactly what always
guessing "reverse" would have scored, though with slightly better probabilities (Brier
0.198, against 0.202 for a constant at the term's own reversal rate). As in the historical evaluation, this uses SCDB's coding, not ours.

## Registry audit, December 2026

A review on 2026-12-22 found that case ids had come loose at the turn of the term. A
pending case, its provisional record and its SCDB record all have different ids, and a
case carried into a new term gets another; the code matched on ids. What that caused, and
what was done:

- **Thirteen of the 50 pending cases weren't pending.** Eleven were already decided, one
  was listed twice, and *Genalo v. Black* had been dismissed in September. They are gone,
  and the validator now fails if a decided case is pending.
- **New cases arrived late, and four were missing.** The pending list came only from Oyez,
  which took a median of 10 days to list a newly granted case and 135 for *Jouppi v.
  Alaska*, which appeared the day after its argument. Four cases granted on December 11
  and 16 weren't there yet. The Court's own list of granted cases is now read as well: on
  December 16 it had 41 arguments still undecided, and so do we.
- **Pre-argument forecasts ignored OT2025.** The justices' voting histories were cut off
  at the oldest pending case's term, so from 2026-09-14 to 2026-12-21 the leftover OT2025
  cases hid that term's votes from every cert-stage forecast. Restoring the old cutoff
  reproduces the published numbers exactly. The 17 cases not yet argued were forecast
  again; *Apple v. Epic Games*, for example, went from 0.652 to 0.684. Forecasts already
  frozen stay as they were registered. The post-argument stage wasn't affected.
- **Five forecasts carried dates after their argument**, although they are meant to
  freeze that day. For *Crowther* and *Wassily* the job had only rewritten the date, while
  it waited for Oyez to mark them argued; the original dates are back. *Anderson v. Intel*
  had been registered again under a new id, without its hand-codes; its forecast from
  before the argument (0.658) is back in place of the late one (0.675). *Jouppi* really
  was registered a week late, and the site says so. *Salazar* had the same problem as
  *Anderson*, but had been decided by the time this was found, so its scored forecast
  (0.675) stands, although the earlier one (0.693) would have scored slightly better.
- **Unchanged forecasts got a new date every week**, because the job restamped each one
  whenever it ran. The 27 affected have the date they were first made in their present
  form again, taken from the git history.
- **Four post-argument forecasts were made again**: *Jouppi*, *Anderson* and *DHS v.
  D. V. D.* with hand-codes they had lacked, and *Johnson v. United States Congress*,
  where the model had taken Congress for the United States itself.
- **Little v. Hecox's exclusion had vanished** from the scorecard, and the other cases
  that can't count were listed as awaiting a decision. Each is now listed with its reason.
- **Thirteen of the 17 unargued cases had no hand-codes**, so their forecasts were close
  to the base rate. All now have an issue area and, except for one, the direction below,
  each with the past case whose SCDB coding it follows. *RiseandShine v. PepsiCo*, a
  trademark dispute between two businesses, has no clear direction, so it stays open.
- **Unsigned rulings lost their dissents.** *FCC v. Brown* and *Mullin v. Friends of the
  Ruidosa Church* were shown as 9–0; they were 7–2 and 8–1. The parser now reads the
  dissents an unsigned opinion notes, and matches SCDB on all ten of OT2025's that we
  could test (it was four) and 55 of 56 signed ones.

Forecasts now keep the date they were first made in their present form, argument dates and
dismissals come from the Court's own docket the same day, and a case is recognized by its
docket number everywhere (`pipeline/dockets.py`, tested in `tests/test_registry.py`).

### Records matched to the wrong case

Oral-argument counts and questions presented come from Oyez, matched to SCDB by term and
docket number. Docket numbers used to start over each term, and the two sources don't
always agree on the term, so nine of about 10,600 matches led to a different case:

- *Baker v. Carr*, *Shapiro v. Thompson* and *Gibson v. Florida* had another case's
  argument counts and question.
- *Cooper v. Aaron* had another case's argument counts.
- *Kolod v. United States* and *Metlakatla v. Egan* had another case's question.

A match now also has to agree on the name or the decision day (`dockets.same_case`), and
the wrong ones are gone. The questions were only used in experiments that weren't
adopted, but the argument counts help train the post-argument model. Correcting those
four cases, out of about 7,100, moved its 20 live forecasts by 1.7 points on average and
5.4 at most, none of them across 50%. That is worth knowing in itself: a change of a few
points in one of these forecasts can be noise.

Two grant dates that Oyez has wrong (*Trump v. Cook* and *Michigan v. Chesternut*) are
gone too, and impossible ones are now refused.
