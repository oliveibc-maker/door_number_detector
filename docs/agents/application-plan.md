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
| Size of the job, from a sample of 20 street-ID ranges on 402 | table about 10.0 million rows; about 5.0 million usable (coordinates, status not `Sinónimo`/`Apagado`); about 2.06 million of those have no digit in the door label | `count_coordinate_only.py` v2 |
| Precision level (`NIVEL_PRECISAO`) | no-number rows are 46% level 1, 50% level 2; the 169 test rows were 60% and 35%. Weighted to the real mix: about 33% answered, 15 to 17% wrong | v3 and `score_by_level.py` |
| Cost per record | 153 thousand gateway input tokens, 8.7 gateway calls, 7.3 Street View images (EUR 0.047), one road map, two aerial photographs | confirmation run |
| Cost per counted answer | 432 thousand input tokens and EUR 0.13 Street View | same, divided by 60 |
| At 2.06 million records | about 317 billion input tokens, 18 million calls, EUR 97 thousand Street View, about 730 thousand counted answers | scaled |
| Time | about 40 seconds per record, one record at a time: 2.06 million records would take about 2.6 years in one process, 3 weeks in 50 | confirmation run, scaled |

What none of this shows:

1. **Transfer.** Every test row had a registry number. The target rows have none, so
   they cannot be scored against the registry, and they may differ in ways the precision
   level does not show (new buildings, rural roads, other pin sources).
2. **Price.** The gateway's Core-tier price per million input tokens is not known (the
   cost estimator failed on 2026-12-09, left for later). Every USD 1 per million costs
   about USD 317 thousand at full scale.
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

`core.eval_extract` gains a mode that draws records with coordinates, a usable status
and no door number: a label with no digit, as `count_coordinate_only.py` counts them (the
parser must find no number in it). Same bounded seeks, same sampling of streets from the
index histogram, same exclusion of streets already used (`--base-dev` of every earlier
workbook, so no street of an earlier test is reused). Up to 5 records per
street, 200 in all. The output workbook has `ID_RUA`, `NOME_COMPLETO_PORTA`, `LATITUDE`,
`LONGITUDE`, as now. Count-only preview and `--confirm-query`, as now. Tests with a fake
cursor.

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

- WP1: `core.eval_extract --no-number` draws usable records whose door label holds no
  digit (an empty label counts), up to `--rows-per-street` per street, 200 in `dev.xlsx`.
  The rows of `--base-dev` are not copied in this mode. Their streets, and those of every
  workbook given with `--exclude-streets-of` (repeatable), are kept out of the draw; with
  explicit `--dev-streets` a selected street of an earlier workbook is refused. The
  preview and the counts say which kind of record is drawn (`records`,
  `earlier_workbooks`, `rows_with_a_number`). A holdout of up to 10 further streets is
  written as before and is a reserve of no-number records.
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

### WP5: throughput

One process takes about 40 seconds per record. The plan keeps one active job per output
folder and one process per folder, as `AGENTS.md` says, and scales by running several
processes, each on its own street range and its own folder.

- A driver that splits a list of streets into N ranges and starts N processes, each
  resumable (finished records are skipped, as now).
- The token cap per folder is set per batch.
- Measure, in the pilot or a short trial with the user's go: the gateway's rate limit,
  the DGT service's response under N parallel callers, Google's limits. Pick N from that.
- Back off and retry on the gateway's 408/429/5xx (already done) and on map-service
  connection errors (the confirmation run stopped once on one; add the retry).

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
