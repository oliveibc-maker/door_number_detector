# Plan: from the street agent to an application for records that have only coordinates

Created: 2026-12-09. Audience: the user, who decides, and a coding agent that later
implements the work packages without having seen the analysis behind them. Follows
`docs/agents/h2-harness-plan.md`, "The confirmation: the score", and
`docs/agents/human-method-plan.md`, step H3. Draft: nothing here is agreed until the user
says so; decisions that are the user's are marked **Decision**.

## Where we stand

The business question: give a door number to the records of `SGM_PORTA` that have
coordinates and no number. `core.street_agent` does it for one record at a time from the
command line, with `Core: Claude Sonnet 5.5`, under `WEIGH_RULE = 2`: only a number read
in a view and marked sure, or a map label confirmed by the address register or by the
neighbours, counts as an answer; every other record gets no number.

| Measured | Result | Source |
|---|---|---|
| Confirmation on 169 rows with known numbers, streets never used before | 60 counted answers (35.5% of records), 11 wrong (18.3%); the agreed bar was at most 20% wrong and at least 25% answered, so it is met, by one answer | confirmation score, 2026-12-09 |
| Uncertainty | with 60 answers the true wrong share could be near 10% or near 30% | Wilson interval, 11 of 60 |
| Size of the job, from 10 independent random-page samples (20,234 rows) on 402 | table 9,995,083 rows; 56% usable (coordinates, status not `Sinónimo`/`Apagado`); **11.3% of all rows, 20% of the usable ones, have no digit in the door label: about 1.13 million records** (between-sample spread 0.5 points, so about 1.10 to 1.16 million) | `random_rows.py` |
| Precision level (`NIVEL_PRECISAO`) | no-number rows are 77% level 1, 21% level 2, 1% level 3, under 1% levels 4 and 5; the numbered rows are 68% and 29%; the 169 test rows were 60% and 35%. Weighted to the no-number mix: about 39% answered, about 19% of counted answers wrong (level 1: 9 of 44 wrong, level 2: 1 of 15; far too few to tell them apart) | `random_rows.py` and `score_by_level.py` |
| Cost per record | 153 thousand gateway input tokens (gross: the gateway counts cached tokens in them, see WP4), 8.7 gateway calls, 7.3 Street View images (EUR 0.047), one road map, two aerial photographs; measured again 2026-12-22: $0.075 to $0.097 a record in gateway tokens at list price, 83% to 88% of the input tokens read from the cache (see WP5) | confirmation run |
| Cost per counted answer | 432 thousand input tokens and EUR 0.13 Street View | same, divided by 60 |
| At 1.13 million records | about 173 billion input tokens, 9.8 million calls, EUR 53 thousand Street View, about 440 thousand counted answers (39%) | scaled |
| Time | about 40 seconds per record, one record at a time: 1.13 million records would take about 1.4 years in one process, 10 days in 50; measured 2026-12-22: about 47 seconds a record for a worker, 480 records an hour with 8 workers while the aerial service is fast, so about 80 to 100 days for 1.13 million records; 16 workers not established (see WP5) | confirmation run, scaled |

What none of this shows:

1. **Transfer.** Every test row had a registry number. The target rows have none, so
   they cannot be scored against the registry, and they may differ in ways the precision
   level does not show (new buildings, rural roads, other pin sources).
2. **Price.** The gateway's Core-tier price per million input tokens is not known (the
   cost estimator failed on 2026-12-09, left for later). Every USD 1 per million costs
   about USD 173 thousand at full scale.
3. **What an answer is worth.** Whether EUR 0.13 of Street View plus the token cost per
   counted answer, with about 1 in 6 wrong, is acceptable is a business judgement.

## Decisions (user)

| # | Decision | Recommendation |
|---|---|---|
| D1 | The Core-tier price, from the gateway's Usage tab or the people who run it | Do first; it costs nothing and sets what everything below may cost. |
| D2 | The most the business will pay per counted answer, and the most it will pay in total | Needed before phase 3. |
| D3 | Where answers go. Only a results file (CSV, one row per record: number, sure/evidence, and the row key), or also a staging table | Results file only. No write to the company database from this tool. The business decides what happens to a proposed number, and 1 in 6 wrong means it must stay a proposal. |
| D4 | The reference for the pilot (phase 1). There is no registry number for these rows, so the reference is the user's own blind reading, as in H1 | Yes, see phase 1. The user's own readings differed from the registry on 19% of rows in H1, so this is a noisy reference; the gate is set against a baseline measured the same way. |
| D5 | Whether the national aerial service (DGT WMS) may be used at this volume: two requests per record, 4 million in all | Ask the service owner, or plan a local copy of the photographs for the areas worked. |
| D6 | Order of work | Pilot first (phase 1), because transfer can end the project and cost can only be tuned. Phase 2 can start in parallel at no risk. |

## Rules

These hold for every work package, in addition to `AGENTS.md`.

- **What the model sees is frozen.** `INSTRUCTION`, `PUSHBACK`, the maps, `VIEW_SIDE`,
  `MAX_VIEWS`, the panorama selection, `WEIGH_RULE`, `REGISTER_AGREE_M`, the model and
  the reasoning effort do not change in this plan. A change to any of them changes the
  measured result and needs a new confirmation on fresh rows with a bar fixed beforehand.
  Changes that do not alter the model's input (caching, throughput, selection of
  records, output files) are allowed, because the confirmation stays valid.
  `settings.json` and its folder guard keep enforcing this.
- **No scan of the company database.** Record selection uses bounded seeks on the leading
  `ID_RUA` index, as `core.eval_extract` does: session settings with lock timeout and
  read-uncommitted, 30 second timeout, no `COUNT` over the table.
- **Counts only in logs, docs, tests and commits.** No coordinates, labels, street names,
  panorama ids, numbers or model text. Outputs with real data stay outside the repo.
- **No paid or live call by the agent** that implements this. The user runs paid steps
  after their own go, as in the earlier plans. Tests use mocked transports.
- A result that fails its gate is reported as it is. A rule fixed before a run is not
  changed after it, and nothing is tuned on the pilot rows.

## Considered, and not planned (measured on the confirmation run)

- **Skip records with no panorama.** 19 of 169 records (11%) had none within 45 m. Each
  took one step (one gateway call) and no views, 19 of 1,470 steps (1.3%), and 2 of them still got a
  counted answer from the maps. Skipping saves almost nothing and loses 3% of answers.
- **Cap the views per record.** Counted answers took a median of 5 views, at most 16.
  A cap of 12 loses 4 of 60 counted answers (7%) and saves 58 of 1,276 views (4.5%); a
  cap of 10 loses 9 (15%) and saves 138 (11%). Records without a counted answer used 71%
  of all calls, but nothing known at the start tells them apart from the others. It also
  changes what the model can do, so it would need a new confirmation.
- **Smaller pictures or fewer maps.** Same reason: they change the input.
- **A cheaper model.** `Lite` models misread the digits that Sonnet reads (earlier
  runs). Not revisited here.

## Phase 1: does it transfer? (the pilot)

Goal: measure, on real records without a number, the share that gets a counted answer
and how often a counted answer matches what the user reads on the street.

### WP1: select records that have no number

`core.eval_extract --no-number` draws records with coordinates, a usable status and no
door number (a label with no digit, or empty). Reworked on 2026-12-09, see below: the
draw is from random pages of the table, not street by street.

### WP2: the sheet the user reads blind

`scripts/blind_test.py` gains what the pilot needs: a `sheet` for the records the model
gave a counted answer for (taken from the model's answers file; the sheet shows ids and
map links only, never the model's number), and a `compare` that sets the user's filled
sheet against the model's answers and prints counts: records both answered confidently,
agree, suffix only, differ, and records the user could not read. Reuses `read_sheet`,
`_answer`, `_compare` and the prefix rule. Tests with synthetic sheets.

### WP3: baseline

Not code. The same comparison on the 50 rows of run B, whose blind sheet the user filled
in: `cross` between the user's sheet and the rule-2 answers of run B gives the share of
counted answers the user could also read and the share that agree. This is what the pilot
is held against, because the user's reading is not the truth either.

Result (2026-12-09), run B's 50 rows, the model's 22 counted answers under the final
rule, the user's blind sheet from H1:

| | Records |
|---|---|
| Model's counted answers | 22 |
| The user also read a confident number | 20 (91%) |
| Both gave the same number | 19 |
| Both answered, different numbers | 1 |
| Only the model answered | 2 |
| Same number, and the registry differs | 1 |

Agreement when both answered: 19 of 20 (95%). Against the registry the same 22 answers
were right 19 times (86%). So agreement with the user runs about 9 points above
agreement with the registry: the user and the model make the same mistakes where the pin
is ambiguous. A gate on agreement with the user must therefore be higher than the
registry bar's 80% right to be as strict: 80% plus 9 points is about 90%.

### Extract result (2026-12-09): too few rows from a street-by-street draw

`eval_extract --no-number --seed 5` on 402 gave 55 rows in `dev.xlsx` and 16 in
`holdout.xlsx`, not the 150 to 200 expected: of 754 usable rows read (the first 100 of
each of 60 streets) 71 had no number. The pilot is not run on those 55 rows: about 20
counted answers would give a gate result accurate to only about 15 points.

The first size estimate (2.06 million) was wrong. Its 20 evenly spaced seeks on the
street-id range fell mostly into one gap and read the same 2,000 rows 13 times; its
shares came from about 8 distinct areas (11% to 55% without a number). 10 independent
random-page samples (`random_rows.py`) give the real figures, in "Where we stand".
They also show that the no-number records are scattered, not grouped: 2,197 distinct
streets among 2,284 sampled no-number rows, at most 5 per street; and that rows
of one page are not grouped by it (between-sample spread 0.5 points, under the 0.7
points chance alone would give). A random-page draw is therefore a random sample of the
records, which the street-by-street draw is not (it favours tiny streets).

WP1 is reworked accordingly: see "Reworked WP1".

### Reworked WP1 (2026-12-09)

`eval_extract --no-number` replaces the street options. It reads up to 6 random-page
draws (`TABLESAMPLE SYSTEM (2000 ROWS) REPEATABLE (seed * 1000 + n)`, read-uncommitted,
lock timeout 5 s, 30 s query timeout, the usual `_STREET_FILTER` of coordinates and
status), keeps the records without a number, at most `--rows-per-street` (default 5; use
1 or 2 for the pilot) of a street, and stops when 200 dev and 50 holdout rows are found.
Dev and holdout share no street. The streets of `--base-dev` (not copied) and of every
`--exclude-streets-of` workbook are left out. Repeated draws of the same row count once.
Output is counts only: `dev_rows`, `holdout_rows`, `random_draws`, `rows_sampled`,
`rows_with_a_number`, `streets_with_a_record`. One draw yields about 220 records without
a number (11.3% of the rows), from about as many streets, so one or two draws are
enough. Without `--confirm-query` it prints the plan of the draw and queries nothing.

Extract run on 402 (2026-12-09, `--no-number --rows-per-street 2 --seed 6`, four earlier
workbooks excluded, output `n6`): 200 dev rows and 50 holdout rows from one draw. The draw
read 1,254 usable rows, 983 with a number and 271 without (21.6%, in line with the 20%
of the size estimate), on 264 streets. The 55 rows of the earlier street-by-street
extract (`n5`) are discarded.

### Run (user's go)

Run `core.street_agent run` on the 200 records, model, settings and code as frozen in the
confirmation, `--max-input-tokens` raised for the run (200 records take about 31 million
tokens and EUR 9.4 Street View; the cap is 25 million per folder). The user then reads
the counted answers' records blind, about 66 of them, about 2.5 hours at the H1 pace.

### Gate (fixed here, before any pilot row is run; the user may change it before the run)

- **Answered:** at least 25% of the 200 records get a counted answer (the same bar as
  the confirmation, measured directly, needing no reference).
- **Agreement (fixed by the user, 2026-12-09, option 1):** among counted answers where
  the user also reads a confident number, suffix differences counted as disagreements:
  **at least 90% agree is a pass; 85% up to 90% is unclear; below 85% is a fail.** It is
  90% and not the registry bar's 80% because agreement with the user runs about 9 points
  above agreement with the registry (WP3). The baseline from WP3, 95%, is reported next
  to it. `compare` prints the band as `agreement_band`.
- **Also reported:** the user's confident reads as a share of counted answers, the
  precision-level mix of the pilot (through `score_by_level.py`'s lookup), the mix of
  evidence, views and tokens per record.

If the gate fails, stop and report. Do not tune on the pilot rows.

### Built (2026-12-09): WP1 and WP2

- WP1: see "Reworked WP1".
- WP2: `scripts/blind_test.py pilot-sheet WORKBOOK ANSWERS --output SHEET` and
  `compare PERSON_SHEET ANSWERS`. `compare` needs no workbook. Its `pilot_gate` holds the
  two shares of the gate, whether the answered share meets it, and the agreement band
  (`pass`, `unclear`, `fail`) once the user fixed the agreement gate; there is no overall
  verdict.
- The agent needs no change: `street_agent run` takes the pilot's `dev.xlsx` as TARGETS,
  and its case ids (`c0001`, ...) are the ones `blind_test` uses.
- Done since: WP3, the baseline, and the agreement gate (below). D4 is decided: the
  user's blind reading is the pilot's reference, with a 90% gate.
- Still to do for the pilot: the extract and the run itself, each on the user's go.

### Pilot run result (2026-12-09): the answered share is not met

The run (`v2-pilot`, 200 records, `Core: Claude Sonnet 5.5`, code frozen at `9f4d89d`)
started 15:53 and ended 18:35 (about 49 s per record, one process, no early stop, no
resume). Counts only:

| | Records | Share of 200 |
|---|---|---|
| Counted answer (sure read 14 + label confirmed 7) | 21 | 10.5% |
| A number given but not counted (guess) | 57 | 28.5% |
| No number (the model says the door has none) | 39 | 19.5% |
| Cannot tell | 83 | 41.5% |

- The gate's answered share is 25% (50 of 200); the pilot reached 21. **The gate fails
  on the answered share, before any reading by the user.** The confirmation's 35.5% on
  records with a known number did not transfer to records without one.
- The 57 uncounted numbers by evidence: label unconfirmed 22, nothing 12, doubtful read
  13, read confirmed 3, register 7. By the answer rule none counts.
- Counted answers in the confirmation were 26 label-confirmed of 60 (43%); here 7 of 21
  (33%) and, because far fewer records reach a counted answer, 3.5% of the 200 against
  15% of the 169.
- Cost: 29.7M input tokens (148.6k per record), 0.39M output tokens, 1,685 gateway
  calls (8.4 per record), 1,423 Street View images (EUR 9.11, 7.1 per record), 400 aerial
  maps and 200 road maps; views by aim: pin 664, view point 438, heading 302, map point
  46; 627 close views; 35 pushbacks. The cost per counted answer is about 1.4M input
  tokens and EUR 0.43 Street View.
- The gate is not changed after the run and nothing is tuned on these rows.

### Pilot reading result (2026-12-09): the agreement is met, on 14 answers

The user read the 21 counted records blind (the user gave each reading in chat, the
sheet was typed from them; the model's numbers were not seen). `blind_test.py compare`,
counts only:

| | Records |
|---|---|
| Counted answers on the sheet | 21 |
| The user gave a confident number (sure or fairly) | 14 (67%) |
| ... the model's number is the same | 14 |
| ... differs in a suffix only / differs | 0 / 0 |
| The user gave a guess | 2 |
| The user could not tell (`?`) | 2 |
| The user found no number at the entrance | 3 |

- By the model's evidence: sure reads 13 of 13 the same, confirmed labels 1 of 1.
- **Agreement 14 of 14 (100%): the 90% band is `pass`.** The sample is small: with 14 of
  14 the lower 95% bound is about 81%, so this does not show 90%. The copy of
  `blind_test.py` that ran on 402 was the older one (it printed 80% as the share
  needed, no band); the figures are the same and the fixed 90% gate is applied here.
- **Not in the gate, but relevant:** on 3 of the 21 counted answers the user found no
  number at the entrance (a barrack with no door, a house under construction, an
  abandoned house), where the model gave a counted number. On 4 more the user could not
  read a number with confidence. So of the 21 counted answers, 14 are confirmed by the
  user, 3 are contradicted in the sense that the user saw no number, and 4 are
  undecided. The accuracy of the counted answers lies between 67% (14 of 21) and 100%.
- **Verdict by the fixed gate:** the answered share fails (21 of 200 against 50), the
  agreement passes (14 of 14). The gate has two parts and both have to be met, so
  the pilot fails. By the plan, stop and report; the gate is not changed and nothing is
  tuned on these rows.

### Decision (user, 2026-12-09): the pilot is invalidated, the bar stays

After the reading the user judged the pilot badly planned and invalidated it: only the
21 counted answers were read, so the pilot measured how accurate the counted answers
are but not how many of the 179 other records had a number a person could read. The
user will not read a sample of those 179 and does not want the bar changed.

- **The bar stays** as fixed before the run: at least 25% of the records answered, at
  least 90% agreement. It is not lowered to fit the 10.5%.
- **The pilot is not evidence** for or against the application. The counts above stay
  as a record of what the run measured; nothing is concluded from them, and nothing is
  tuned on these rows.
- **Phases 2 and 3 are not started.** They were to follow a passed phase 1, and phase 1
  has neither passed nor failed validly. Whether and how to test the transfer to records
  without a number is open; no new run without the user's go and a gate fixed before it.
- **Still unused:** `C:\dnd\eval\n6\holdout.xlsx` (50 no-number rows) and
  `C:\dnd\eval\n4\holdout.xlsx` (35 rows).

### Coverage count (2026-12-22): imagery does not explain the low answered share

The pilot's rows and its answers file no longer exist (its run folder was deleted on this
PC on 2026-12-09; `C:\dnd\eval\n6` and the answers file are gone from 402), so its 83
"cannot tell" records could not be counted. `scripts/answer_coverage.py` (free Street
View metadata requests, counts only, the agent's own `nearby_panoramas`) was run on 402
on two other sets. `n7` is a fresh draw of records without a number, made as the pilot's
was (`eval_extract --no-number --rows-per-street 2 --seed 7`: 200 dev rows and 50
holdout rows, 2 random draws, 2,324 rows sampled, 482 streets).

| Nearest panorama within 45 m | Confirmation (169 numbered rows) | `n7` (200 rows without a number) |
|---|---|---|
| None | 19 (11%) | 32 (16%) |
| Over 20 m away | 31 (18%) | 27 (13.5%) |
| Within 20 m | 119 (70%) | 141 (70.5%) |

The confirmation's outcomes by coverage:

| Nearest panorama | Records | Counted | Cannot tell | Number, not counted | No number |
|---|---|---|---|---|---|
| Within 20 m | 119 | 53 (45%) | 2 (2%) | 58 | 6 |
| Over 20 m | 31 | 5 (16%) | 6 (19%) | 16 | 4 |
| None | 19 | 2 (11%) | 13 (68%) | 4 | 0 |

- **The coverage mix is the same.** The share with a panorama within 20 m is 70% in both;
  the 5 points more without any panorama in `n7` are within chance (z about 1.3).
- **Imagery does not explain 10.5% against 35.5%.** The confirmation's counted share by
  coverage group, applied to `n7`'s mix, predicts about 35% counted answers; the pilot got
  10.5%.
- **Estimate, taking `n7` as a stand-in for the pilot's rows** (the same kind of draw, not
  the same rows): about 20 of the pilot's 83 "cannot tell" records had no imagery and about
  60 had it, which is about 36% of the records with a panorama against 5% (8 of 150) in
  the confirmation.
- **The model's notes agree with the metadata.** 12 of the confirmation's 21 "cannot tell"
  notes say there is no Street View, and the metadata finds none for 13.
- **Limits.** `n7` is not the pilot's sample, so the pilot's own coverage may differ by a
  few points; imagery may have changed since 2026-12-09; one metadata request timed out
  (`ReadTimeout`), which can undercount the panoramas of at most one `n7` record.
- **Not shown:** whether the records that have imagery and got no counted answer have a
  number to read. That would need a person to read them, which the user has ruled out. The
  bar and the invalidation of the pilot stand; no run is proposed.
- **Files.** `n7` (on 402, `C:\dnd\eval\n7`) has had no model run. The `n6` holdout no
  longer exists. The `n7` workbooks hold real coordinates and belong on the cleanup list;
  the checkpoints next to the workbooks and the two result files `confirm-coverage.json` and
  `n7-coverage.json` hold counts only.

### Retest (2026-12-22, draft): what a person can read, and what the model answers

The user asked for a retest of the transfer to records without a number and fixed R1 to
R3 below on 2026-12-22. **No run starts without its own go, after the free preview.** The
pilot failed to say how many of its records had a number a person could
read, because only the 21 counted answers were read. The retest reads a random sample of
the others as well, so that the answered share can be set against what is attainable.

**Expected result, stated before the run.** The pilot answered 10.5% and the coverage
count found no imagery reason for it. A fresh run will most likely fail the answered-share
bar of 25% again. The retest is worth running for the reading of the ceiling, not for a
pass.

- **Rows.** `n7\dev.xlsx` (200 records, 2026-12-22, never run, never read). `n7\holdout.xlsx`
  (50) stays unused.
- **Run.** `core.street_driver` over the 200 rows, `Core: Claude Sonnet 5.5`,
  `WEIGH_RULE = 2`, code as on `main` (`b2c9c55`). Since the pilot's frozen commit
  (`9f4d89d`) the agent changed only in its ledger (cache split, waits), map retries, a
  stop file and the driver; the review of that diff found nothing in what the model is
  shown, and a test should confirm it before the run. About 4 workers (the trial measured
  4 at 0.72 of four times one worker; 8 passed provisionally): about an hour. Cost at the
  trial's rates: about USD 15 to 20 in gateway tokens at list price and about EUR 9
  Street View. Its own go, with the preview first, as before.
- **Reading, blind (the person's time).** One sheet, in random order, with ids and map
  links only: every counted answer (about 20 at the pilot's rate; as in the pilot, for
  agreement) and a random sample of **K** of the uncounted records (for how many have a
  readable number). The person cannot tell which is which and never sees the model's
  numbers. At the H1 pace (about 2.3 minutes a record) K = 60 plus about 20 counted
  records is about 3 hours. **Decided (R1, 2026-12-22): K = 60.** With K = 40, 60 or 80 the 95% interval of
  the share of uncounted records a person reads is at most plus or minus 15, 13 or 11
  points.
- **Gate, kept as the user fixed it on 2026-12-09:** at least 25% of the 200 records get a
  counted answer, and among counted answers where the person also reads a confident
  number, at least 90% agree (85% to 90% unclear, below 85% fail; a suffix difference
  counts as disagreement). Not lowered.
- **Also reported, with the reading fixed now.** `R`: the share of all 200 records for
  which a person reads a confident number (the counted answers read confidently plus the
  uncounted records' sampled share scaled to their number), with its interval. `A/R`: the
  counted share over `R`.
  - `A` at least 25% and agreement at least 90%: the bar is met.
  - `A` below 25% and `R` below 25%: the bar as written is out of reach for these
    records whatever the model does. Nothing is tuned; the user decides whether the bar
    suits them.
  - `A` below 25%, `R` at least 25% and `A/R` below one half: the model misses numbers a
    person reads. Work on the method is justified, on the kinds of record the sample shows.
  - Anything else: the user decides. **Decided (R2, 2026-12-22): these thresholds, as written.**
- **Counted answers where the person found no number at the entrance** (3 of the pilot's
  21) are reported next to the gate. The gate counts agreement among confident readings
  only, as before, so those 3 did not count against the model: with them the pilot's
  agreement would have been 14 of 17 (82%). **Decided (R3, 2026-12-22):** the gate stays as
  fixed; they are reported beside it, not counted as disagreements.
- **Built for this (free, tests with synthetic sheets, 2026-12-22):**
  `blind_test.py pilot-sheet --uncounted K` adds the random uncounted records;
  `compare` tallies the person's reading of the uncounted rows and prints a `retest`
  block: `R`, `A/R` with 95% Wilson intervals, the reading above (`bar_met`,
  `bar_out_of_reach_for_these_records`, `model_misses_numbers_a_person_reads` or
  `the_user_decides`) and whether an interval crosses a threshold. It assumes the
  uncounted rows on the sheet are the random sample `--uncounted` drew.

## Phase 2: cost and speed (no change to what the model sees)

### WP4: prompt caching

Each call re-sends the whole conversation: the instruction, three maps and every view so
far. With 8.7 calls a record, most of the 153 thousand tokens are repeats of earlier
content. Caching the prefix should make the repeats much cheaper; how much depends on
the gateway, so measure it first.

1. Probe (user's go, cents): two calls with the same long prefix through the gateway
   with Claude-style cache markers on the content, and read the usage fields for
   cached tokens. If the gateway drops the markers or does not report cached tokens,
   stop and report it; the rest of this package depends on it.
2. `GatewayReader` marks the last content block of the conversation on each call, so
   the prefix up to the previous turn is read from cache. `ReaderUsage`, `ledger.json`
   and `run_summary` count cached and uncached input tokens apart.
3. The messages' content must not change (same order, same bytes), so caching changes
   the bill and not the answer. A test pins the message list a recorded case produces.
4. Expected effect, to be replaced by the measurement: if cached reads cost a tenth and
   writes 1.25 times the normal price, a record costs roughly a third of today's tokens
   (about 50 thousand token-equivalents instead of 153 thousand). The gateway's actual
   rates decide.

#### Probe result (2026-12-22): the gateway already caches, with or without a marker

`scripts/cache_probe.py --confirm-spend`, 5 calls through `GatewayReader.chat` with the
agent's instruction, response schema, `Core: Claude Sonnet 5.5` and medium reasoning,
synthetic pictures only (no Street View, no record). 38 thousand input tokens, under a
thousand output tokens, all 5 calls answered. Counts only; the raw result is kept
outside the repo.

| Series | Call | Prompt tokens | Read from cache | Written to cache |
|---|---|---|---|---|
| marked (marker on the last block) | 1 | 6,484 | 0 | 6,480 |
| marked | 2 | 8,000 | 6,480 | 1,516 |
| marked | 3 | 9,516 | 7,996 | 1,516 |
| plain (no marker, other prefix) | 1 | 6,483 | 0 | 6,479 |
| plain | 2 | 7,998 | 6,479 | 1,515 |

- **The gateway reports cache use.** Each call's `usage` carries
  `prompt_tokens_details.cached_tokens` and `cache_read_input_tokens` (tokens read),
  `cache_creation_input_tokens` and `prompt_tokens_details.cache_write_tokens` (tokens
  written, with a 5-minute lifetime), next to `prompt_tokens` and `completion_tokens`.
  `prompt_tokens` includes both the read and the written tokens (8,000 = 6,480 + 1,516 +
  4 uncached), so today's `ledger.json` figure is the gross count.
- **A marker is not needed.** The control had no marker and the second call still read
  the first call's whole conversation. Either the gateway adds the marker itself or the
  provider caches by default; the probe cannot tell which. So step 2's marking changes
  nothing for the bill: the agent's calls, which already resend a growing conversation
  with the earlier turns unchanged, were probably already being read from cache.
- **What follows for the plan.** Step 2 shrinks to the accounting: `ReaderUsage`,
  `ledger.json` and `run_summary` count read, written and uncached input tokens apart.
  Nothing the model sees changes, so the confirmation stays valid. The 153 thousand
  tokens per record, and the 173 billion at full scale, are gross figures; the money
  depends on how the gateway bills reads and writes. If it follows the usual Claude
  rates (a read a tenth, a write 1.25 times the normal price), the 3-call series above
  cost 56% of the uncached price, and the relative cost falls further as the
  conversation grows.
- **Not shown.** The probe used synthetic pictures and 2 or 3 calls. It does not give the
  cached share of a real record (8.7 calls, up to 25 views), or whether the lifetime of 5
  minutes holds when a record waits on Street View. Neither can be read from the
  existing runs, whose ledgers only keep gross tokens. The first real run after the
  accounting step will show both.
- **The quickest answer to D1.** The gateway's Usage tab, or the people who run it,
  should show what the confirmation (25.9 million gross input tokens, 169 records) and
  the pilot (29.7 million, 200 records) actually cost, split into cached and uncached.
  That is the real cost per record, better than a list price multiplied by 153 thousand.

#### Built (2026-12-22): the cache accounting

- `ReaderUsage` gains `cache_read_tokens` and `cache_written_tokens`; `GatewayReader`
  fills them from whichever of the gateway's two reporting styles is present
  (`cache_read_input_tokens` or `prompt_tokens_details.cached_tokens`;
  `cache_creation_input_tokens`, `cache_creation_tokens` or `cache_write_tokens`). Other
  readers leave them at 0.
- The street agent's `ledger.json` gets `gateway_cache_read_tokens`,
  `gateway_cache_written_tokens` and `gateway_uncached_input_tokens` (the rest of the
  gross count, never below 0). `gateway_input_tokens` stays gross and is what
  `--max-input-tokens` caps, so the cap is unchanged and conservative.
- `run_summary` adds `input_tokens_by_cache` (gross, read, written, uncached, the share
  read from cache, and `not_split` for calls made before the split was kept). A folder of
  an earlier run has no split and shows none; a resumed one shows its old calls as
  `not_split`.
- No message the model sees is touched, so the frozen settings and the confirmation
  stand. Tests use a mocked gateway.
- The first real run with this code gives the cached share of a real record. Until then
  the 153 thousand tokens per record stay a gross figure.

### WP5: throughput

One process takes about 40 seconds per record. The plan keeps one active job per output
folder and one process per folder, as `AGENTS.md` says, and scales by running several
processes, each on its own street range and its own folder.

- A driver that splits a list of streets into N ranges and starts N processes, each
  resumable (finished records are skipped, as now). **Built 2026-12-22, see below.**
- The token cap per folder is set per batch.
- Measure, in the pilot or a short trial with the user's go: the gateway's rate limit,
  the DGT service's response under N parallel callers, Google's limits. Pick N from that.
- Back off and retry on the gateway's 408/429/5xx (already done) and on map-service
  connection errors (the confirmation run stopped once on one; add the retry).
  **Built 2026-12-22, see below.**

#### Built (2026-12-22): the driver and the map retry

`core/street_driver.py`, `python -m door_number_detector.core.street_driver run|status|merge`.

- **Split.** `run TARGETS --output ROOT --workers N` reads the targets as the agent does,
  deals them round-robin into `ROOT/shard-001` to `shard-N` (a sheet per shard with the
  original row ids and map links, so a case keeps its id and the merged answers match a
  single-process run), and writes `driver.json` with the worker count and a hash of the
  targets. The same command resumes; other targets or another `--workers` are refused,
  because the finished records would not be where the new split looks. Round-robin and not
  contiguous ranges, so that a slow street or area does not fall on one worker. The plan
  said "streets"; the agent's targets carry no street id, and the shards are folders of
  the agent, which share nothing across folders anyway.
- **Workers.** One `street_agent run` process per shard that still has records, started
  2 seconds apart, in its own process group, log in `shard-*/run.log`. The agent's
  settings pass through unchanged (the folder guard in each shard still checks them), so
  the confirmation stays valid. `--max-input-tokens` is the agent's cap per folder: each
  worker has it, the total allowed is N times it, and the plan prints both.
- **Without `--confirm-spend`** it prints the plan and writes nothing: records still to do,
  the most Street View images and cost, gateway calls, the token cap per worker and in
  all. It needs no key.
- **Stopping.** The agent's run loop ends before the next record when a `STOP` file is in
  its output folder, with `stopped_on_request` in its summary and exit code 0. The driver
  uses it: Ctrl-C makes each worker finish its record and end (a second Ctrl-C ends them at
  once and the record under way runs again), and a worker that fails (token cap, gateway
  error) asks the others to stop the same way, so a refused key or a rate limit is not
  hammered by N workers. Stale `STOP` files are removed at the next start. One driver per
  `ROOT`: a lock file with its process id, taken over only if that process is gone
  (POSIX). Stop the driver with Ctrl-C, not by killing it, or the workers keep running.
- **Results.** `merge ROOT` (and the end of every `run`) writes `ROOT/answers.xlsx`, all
  workers' answers in the original order, for `blind_test.py`, and prints the agent's own
  run summary over the summed ledgers, including the cache split. `status ROOT` only
  reads: records done per worker, tokens, whether a driver runs.
- **Map retry.** `GoogleMaps` and `AerialPhotos` now retry a request up to five times
  (2, 4, 8 ... seconds) on a dropped connection or a 408, 429 or 5xx answer; an answer
  still bad after that stops the run as before, with the same plain error. The model's
  input is unchanged.
- **Added 2026-12-22, for the worker-count trial** (`docs/agents/worker-trial-plan.md`):
  the ledger keeps the milliseconds spent waiting for each service (`gateway_wait_ms`,
  `street_view_images_wait_ms`, `google_road_maps_wait_ms`, `aerial_maps_wait_ms`),
  `run_summary`, `merge` and `status` print the mean wait per request as
  `mean_wait_ms_per_request`, and the driver takes `--limit N`. Nothing the model sees
  changes.
- **Checked.** Unit tests with fake processes and a fake clock, a loopback server that
  answers 503 twice, and by hand with real processes and a stub in place of the agent (no
  spend): a full run, a real Ctrl-C and resume, a failing worker, a second driver on the
  same folder.
- **Trial run 2026-12-22** (arms A1 to A6, 232 records, $20.70 of gateway tokens at list
  price and EUR 11.03 of Street View; arms, rules, waits and verdicts in
  `docs/agents/worker-trial-plan.md`, "Results"):
  - From 1 to 8 workers the work scales with flat waits while the aerial service is fast:
    8 workers gave 480 records an hour against 76 for one. The gateway did not refuse or
    slow at 1.3 million gross tokens a minute for 8 minutes.
  - 16 workers is **not established**. The aerial photographs (DGT) were slow from about
    12:20 to 12:48, in the 16-worker arm and in the one-worker arm that followed it, so
    the slowness cannot be put down to the number of workers. N\* is "at least 8, measured
    while the aerial service was fast".
  - The service to watch is the aerial one, not the gateway, Google or this PC up to 8
    workers. D5 gains weight: ask DGT, or hold a local copy of the photographs for the
    areas worked, and make a worker survive a slow spell (today a request still failing
    after five tries stops it).
  - At 8 workers the 1.13 million records take about 80 to 100 days and about $95,000 in
    gateway tokens at list price, if the aerial service stays fast.
  - The aerial service was timed again at 15:14 to 15:18 (33 sequential requests, no
    spend, none of them on a record's coordinates): a mean of 0.92 to 0.96 seconds a
    request, so it had recovered about 2.5 hours after the slow spell. Whether our burst
    caused that spell is still unknown, and single requests say nothing about 16 workers.
    On a plain session 3 of 22 requests failed at once with a `ConnectionError` (the one
    whose text was recorded was `RemoteDisconnected`, a reused connection the server had
    closed); through the agent's own retrying session 11 of 11 were answered, so the retry
    should absorb it, which was not proved.
  - Open: the gateway owners' questions (T2: the period and enforcement of the 1,000,000
    token team-member limit), and whether to re-run the 16-worker arm (about $9.3, over the
    $30 ceiling).

## Phase 3: the application (only if phase 1 passes)

### WP6: selection of the work

A command that lists the coordinate-only records street by street through the `ID_RUA`
index (a list of street ids by seeks, then one query per street), writes a work file per
batch (`ID_RUA`, label, latitude, longitude, the row key), and records which streets
are done. It works in batches of a few thousand records so that a failure costs little.

### WP7: results

One results file per batch: the row key, the number, `sure`, the evidence, and the
panorama count. Counted answers are marked as such; every other record has no number and
is not guessed. The file is for the business to import or review; the tool does not
write to the company database (D3). Existing CLI, web, CSV and database contracts are
untouched.

### WP8: watching quality

- Each batch's summary prints counts: records, counted share, evidence mix, views and
  tokens per record, cannot-tell share. A batch whose counted share or evidence mix is
  far from the pilot's is flagged before the next batch starts.
- A routine sample: the user reads a fixed number of counted answers per batch blind
  and `compare` scores them. A running wrong share above 20% pauses the work.

### WP9: docs

README and the flowcharts: the workflow, configuration (token cap, batches, workers),
outputs and known limits (about 1 in 3 records answered, about 1 in 6 counted answers
wrong, the single-instance assumptions, the aerial and Street View dependencies).

## Done when

- Phase 1: the gate is applied and recorded in `docs/agents/h2-harness-plan.md`.
- Phase 2: the probe's result and the measured cached-token share are recorded;
  tests prove that the messages are unchanged; the driver resumes after a kill.
- Phase 3: a batch of a few thousand records runs end to end on the user's go and its
  summary is within the pilot's range; the full check list of `AGENTS.md` passes.

## Not in this plan

- Writing numbers into the company database.
- Another model, a local model, or a change to the rule or the bar.
- Using the 35-row reserve `n4\holdout.xlsx` as a test of anything new: too small to
  confirm an error rate. A change to what the model sees needs fresh rows (a new extract).
- Building anything into the web application.
