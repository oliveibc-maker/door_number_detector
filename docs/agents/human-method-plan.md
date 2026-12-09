# Plan: work the way a person does

Created: 2026-12-02. Audience: the user, and the agent that continues this work.
Follows `docs/agents/door-sequence-plan.md`, which stopped before its paid step 3.
Step H1 ran on 2026-12-03 and landed in the middle band ("H1 result"). The user then agreed
the bar for H2: at most 25% wrong with at least 50% answered. H2 ran on the 50 rows on
2026-12-05 and failed the bar: 39% wrong with 62% answered ("Run 4"). H3 is the user's. The
gaps found in the agent's own code after Run 4, and the plan to close them and test again
on fresh rows, are in `docs/agents/h2-harness-plan.md`. The
user runs every paid step and every step on 402; all output stays count-only, as in the earlier plans.

## Why this plan exists

The user's objection: a person finds these numbers in Street View in a minute, so a good
vision model should manage part of that. Two things in the record support the objection
and one qualifies it.

**Never tried: letting the model do the whole job.** In every stage so far the model
read one fixed tile at a time and returned text and boxes. Code then chose the door by
distance in metres. The model never saw a map with the pin, never chose where to look
next and never judged which building the pin belongs to. "Let the model decide" was
listed as an idea in the 2026-12-02 handoff and not taken up.

**Too broad: "the record coordinate is the limit".** The record offset check measured
that choosing the nearest door by metres fails with these coordinates (median 6.1 m
from the address point with the same number; step 1 gave 3 correct, 5 wrong). That
result stands, and stopping the paid step 3 was right. It says nothing about a method
that uses what a person uses: which building the pin sits on, and which entrance
belongs to that building.

**The qualification: the manual set was a different task.** The 25 manually checked
rows (`data/compare/guided_manual_labels_20261110.csv`, not in the repository) were
checked with the registry number known. Counts from its notes:

| Fact | Count |
|---|---|
| Rows checked | 25 |
| Number found (`number_visible`) | 17 |
| Not confirmed (`uncertain`), or no number on the entrance | 7, 1 |
| Found number equals the registry number | 16 of 17 |
| Notes saying the pin is not on the right building or door | 3 of 17 |
| Notes saying the number only appeared after stepping sideways | 2 of 17 |
| Suffix found only after a second look (plain number seen first) | 1 of 17 |

Confirming a known number is easier than naming an unknown one. With the pin up the
street or on the neighbouring plot, a person who knows the number still finds it; a
person who does not would name the neighbour or hesitate. Coordinate-only records have
no number to confirm. So nobody has yet measured how well a person does the actual
task, and the 5% wrong limit may be out of reach for a person too.

## Step H1: blind human test (user, free, about 2 hours)

The question: given only the pin, how often does a person name the registry's number?
The development workbook holds no street name, and the map shows it anyway.

1. `scripts/blind_test.py sheet` picks 50 rows of the N3 development set that nobody
   checked by hand and that have one registry number: those among the first 47 rows
   (the ones Stage 2 captured) first, then a seeded random draw from the rest. Never
   the 17 confirmed rows, never the holdout. It writes a sheet with a row id (the
   capture's case id) and a Google Maps link to the pin, in shuffled order. The number
   is not in the sheet, and an existing sheet is never overwritten.
2. The user works through the sheet as they normally would, and fills four columns:
   `NUMBER` (the number, `none` for an entrance without one, or `?`), `SURE` (`sure`,
   `fairly`, `guess`), `DECIDED_BY` (`pin on the building`, `numbers of the
   neighbours`, `other`) and `PIN_MISPLACED` (`yes`, `no`).
3. `scripts/blind_test.py score` compares the sheet with the registry on 402 and prints
   counts: numbers given, agreeing, differing only in the letter suffix, differing;
   each split by how sure, by what decided it and by whether the pin looked misplaced.

The sheet holds coordinates. It moves between 402 and the PC as the first manual sheet
did. The PC copy is deleted once scored; the 402 copy is kept until H2 is finished or
dropped, because H2 compares with its answers. Commands on 402 (the script needs only
the v25 code already there):

```bat
copy /Y "\\tsclient\C\Users\NAME\Downloads\blind_test.py" C:\dnd\repo\scripts\blind_test.py
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe scripts\blind_test.py sheet C:\dnd\eval\n3\dev.xlsx --output C:\dnd\eval\blind-sheet.xlsx
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe scripts\blind_test.py score C:\dnd\eval\n3\dev.xlsx C:\dnd\eval\blind-sheet.xlsx > C:\dnd\eval\blind-score.json
```

Fixed before the run. The registry itself is wrong now and then (1 of 17 in the manual
set), so about 6% disagreement is the floor.

| `sure` and `fairly` numbers that differ from the registry | Meaning | Next |
|---|---|---|
| 10% or less | A person can do it | H2 |
| 10% to 25% | A person can do it with errors the business must accept or not | The user decides the acceptable error; H2 only against that bar |
| Over 25% | The pin does not identify the door for anyone | Stop; only confirming known numbers remains workable |

A number that differs only in its letter suffix counts as differing, as in the
machine's scoring. With 50 rows these shares are rough (3 wrong of 30 answered is
anywhere from 2% to 27%). The split by what decided it matters as much as the total: it
says what the model has to imitate.

## H1 result (2026-12-03)

The user answered in chat, one row at a time, without seeing the registry number. The
agent wrote each answer into the sheet with the user's words as the note, and filled
`SURE`, `DECIDED_BY` and `PIN_MISPLACED` from those words.

| Over the 50 rows | Rows |
|---|---|
| The registry's number | 25 |
| Another number, `sure` or `fairly` (2 differ only in the suffix) | 6 |
| Another number, `guess` | 2 |
| `?` | 12 |
| `none` | 4 |
| Two candidates, so not one number | 1 |

| `sure` and `fairly` numbers | Given | Differing |
|---|---|---|
| All | 31 | 6 (19%) |
| `sure` | 22 | 4 |
| `fairly` | 9 | 2 |
| Seen on a building | 24 | 5 |
| From a map label or the Street View address | 7 | 1 |

**By the fixed rule: 10% to 25%, so the user decides the acceptable error, and H2 runs
only against that bar.**

- The band does not hang on single choices: counting the guesses gives 8 of 33 (24%),
  counting suffix differences as agreeing gives 4 of 31 (13%), and dropping the one
  answer changed after the agent's explanation leaves it between 17% and 20%.
- With 31 numbers the share is rough: a 95% interval is about 9% to 36%.
- The 5% wrong limit of the earlier plans would allow 1 differing number in 31. A person
  meets it only if at least 5 of the 6 are errors in the registry. Not checked.
- The earlier machine result (Stage 2: 7 correct, 9 wrong on 44 rows) is on a different,
  overlapping set of rows.

## Method observed during H1 (first 17 rows, 2026-12-02)

Recorded at the user's request, before continuing the test:

1. Look at the satellite view first, from straight above, and find the tip of the pin.
   Decide the side of the street and the building from it.
2. Only then use Street View: turn and walk to that building, zoom, read the number.
3. Do not trust where Street View opens or which way it faces.
4. Do not take the address in the Street View box as the record's number: it sometimes
   belongs to another building.

Counts from the user's notes on those rows, as the agent reads them. "Wrong" is the
user's judgement here, not a comparison with the registry.

| Street View as opened from the pin | Rows |
|---|---|
| Faced the wrong side, the back of the building or another street | 6 |
| Near the right place, but the user had to turn or move to find the door | 7 |
| No such problem noted | 4 |

| Address in the Street View box | Rows |
|---|---|
| Another number than the user chose, or one the user rejected | 7 |
| The same number the user found | 4 |
| The only source of the user's number | 1 |
| Not noted | 5 |

A house label in the satellite view gave or supported the number in 5 rows; in 2 of
them no number was seen on the building.

Limits:

- The pin is not always right either. In the record offset check, records sat a median
  4.6 m across the road from the address point with their number. With the pin on the
  road, nothing on screen may settle the side.
- One answer was changed after the agent explained which view to trust. Its note in the
  sheet says so.

## Step H2: the model works the same rows (built 2026-12-03; user runs; under EUR 15)

`core.street_agent`. For each record the model (GPT-6 Luna through the gateway, medium
reasoning) is given:

- three north-up maps with the pin and up to 12 panoramas within 45 m drawn on them: DGT
  aerial photographs (OrtoSat 2023, 30 cm, mainland only) at zoom 19 and 20, and Google's
  road map of the zoom 20 frame, which prints house numbers where Google has them;
- with `--address-db`, the INE points within 40 m and their numbers, drawn on the aerial
  photographs only;
- with `--geocode`, Google's street and number at the pin and at each panorama it views;
- the method observed in H1, as instructions.

It then asks for views, at most 25 per record: a panorama, a direction (at the pin, at a
point of the close map, or a compass heading), pitch and field of view. It moves between
the drawn panoramas; it cannot walk elsewhere. It answers with a number, `none` or `?`,
how sure, what decided it and whether the pin looked misplaced.

It is never given the registry number or the user's answers (only `ID` and `MAP` are
read from the blind sheet), and no coordinate as text. The maps, the views and Google's
street and number do go to the gateway.

Pass rule, agreed with the user on 2026-12-03 before H2 was built: **at most 25% of
answers wrong, with at least 50% of records answered** (25 of the 50).

- An answer is one number marked `sure` or `fairly`. A guess, `none`, `?` or two
  candidates is not an answer.
- Wrong is any difference from the registry number, including only the suffix.
- On these definitions the user passes: 31 of 50 answered, 6 wrong (19%).
- 7 of the user's 31 answers came from a map label or the Street View address (6 of them
  matching the registry). Without those two sources the user would have answered 24 of
  50, one short of the bar.

### Order of the runs

Instructions and settings may change only on the 17 hand-checked rows. They are frozen
before the 50 scored rows are run, and the 50 are run once.

| Run | Street View, at most | Maps and addresses, at most |
|---|---|---|
| 1. `probe`: one record's maps, to see whether house numbers show | none | USD 0.01 |
| 2. 2 hand-checked rows: does the loop work | EUR 0.32 | USD 0.14 |
| 3. All 17 hand-checked rows (continues run 2), scored on the PC | EUR 2.72 in total | USD 1.14 in total |
| 4. The 50 rows of the blind test | EUR 8.00 | USD 3.35 |

Google is paid for one road map per record; DGT's photographs are free.

The maximums assume every record uses 25 views. Gateway fees come on top; from the
Stage 2 price they are estimated at under USD 5 for all runs. A run stops at 25 million
input tokens per output folder. A restarted run skips finished records and reuses
fetched images.

On the PC, from the repository root, with `GOOGLE_API_KEY`, `AI_GATEWAY_BASE_URL`,
`AI_GATEWAY_API_KEY` and `AI_GATEWAY_MODEL` in `.env`. `SHEET` is the filled blind sheet
in the Windows Downloads folder. Without `--confirm-spend`, `probe` and `run` only print
what they could spend.

```sh
export PYTHONPATH=src
H2=~/dnd-eval-envs/h2
DEV=data/compare/guided_eval_manual_confirmed_20261110.xlsx
SHEET=/mnt/c/Users/NAME/Downloads/blind-sheet.xlsx
CLUES="--address-db $HOME/dnd-eval-envs/address/ine-pt-2023.sqlite --geocode"
agent() { uv run --locked --no-sync python -m door_number_detector.core.street_agent "$@"; }

agent probe "$SHEET" --output $H2/probe $CLUES --id c0051 --confirm-spend
agent run $DEV --output $H2/dev $CLUES --limit 2 --confirm-spend
agent run $DEV --output $H2/dev $CLUES --confirm-spend
uv run --locked --no-sync python scripts/blind_test.py score $DEV $H2/dev/answers.xlsx
# The 50 rows ran without Google's address (no --geocode), as the 17-row rerun did.
agent run "$SHEET" --output $H2/full --address-db $HOME/dnd-eval-envs/address/ine-pt-2023.sqlite --confirm-spend
agent compare "$SHEET" $H2/full/answers.xlsx
```

Score the 50 rows on 402, only once the run reports 50 records done. Copy
`scripts/blind_test.py` (it now prints `h2_bar`) and `$H2/full/answers.xlsx`, renamed
`h2-answers.xlsx`, to the Windows Downloads folder first:

```bat
copy /Y "\\tsclient\C\Users\NAME\Downloads\blind_test.py" C:\dnd\repo\scripts\blind_test.py
copy /Y "\\tsclient\C\Users\NAME\Downloads\h2-answers.xlsx" C:\dnd\eval\h2-answers.xlsx
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe scripts\blind_test.py score C:\dnd\eval\n3\dev.xlsx C:\dnd\eval\h2-answers.xlsx > C:\dnd\eval\h2-score.json
```

The output folders hold coordinates, imagery and numbers read from the street. They stay
outside the repository and are deleted once H3 is decided.

### Result on the 17 hand-checked rows (2026-12-05)

Runs 2 and 3, `Lite: GPT 6 Luna`, medium reasoning, INE points and Google's address
given. Scored against the hand-checked numbers.

| | Records |
|---|---|
| Confident number, right | 7 |
| Confident number, wrong (2 only in the suffix) | 6 |
| `?` or `none` | 4 |

46% of answers wrong with 76% answered: **the bar is not met.** Views per record:
median 5, at most 18, never the cap of 25.

The model's 13 numbers all equal Google's address at the pin. Google's address alone
gives a number for all 17 rows: 11 right, 6 wrong. The model answered every row where
Google was wrong and held back on 4 where Google was right. It never overruled Google's
address, which the user did in 7 of the first 17 blind rows.

Spent on runs 1 to 3: EUR 0.86 Street View (134 images), 17 Google road maps and 81
address requests (about USD 0.45 at list price), 1.65 million gateway input tokens.

### Result without Google's address (2026-12-05)

The same 17 rows, settings unchanged except that Google's address was not given (the
road map, with its house numbers, and the INE points still were).

| | Records |
|---|---|
| Confident number, right | 11 |
| Confident number, wrong (1 only in the suffix) | 5 |
| `?` | 1 |

31% of answers wrong with 94% answered: **the bar is not met, by about one answer.**
`sure`: 12 given, 3 wrong. Decided by "pin on the building": 10 given, 2 wrong. Views
per record: median 7, at most 19.

12 of the 16 numbers equal Google's address at the pin (9 right, 3 wrong). Of the other
4, 2 are right where Google's address was wrong and 2 are wrong. Whether the model read
the door or the road map's house number is not known. Google's address alone on these
rows: 11 right, 6 wrong.

Spent: EUR 0.78 Street View (122 images; the maps and 28 views were reused from run 3),
1.82 million gateway input tokens.

### Run 4: the 50 blind rows (2026-12-05)

Settings frozen from the run without Google's address (`settings.json` identical), run
once. Not yet scored against the labels on 402.

| Model's answer | Records |
|---|---|
| Confident number (13 `sure`, 18 `fairly`) | 31 |
| `none` | 10 |
| `?` | 9 |

62% answered, the same share as the person. Views per record: median 9, at most 23.
`compare` against the person's sheet, confident numbers only:

| | Rows |
|---|---|
| Both answered, same number | 21 |
| Both answered, differ only in the suffix | 1 |
| Both answered, differ | 1 |
| Only the person answered | 8 |
| Only the model answered | 8 |
| Neither answered | 11 |

Of the 8 rows only the person answered, the model said `none` on most. Of the 12 rows
where the person could not tell, the model gave a number on 6.

Spent: EUR 3.01 Street View (470 images), 50 Google road maps (about USD 0.10),
6.03 million gateway input tokens.

Scored on 402 against the registry numbers (2026-12-05):

| | Given | Agree | Differ only in the suffix | Differ |
|---|---|---|---|---|
| All confident numbers | 31 | 19 | 2 | 10 |
| `sure` | 13 | 10 | 1 | 2 |
| `fairly` | 18 | 9 | 1 | 8 |
| Person, H1, for comparison | 31 | 25 | 2 | 4 |

**39% wrong with 62% answered: H2 does not meet the bar** (25% wrong), and is twice the
person's 19%. From the counts alone: on the 21 rows where the model and the person gave
the same number, 15 to 19 agree with the registry; on the model's other 10 numbers, at
most 4 do. The model does about as well as the person where the person also answered,
and is mostly wrong where it answers on its own.

The registry can be wrong too, so on 402 `blind_test.py cross` counts exactly how many
shared numbers differ from it, and what the bar would be if those numbers were right
instead (not the pre-set score):

```bat
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe scripts\blind_test.py cross C:\dnd\eval\n3\dev.xlsx C:\dnd\eval\blind-sheet.xlsx C:\dnd\eval\h2-answers.xlsx > C:\dnd\eval\h2-cross.json
```

With 4 or fewer, the model fails either way. With 5 or 6, the person re-looks at those
rows, not blind this time.

Result (2026-12-05):

| Rows | Given | Person agrees with the registry | Model agrees |
|---|---|---|---|
| Both gave the same number | 21 | 18 | 18 |
| Both answered, different numbers | 2 | 2 | 0 (1 differs only in the suffix) |
| Only the person answered | 8 | 5 | – |
| Only the model answered | 8 | – | 1 |
| Neither | 11 | – | – |

Only 3 shared numbers differ from the registry. Even if all 3 are right, the model is
29% wrong with 62% answered: **H2 fails on the most generous reading**, so no re-look is
needed. Its error comes from rows a person leaves unanswered: there it answered 8 and got
7 wrong, and where it disagreed with the person, the person was right both times.

### Open

1. **Where it runs:** the PC (user, 2026-12-03).
2. **Map images to the gateway:** allowed (user, 2026-12-03).
3. **Satellite maps (2026-12-05):** the Maps Static API refuses `satellite` and `hybrid`
   images for this account and region ([Google's EEA notice](https://developers.google.com/maps/comms/eea/maps-static)),
   and so does the Map Tiles API. The view from above now comes from DGT's OrtoSat2023
   WMS (`https://ortos.dgterritorio.gov.pt/wms/ortosat2023`; its capabilities state no
   fees and no access constraints), which receives each record's surroundings: allowed
   by the user on 2026-12-05. It lines up with Google's road map within a few metres on
   a public square. Outside mainland Portugal the model is told there is no photograph.
4. **House labels:** Google's road map printed a house number on the building at the pin
   for the one record probed (`c0051`); how often it does is not known.
5. **Google's terms:** the user decided on 2026-12-03 not to hold H2 for them (internal
   use). Their text has not been read.

## Step H3: decide

Human and model results side by side decide between building the method into the
application, changing what counts as an answer, or closing the question. Cost at scale
(views per record times records) is worked out here, not before.

### Decision (user, 2026-12-06)

Change what counts as an answer. The application is to give a number only when the model
read it and is sure, or when a map label is confirmed by a second source, and to leave
every other record without a number. On runs B and C that kind of answer was wrong about
1 time in 7, for about a third of the records. The rule is `WEIGH_RULE = 2` in
`core.street_agent`. It was chosen after looking at those runs, so it is confirmed once
on `holdout.xlsx`, with a bar agreed beforehand, before anything is built into the
application. See `docs/agents/h2-harness-plan.md`, "Step H3".

## In parallel, free

- **Where do the coordinates come from?** Geocoded from an address, taken by a
  technician's phone, or placed by hand on a map? The answer says whether the pin is
  meant to be on the building at all.
- **Optional check on 402:** with a building outline file, count how often a record and
  the address point with its number fall in the same outline. Useful if H1 says "pin on
  the building" is what decides most rows.

## Rules carried over

Count-only output, no coordinates or labels in logs, tests or commits; no paid command
run by the agent; the holdout stays untouched; a rule fixed before a run is not changed
after it.

## H2, second version (2026-12-05 and 06)

Plan, runs and results are in `docs/agents/h2-harness-plan.md`. In short: the first
version's zooms missed the doors because of a scale error in our code, and
`Lite: GPT 6 Luna` misread digits that `Core: Claude Sonnet 5.5` reads. With both
changed, the 50 rows of the blind sheet scored 24% wrong with 58% answered (they were
used up by then). The scored run on 77 fresh rows gave **28% wrong with 42% answered: the
bar is not met.** 22% of the fresh rows have no Street View panorama within 45 m.
Answers the model marks `sure` were 20 right of 22 over both runs.

With the answer rule of step H3 (only sure reads and confirmed map labels count), the
confirmation on 169 rows of streets never used before gave **18.3% of counted answers
wrong with 35.5% of records answered (2026-12-09): the bar agreed beforehand, at most
20% wrong and at least 25% answered, is met, by one answer.** The next step is to plan
the work on the application.
