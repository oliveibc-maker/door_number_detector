# Plan: work the way a person does

Created: 2026-12-02. Audience: the user, and the agent that continues this work.
Follows `docs/agents/door-sequence-plan.md`, which stopped before its paid step 3.
Step H1's script is built; nothing else is. The user runs every paid step and every step on 402; all
output stays count-only, as in the earlier plans.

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
did, and is deleted from both once scored. Commands on 402 (the script needs only the
v25 code already there):

```bat
copy /Y "\\tsclient\C\Users\savesantos\Downloads\blind_test.py" C:\dnd\repo\scripts\blind_test.py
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

## Step H2: the model works the same rows (agent builds; user runs; under EUR 15)

Built only after H1 says a person can do it.

- Per record the model gets a map image with the pin and the panorama positions, then
  asks for views itself: which panorama, heading, pitch and zoom. It may step along the
  street. At most 25 views per record.
- It answers with a number, `none` or `?`, how sure, and what decided it. It never sees
  the registry number.
- Scored on the same 50 rows against the registry and against the user's blind answers.
  The pass rule is fixed after H1 and before the run, from the human result.
- Spend cap: 50 x 25 x EUR 0.0064 = EUR 8.00 for Street View, plus map images and the
  gateway.

Open before H2 can run:

1. **One machine needs both the Google key and the gateway.** 402 has the key and no
   route to the gateway; the PC has the gateway. Either the pilot rows and a Google key
   are allowed on the PC, or 402 gets a route, or the loop runs in two or three transfer
   rounds as Stage 2 did.
2. **Map images go to the gateway.** A map around the pin shows where the record is,
   which Street View tiles already do less plainly. The user decides whether that is
   acceptable; unlabelled satellite images are the fallback.

## Step H3: decide

Human and model results side by side decide between building the method into the
application, changing what counts as an answer, or closing the question. Cost at scale
(views per record times records) is worked out here, not before.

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
