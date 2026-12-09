# Plan: close the gaps in the street agent (H2, second version)

Created: 2026-12-05. Audience: a coding agent that implements this plan without having
seen the analysis behind it. Follows `docs/agents/human-method-plan.md`, section
"Run 4". Read that section and `src/door_number_detector/core/street_agent.py` in full
before you start.

You write code, tests and docs. You do not run anything that costs money or calls a
live service; the user does that afterwards ("After the code").

## Background you need

`core.street_agent` lets a vision-language model find the door number of a database
record that has only a coordinate. The model gets three maps with the record's pin, a
list of nearby Street View panoramas, and a loop in which it asks for views and finally
answers. `scripts/blind_test.py score` compares its answers with the registry.

The agreed bar: at most 25% of confident answers wrong, with at least 50% of records
answered. A confident answer is one number marked `sure` or `fairly`. On 50 blind rows
the agent scored 39% wrong with 62% answered and failed. A person on the same rows
scored 19% wrong with 62% answered.

A row-by-row comparison of that run with the person's notes found five gaps in our
code, not in the model's ability to read. The counts below come from that run.

| Gap | Evidence |
|---|---|
| 1. The model cannot point at what it sees. To zoom it must work out a compass heading itself. | 142 of 191 zooms kept the heading of the wide view, so they showed the centre of the picture, not the door. From 183 of the 238 panoramas it used, it looked in one direction only. |
| 2. The prompt sends zoomed views above the doors. It says "pitch usually 0 to 10". | 123 of 195 zoomed views were pitched 3 degrees or more above the horizon. The camera is about 2.5 m up, so doors are at or below the horizon. |
| 3. The prompt lets a map label count as a confident answer. It defines `fairly` as "such as only a map label". | 15 of the 31 confident answers had no number read; 7 or 8 were right. Of the 16 read on a door, 11 or 12 were right. |
| 4. The prompt does not say which door is the record's. | 3 wrong answers were real numbers read on the building's main entrance when the pin was at a numbered garage or side door. |
| 5. `none` is used for "not found", and the model stops early. | The model answered `none` on 10 rows; the person found a number on 6 of them. On three of those it had used 3, 8 and 10 of its 25 views. |
| 6. A run keeps too little to diagnose. | Only the final note and the view angles are stored, not the step-by-step reasoning. |

The person read the number on the door in 10 rows where the model did not. In the rows
whose images were inspected, the model never had a close view centred on the number.

## Rules

These hold for every work package.

- Never run a command with `--confirm-spend`. Never call the gateway, Google or the DGT
  map service. Every test uses the mocked transports already in
  `tests/test_street_agent.py`.
- Do not read `~/dnd-eval-envs`, the Windows Downloads folder or `data/compare`. You
  need no real data. Test fixtures are synthetic: door numbers like 4801, coordinates
  like 41.0, -8.0.
- Everything a command prints is counts and row ids only: no door numbers, coordinates,
  street names, panorama ids or model text.
- Do not change: `MAPS`, `MAX_VIEWS`, `MAX_PANORAMAS`, `REASONING_EFFORT`, the default
  model, `BAR_WRONG_SHARE`, `BAR_ANSWERED_SHARE`, `h2_bar`, `band`, `cross`, or how
  `score` computes `confident_answers`. They are the experiment's fixed settings.
- Keep the changes inside the files each work package names. No new modules, no new
  dependencies, no refactoring of code the package does not touch.
- Follow `AGENTS.md`: `uv run`, Python 3.11, `PYTHONPATH=src`, Ruff, mypy, `unittest`.
  Do not weaken a lint, type or test setting, and do not delete or loosen an existing
  assertion to make a test pass. Where an existing test must change, this plan says so.
- Do not commit or push. Leave the work in the working tree for the user to review.
- If something in this plan contradicts the code you find, stop and report it. Do not
  guess.

Do the work packages in order. Run the focused tests after each one:

```sh
export PYTHONPATH=src
uv run --locked --no-sync python -m unittest tests.test_street_agent tests.test_blind_test -v
```

## WP1: point at a place in a view

File: `src/door_number_detector/core/street_agent.py`.

Add a fourth way to aim, `view_point`: the model names a view it already has and a
point in that picture, and the code works out the panorama, heading and pitch.

1. Add this function next to `_heading`. The formula is checked; copy it as it is.

   ```python
   def direction_of_point(
       heading: float, pitch: float, fov: float, x: float, y: float
   ) -> tuple[float, float]:
       """Compass heading and pitch of the point (x, y) of a square Street View image
       taken at `heading`, `pitch` and horizontal field of view `fov`. x and y run from
       0 to 1000 from the top left corner. The image is a rectilinear projection."""
       half = math.tan(math.radians(fov) / 2)
       right = (x / 1000 * 2 - 1) * half
       up = (1 - y / 1000 * 2) * half
       h, p = math.radians(heading), math.radians(pitch)
       east = math.sin(h) * math.cos(p) + right * math.cos(h) - up * math.sin(h) * math.sin(p)
       north = math.cos(h) * math.cos(p) - right * math.sin(h) - up * math.cos(h) * math.sin(p)
       above = math.sin(p) + up * math.cos(p)
       return (
           math.degrees(math.atan2(east, north)) % 360,
           math.degrees(math.atan2(above, math.hypot(east, north))),
       )
   ```

2. Constants: `AIMS = ("pin", "map_point", "view_point", "heading", "none")` and
   `PITCH_RANGE = (-45, 45)`.

3. `_PROPERTIES` gains three integer fields: `view`, `view_x`, `view_y`. `STEP_SCHEMA`
   needs no other change: it lists every property as required. In `_valid_step`, add
   the three names to the tuple of numeric fields.

4. `_view` takes the list of views taken so far as a fourth argument. For
   `aim == "view_point"`:
   - `view` must be a whole number from 1 to `len(views)`; otherwise return
     `"There is no view with that number."`
   - `view_x` and `view_y` must each be from 0 to 1000; otherwise return
     `"Give view_x and view_y from 0 to 1000."`
   - The panorama is the one of that earlier view (`views[view - 1]["panorama"]`); the
     step's own `panorama` field is ignored.
   - Heading and pitch come from `direction_of_point` with the earlier view's stored
     `heading`, `pitch` and `fov`. The step's own `pitch` is ignored.

   For the other aims nothing changes. Pitch and fov are clamped as now, for every aim.

5. Each entry appended to `views` gains two keys: `"aim"` (the step's aim) and
   `"from_view"` (the view number for `view_point`, else 0). The existing keys stay.

6. The caption of every view image gains one sentence at the end:
   `To look closer at something in this picture, use aim view_point with view N.`
   (N is that view's number.)

Tests to add in `tests/test_street_agent.py` (add `view`, `view_x`, `view_y` with value
0 to the `step()` helper's base first):

- `test_a_point_in_a_view_gives_its_direction`: `direction_of_point` returns, within
  0.01: `(278, 5, 60, 500, 500)` → `(278.0, 5.0)`; `(278, 0, 60, 1000, 500)` →
  `(308.0, 0.0)`; `(350, 0, 60, 1000, 500)` → `(20.0, 0.0)`; `(90, 0, 60, 500, 0)` →
  `(90.0, 30.0)`; `(90, 5, 60, 500, 1000)` → `(90.0, -25.0)`;
  `(344, 5, 60, 270, 590)` → `(329.2, -0.9)` within 0.05.
- `test_the_model_zooms_on_a_point_of_an_earlier_view`: script a view from panorama B
  with `aim="heading", heading=100, pitch=0, fov=60`, then
  `aim="view_point", view=1, view_x=1000, view_y=500, fov=20, panorama="A"`, then an
  answer. The second fetched image must be from panorama B's id at heading 130, pitch
  0, fov 20, and `views[1]` must hold `aim == "view_point"` and `from_view == 1`.
- `test_a_point_in_a_view_that_does_not_exist_fetches_nothing`: `view=3` with one view
  taken, and `view_x=1200`, each give one invalid step and no image.

Existing test to change: `test_the_model_chooses_views_and_answers` asserts that
`pitch=80` is clamped to 30. It is now clamped to 45; change the expected value only.

## WP2: the instruction

File: `src/door_number_detector/core/street_agent.py`.

Replace the text of `INSTRUCTION` with the text below, word for word. Keep the
existing style of the string (backslash line continuations inside paragraphs). WP3
adds the three answer fields the text names.

```text
You find the door number of one record in a database. The record is one door: a house
door, a gate, a shop door or a garage door. It has only a coordinate, shown as the red
ring on three top-down maps: two aerial photographs and Google's road map, which prints
house numbers where Google has them. Maps are north-up: up is compass heading 0, right
is 90.

Work as a careful person would:
1. Look at the maps first, from above. Find the exact centre of the red ring and decide
which building or plot the record belongs to, and on which side of which street. The
ring is often not on the roof but on the road or pavement just in front of the door it
stands for: then the record's door is on the side of the street the ring is nearest to.
Only when the ring is in the middle of the road do the maps not settle the side: look at
the doors on both sides.
2. Then use Street View. The lettered blue dots are the places where photographs exist.
Start at the panorama nearest the ring with aim "pin". A panorama often stands on a back
or parallel street or does not show the building at all, so choose the panorama and the
direction yourself. A door hidden from one panorama is often plain from the next one
along the street: try the panoramas on both sides of the nearest one.
3. Find the door nearest the ring and look at it closely. A door number is small: in a
wide view you usually cannot see it, so a wide view never shows that there is no number.
Point at the door with aim "view_point" and a field of view of 15 to 25. The number can
be above the door, beside it, on the door, or on the gate post, wall or letter box at
the street. If a close view misses the door, point again.
4. The answer is the number of the door nearest the ring, not of the building's main
entrance. A garage or side door with its own number, such as 3A beside 3, is a record of
its own: when the ring is at that door, its number is the answer. When the door nearest
the ring has no number of its own, give the number of the entrance of the same property
and mark it "fairly".
5. The numbers of the neighbouring doors, their order and the odd and even sides help to
settle which door it is. Read them in Street View where you can.
6. House numbers printed on the maps and address-register points are clues, not answers:
they often belong to a neighbouring building. Use them to know what to look for, then
read the number on the building itself.

Every reply is one JSON object. To look, use action "view" with one of these aims:
- "pin": from panorama (its letter), face the red ring.
- "view_point": look at a point of a view you already have. Give view (its number) and
view_x, view_y: the point's position in that picture, each from 0 to 1000 measured from
its top left corner. The panorama and the direction are worked out for you. Use this to
zoom in on a door, a plaque or a gate post.
- "map_point": from panorama, face the point map_x, map_y on MAP 2 or MAP 3 (they show
the same area), each from 0 to 1000 measured from its top left corner.
- "heading": from panorama, face the compass heading you give.
Set fov (15 to 90; smaller is closer). For the aims other than "view_point", set pitch:
the camera is about 2.5 m above the road, so doors are at or just below the horizon. Use
pitch 0, or -5 to -10 for a door nearer than about 8 m. Look up only for a number high
on a wall.

To finish, use action "answer" with these fields:
- number: as written at the door, including a letter suffix. "none" only if you looked
closely (fov 25 or less) at the door nearest the ring and around it and there is no
number, or if the maps and Street View show no building or entrance at the ring. "?" if
you could not get a close, clear look, or cannot tell which door is the record's. Never
invent a number, and never work one out from the neighbours' sequence alone.
- read_in_view: the number of the view in which you read this number at the record's
door or its gate; 0 if you did not read it there.
- map_label: "yes" if Google's road map prints this number on the building or plot the
ring is on, otherwise "no".
- neighbours_read: "yes" if you read in Street View the numbers of the doors on both
sides of the record's door and this number fits between them, otherwise "no".
- sure: "sure" if you read it on the right door; "fairly" if you read it with some doubt
about the door or a digit; "guess" if you did not read it.
- decided_by: what settled which door it is.
- pin_misplaced: "yes" only if the ring is not on or beside the building or plot of the
door you chose.
Fill the fields you do not need with "none", "" or 0. In reasoning, say briefly what you
see and why you do the next thing.
```

Test to add: `test_the_instruction_names_every_field_of_a_step`: every key of
`agent.STEP_SCHEMA["properties"]` occurs in `agent.INSTRUCTION`. Run it after WP3.

## WP3: the code decides how sure an answer is

Files: `src/door_number_detector/core/street_agent.py`, `scripts/blind_test.py`.

The model reports what its answer rests on; the code turns that into the `SURE` column.
A number nobody read is confident only when two independent sources agree.

In `street_agent.py`:

1. `_PROPERTIES` gains `read_in_view` (integer), `map_label` and `neighbours_read`
   (each a string with `"enum": ["yes", "no", "none"]`). In `_valid_step`, add
   `read_in_view` to the numeric fields and the other two to the text fields.

2. Constants: `REGISTER_AGREE_M = 15.0` and
   `EVIDENCE = ("read", "label_confirmed", "label", "register", "neighbours", "nothing")`.

3. `_answer` takes two more arguments: the views taken and the register points near the
   pin (`Sequence[AddressPoint]`, already in `work_record` as `points`). For an answer
   that is a number it sets two more keys, `evidence` and `model_sure`, and decides
   `sure` by this rule, in this order:

   | Condition | `evidence` | `sure` written |
   |---|---|---|
   | `read_in_view` is a whole number from 1 to `len(views)` | `read` | what the model said if it is one of `sure`, `fairly`, `guess`; else `guess` |
   | not read; `map_label == "yes"`; and the register agrees or `neighbours_read == "yes"` | `label_confirmed` | `fairly` |
   | not read; `map_label == "yes"` | `label` | `guess` |
   | not read; the register agrees | `register` | `guess` |
   | not read; `neighbours_read == "yes"` | `neighbours` | `guess` |
   | otherwise | `nothing` | `guess` |

   - "The register agrees" means: `parse_ocr_text(number)` gives exactly one value, and
     that value is in the `numbers` of a point with `distance_m <= REGISTER_AGREE_M`.
   - `model_sure` is what the model said, unchanged, for the record.
   - For `none` and `?`, `evidence` and `model_sure` are `""`, as `sure` is now.
   - `_unanswered` returns the same two keys as `""`.

4. `SHEET_COLUMNS` gains an eighth column, `"EVIDENCE"`. `write_answers` writes
   `answer.get("evidence", "")` there.

In `scripts/blind_test.py`:

5. `score` adds `"by_evidence"` to its result, built like `by_how_sure` from each
   numbered row's `EVIDENCE` cell in lower case (`"not_stated"` when empty). Add it only
   when at least one row of the sheet has a non-empty `EVIDENCE`, so the score of a
   person's sheet is unchanged. `COLUMNS` and `read_sheet` do not change: `read_sheet`
   already passes extra columns through.

Tests to add or change in `tests/test_street_agent.py`:

- Change the `answer()` helper: it gains parameters `read_in_view=1`, `map_label="no"`,
  `neighbours_read="no"` and passes them on. Add the three fields to `step()`'s base
  with `0`, `"none"`, `"none"`.
- An answer scripted with no view before it is no longer `sure`. In
  `test_a_run_writes_a_sheet_the_blind_test_scorer_reads`, script a `step()` before
  each of the two answers so that both are read; keep its assertions.
- `test_a_number_nobody_read_is_a_guess`: views taken, `read_in_view=0`, model says
  `sure` → `sure == "guess"`, `evidence == "nothing"`, `model_sure == "sure"`.
- `test_a_read_number_keeps_the_models_certainty`: `read_in_view=1` with one view →
  `evidence == "read"` and `sure` as scripted, for `sure` and for `fairly`.
- `test_a_view_number_that_does_not_exist_is_not_a_read`: `read_in_view=5` with one
  view → `guess`.
- `test_a_map_label_counts_only_with_a_second_source`: use a stand-in for
  `address_points` whose `near()` returns synthetic `AddressPoint` values. Four cases
  with `read_in_view=0`: label and a register point with the same number at 10 m →
  `fairly`, `label_confirmed`; label and the same point at 20 m → `guess`, `label`;
  label and `neighbours_read="yes"` → `fairly`, `label_confirmed`; no label but the
  register point at 10 m → `guess`, `register`.
- `test_the_sheet_carries_the_evidence`: after a mocked run, column 8 of
  `answers.xlsx` holds `read`.

Test to add in `tests/test_blind_test.py`:

- `test_score_counts_by_evidence_when_the_sheet_has_it`: add an `EVIDENCE` header in
  column 8 of a filled synthetic sheet with two `read` rows (one agreeing, one not)
  and one `label` row → `result["by_evidence"]["read"]` is
  `{"numbers_given": 2, "agree": 1, "differ_in_suffix_only": 0, "differ": 1}`.
  The existing `test_scores_counts_by_confidence_reason_and_pin` must still pass and
  its result must have no `by_evidence` key; add that assertion to it.

## WP4: one push before giving up

File: `src/door_number_detector/core/street_agent.py`.

When the model answers without having read a number and has hardly looked closely, the
code asks it once to look again.

1. Constants: `CLOSE_FOV = 25`, `MIN_CLOSE_VIEWS = 3`, and `MAX_EXTRA_TURNS = 6`
   (one more than now, for the extra turn).

2. In `work_record`, when a valid step has `action == "answer"`, build the answer with
   `_answer` as now. Before returning it, push back when all of these hold:
   - the record has at least one panorama;
   - the answer's `evidence` is not `"read"` (this covers `none`, `?` and unread
     numbers);
   - fewer than `MIN_CLOSE_VIEWS` of the views taken have `fov <= CLOSE_FOV`;
   - fewer than `max_views` views have been taken;
   - no push has been made for this record yet.

   To push back: count it with `store.add(pushbacks=1)`, append this user message
   (N is the number of views left), and continue the loop. It is not an invalid step.

   ```text
   You have not read a number, and N views are left. Before you answer, look closely
   (aim view_point, fov 15 to 25) at the door nearest the red ring from the nearest
   panorama and from the next one along the street: above and beside the door, and the
   gate post or wall at the street. Then answer. If there is no building or entrance at
   the ring, answer again as before.
   ```

   The next answer is accepted whatever it is.

Tests to add:

- `test_an_early_none_is_pushed_back_once`: script `answer("none")` only (the mock
  gateway repeats its last step). The result is `none`, the gateway was called twice,
  `store.ledger["pushbacks"] == 1`, and the texts sent contain `Before you answer`.
- `test_a_read_number_is_not_pushed_back`: one view, then an answer with
  `read_in_view=1` → two gateway calls and no `pushbacks` in the ledger.
- `test_three_close_views_are_enough_to_give_up`: three views with `fov=20`, then
  `answer("none")` → no push.
- `test_without_panoramas_nothing_is_pushed_back`: use a Street View stand-in whose
  `resolve_camera` raises `NoImageryAvailable` → `answer("?")` is accepted on the first
  call.

Existing tests script `answer("none")` or an unread number straight away. With the
mock gateway repeating its last step they still end with the same answer; where a test
asserts an exact number of gateway calls or tokens, script a read answer after a view
so that no push happens, and keep the assertion.

## WP5: keep the whole record of each row

File: `src/door_number_detector/core/street_agent.py`.

1. `work_record` still returns `(answer, views)`. The answer dictionary gains two keys
   on every return path, including the declined and the out-of-turns paths:
   - `"panoramas"`: one entry per panorama offered, in letter order:
     `{"letter", "distance_m", "heading_to_pin", "date"}` (rounded to whole numbers;
     `date` may be `None`). No coordinates and no panorama ids.
   - `"steps"`: one entry per valid step the model gave, in order: the validated step
     (all its fields, including `reasoning`) plus `"outcome"`, one of `"view N"`,
     `"answer"`, `"pushback"`, or the text sent back for a step that could not be
     carried out.

   `_run` already writes the whole answer dictionary to `cases/ID.json`, so the file
   gains these keys with no further change. `write_answers` reads keys by name and is
   not affected.

2. `run_summary` gains three counts. Read every key with `.get`, because folders of
   earlier runs lack them:
   - `"numbers_by_evidence"`: answers that are numbers, counted by `evidence`;
   - `"views_by_aim"`: all views, counted by `aim`;
   - `"close_views"`: views with `fov <= CLOSE_FOV`.

Tests to add:

- `test_the_record_keeps_every_step_and_the_panoramas`: after a view and an answer,
  `result["steps"]` has two entries with outcomes `"view 1"` and `"answer"`, the first
  holding the scripted `reasoning`; `result["panoramas"]` has two entries with letters
  A and B and no key named `latitude`, `longitude` or `pano_id`.
- Extend `test_a_run_writes_a_sheet_the_blind_test_scorer_reads`: the printed summary
  has `numbers_by_evidence == {"read": 2}` and still contains none of the door numbers.

## WP6: fresh rows for the next blind run

File: `scripts/blind_test.py`.

The 50 rows of the first sheet are used up. The next scored run needs rows that were
in no earlier sheet.

1. `sheet` gains `--exclude SHEET`, repeatable (`action="append"`, default empty).
   Each is a sheet written by `sheet` earlier, filled or not. Read its ids with
   `read_sheet`.
2. `choose` gains `exclude: frozenset[str] = frozenset()`. Rows whose case id is in it
   are not eligible. The counts gain `"rows_excluded"`: how many otherwise eligible
   rows were left out.
3. Add the 402 command for fresh rows to the module docstring, after the existing
   `sheet` command:

   ```text
   %USERPROFILE%\py311\python.exe scripts\blind_test.py sheet C:\dnd\eval\n3\dev.xlsx
       --output C:\dnd\eval\blind-sheet-2.xlsx --exclude C:\dnd\eval\blind-sheet.xlsx
   ```

This script runs on a machine with embedded Python: keep the `sys.path` lines at its
top, add no import that is not already there, and check it with `python -I`:

```sh
uv run --locked --no-sync python -I scripts/blind_test.py --help
```

Test to add in `tests/test_blind_test.py`:

- `test_a_second_sheet_shares_no_row_with_the_first`: make a sheet with `--rows 6`,
  rename it, make a second with `--rows 6 --exclude FIRST` → 6 rows, no id in common
  with the first, `rows_excluded == 6`, `of_them_already_captured == 0`.

## WP7: docs

- `README.md`: in the line that describes `street_agent`, say that the model can zoom
  on a point of an earlier view, that the code sets how sure an answer is from the
  evidence the model reports, and that `answers.xlsx` has an `EVIDENCE` column. In the
  `blind_test.py` text, mention `sheet --exclude`. Point to this plan next to the
  pointer to `human-method-plan.md`.
- This file: add a section "Implementation notes" at the end with what you built, any
  place where you had to depart from the plan and why, and the test count. Counts
  only.
- Do not edit `docs/agents/human-method-plan.md`.

## Done when

All of these pass, with no test removed and no setting weakened:

```sh
export PYTHONPATH=src
uv lock --check
uv build
uv run --locked --no-sync python -m compileall -q src tests
uv run --locked --no-sync ruff check src tests setup.py
uv run --locked --no-sync ruff format --check src tests setup.py
uv run --locked --no-sync mypy
uv run --locked --no-sync python -m unittest discover -s tests -v
uv run --locked --no-sync python -I scripts/blind_test.py --help
```

Then report to the user, in a few lines: which work packages are done, the number of
tests and whether all pass, each departure from this plan, and anything you could not
do. Do not start the runs below.

## Not in this plan

Do not build these. They are listed so that nobody mistakes them for forgotten work.

- Stitching several Street View images into one larger view, or scanning a facade
  automatically. It is the next step only if run A below shows the model still cannot
  find the door to point at.
- A second model call that re-reads the cited view to verify the number.
- More than 12 panoramas or a radius over 45 m.
- Any change to the maps. The model said the pin was off the building on 16 of its 31
  answers, the person on none of theirs. The user explained on 2026-12-05 that this is
  wording, not a different picture: "on the building" in their answers mostly meant on
  the road right in front of the door. Step 1 of the instruction says so. Whether the
  aerial photograph and Google's satellite image differ by a few metres is still not
  measured; nothing in this plan depends on it.
- Building any of this into the web application.

## After the code (the user runs these; each needs the user's go)

Fixed now, before any run. The settings are those of Run 4: model `Lite: GPT 6 Luna`,
medium reasoning, `--address-db`, no `--geocode`, at most 25 views. Each run gets a new
output folder.

| Run | Rows | Purpose | Street View, at most |
|---|---|---|---|
| A | The 17 hand-checked rows | Does the new version work, and does it meet the bar here | EUR 2.72 |
| B (optional) | The 50 rows of the first sheet | A larger development set. They are used up, so this is never the result | EUR 8.00 |
| C | 50 fresh rows from `sheet --exclude` | The result. Run once | EUR 8.00 |

Rules:

- **After run A:** go on only if at least 9 of the 17 are answered and at most 25% of
  those answers are wrong, scored on the PC. Otherwise the instruction text and the
  constants `CLOSE_FOV`, `MIN_CLOSE_VIEWS` and `REGISTER_AGREE_M` may be revised and
  run A repeated in a new folder, at most twice. After that the user decides.
- **Run B** may also inform a revision, within the same limit of two.
- **Before run C** everything is frozen. If the fresh sheet has fewer than 40 rows,
  stop and tell the user.
- **Run C is scored once** on 402 with `blind_test.py score` against the same bar: at
  most 25% wrong with at least 50% answered. `by_evidence` in the score shows how each
  kind of evidence did; it informs later work and does not change the verdict.
- A pass or a fail goes to the user as step H3 of `human-method-plan.md`.

One limit to know before run C: the person read the number at the door on about 24 of
the first 50 rows. With unconfirmed map labels no longer counted, the 50% answered
share is reachable only if the model reads nearly every door a person can read, or if
confirmed labels add a few answers. A result just under 50% answered with a low error
is a possible outcome, and the bar as agreed calls it a fail.

```sh
export PYTHONPATH=src
H2=~/dnd-eval-envs/h2
DEV=data/compare/guided_eval_manual_confirmed_20261110.xlsx
DB=$HOME/dnd-eval-envs/address/ine-pt-2023.sqlite
agent() { uv run --locked --no-sync python -m door_number_detector.core.street_agent "$@"; }

# Run A
agent run $DEV --output $H2/v2-dev --address-db $DB --model "Lite: GPT 6 Luna" --confirm-spend
uv run --locked --no-sync python scripts/blind_test.py score $DEV $H2/v2-dev/answers.xlsx
# Run B (optional): the first sheet again, compared with the person on the PC
SHEET=/mnt/c/Users/NAME/Downloads/blind-sheet.xlsx
agent run "$SHEET" --output $H2/v2-spent --address-db $DB --model "Lite: GPT 6 Luna" --confirm-spend
agent compare "$SHEET" $H2/v2-spent/answers.xlsx
# Run C, with the fresh sheet copied from 402 to the Windows Downloads folder
agent run /mnt/c/Users/NAME/Downloads/blind-sheet-2.xlsx --output $H2/v2-full --address-db $DB --model "Lite: GPT 6 Luna" --confirm-spend
```

On 402, with the new `scripts/blind_test.py` copied there first. The fresh sheet is
written before run C; nobody fills it in. The score is taken once run C reports all
records done, from `$H2/v2-full/answers.xlsx` copied over as `h2-answers-2.xlsx`:

```bat
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe scripts\blind_test.py sheet C:\dnd\eval\n3\dev.xlsx --output C:\dnd\eval\blind-sheet-2.xlsx --exclude C:\dnd\eval\blind-sheet.xlsx
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe scripts\blind_test.py score C:\dnd\eval\n3\dev.xlsx C:\dnd\eval\h2-answers-2.xlsx > C:\dnd\eval\h2-score-2.json
```

The output folders hold coordinates, imagery and numbers read from the street. They
stay outside the repository and are deleted once H3 is decided.

## Implementation notes

2026-12-05. WP1 to WP7 are built. No paid or live call was made.

| Package | What was built |
|---|---|
| WP1 | `direction_of_point` and the aim `view_point` (`view`, `view_x`, `view_y`); pitch range -45 to 45; each view records `aim` and `from_view`; each view image's caption says how to point at it. |
| WP2 | `INSTRUCTION` replaced by the text above, compared with it word for word. |
| WP3 | `_weigh` sets `evidence` and `sure`; answers keep `model_sure`; `answers.xlsx` has `EVIDENCE` as column 8; `score` adds `by_evidence` when the sheet has it. |
| WP4 | One push per record (`PUSHBACK`, `CLOSE_FOV`, `MIN_CLOSE_VIEWS`), counted as `pushbacks` in the ledger; `MAX_EXTRA_TURNS` is 6. |
| WP5 | Case files keep `panoramas` and `steps`; the run summary adds `numbers_by_evidence`, `views_by_aim` and `close_views`, counting what an earlier run did not record as `not_recorded`. |
| WP6 | `sheet --exclude`, repeatable. |
| WP7 | README and this section. |

Tests: 574 in the whole suite, all passing (547 before; 2 came with revision 1). 16 are the ones listed above.
5 are extra: no push without views left; a failed step and a push are kept in `steps`;
declined and out-of-turns records keep their steps; the summary reads case files of an
earlier run; `--exclude` given twice. 4 belong to the changes after review. Every command
under "Done when" passes.

### Departures from the plan

- WP6: `rows_excluded` is printed only when `--exclude` is given. Printing it always
  would break `test_sheet_has_pins_and_no_numbers`, which compares the whole counts
  dictionary and is not listed as a test to change.
- WP3: in `by_evidence`, a cell that holds none of the six evidence values counts as
  `not_stated`, so `score` never prints what a cell holds.
- WP1: the new caption sentence goes only with a view image. The captions that say there
  is no image, or that it could not be shown, do not get it.

### Changes after review

Three gaps in this plan, fixed on the user's go before any run:

- Only a view whose picture reached the model counts. Each view records `shown`, false
  when there was no image or the gateway refused it. This adds a condition to the first
  row of the table in WP3 (`read_in_view` must name a shown view) and to the close views
  that stop a push in WP4. `views_by_aim` and `close_views` in the run summary still
  count every view taken.
- `settings.json` also holds the push text's hash, `CLOSE_FOV`, `MIN_CLOSE_VIEWS` and
  `REGISTER_AGREE_M`, so an output folder refuses a run with revised values.
- The reply to a view step with an unusable aim also names `view_point`.

## Run A (2026-12-05)

The 17 hand-checked rows, commit `5dccce9`, settings of Run 4, output folder `v2-dev`.

| Same 17 rows | Earlier version, no Google address | Run A |
|---|---|---|
| Confident number, right | 11 | 6 |
| Confident number, wrong (of which only the suffix) | 5 (1) | 7 (1) |
| `?` | 1 | 4 |

54% of answers wrong with 76% answered: **the gate is not met**, and the result is worse
than before. 121 of the 186 views were `view_point` zooms; no step was invalid and no
push was made. Spent: EUR 1.18 Street View (184 images), 17 road maps, 2.55 million
gateway input tokens.

The user allowed a row-by-row review of the 11 rows that were wrong or unanswered, with
the pictures (2026-12-05). What it found:

| Finding | Rows |
|---|---|
| The model found the right property but got no close view it could read, and answered `?` as the instruction told it to | 4 |
| Digits taken from an unclear or off-target view, partly guided by a map label | 3 |
| A clear read of a neighbouring door (in 1 of them the ring is at the right number on the road map, and the model's first step says so) | 2 |
| Suffix not read; the number came from a confirmed map label | 1 |
| Right in fact: plate and registry both carry a prefix letter, and the scorer drops it from the registry side only | 1 |

The main cause is in the harness. The model gave `view_x` and `view_y` as pixels of the
640 pixel picture, and the code read them on the 0 to 1000 scale of the instruction, so
most zooms landed up and to the left of what the model pointed at: on the sky and upper
walls. Seen on the pictures of 2 rows, where the pixel reading of each point sits on the
door or plaque the model names, and in the model's own notes ("aimed too high"). The one
point it gave "on the 0 to 1000 scale" hit the door. So run A did not test aiming.

A calibration on marked pictures (12 gateway calls, no new data) shows the model can
report a position within 0.2% of the frame in either scale when asked on its own, and
that on a 1000 pixel picture the two scales give the same numbers. The drift to pixels
happens inside the long conversation.

## Revision 1 (2026-12-05; of at most two)

- View pictures are shown at 1000 by 1000 (`VIEW_SIDE`), so a pixel is one unit of the
  scale, and every view's caption says so. Stored images stay as fetched. `VIEW_SIDE` is
  in `settings.json`.
- Four sentences of the instruction change; the block in WP2 above is the first version.
  1. `view_point`: says the pictures are 1000 by 1000 pixels and the point is a pixel
     position.
  2. Step 3: a number is read only when every digit and letter is clear; otherwise look
     from a nearer panorama.
  3. Step 4: do not answer with another door's number because it is easier to read.
  4. `number`: when the number could not be read but the road map or a register point
     gives one for the building at the ring, give it with `read_in_view` 0, so that the
     code can weigh it. `?` only when nothing gives a number or the door cannot be told.
- Not changed: the scorer, the bar, the constants of WP3 and WP4.
- Outside the files of this plan: `GatewayReader` retries HTTP 408 (see the result below).

Decided by the user on 2026-12-05: where the registry writes a letter in front of the
number with a space, an answer agrees in either spelling, with the letter as on the plate
or without it as before. `score` and `cross` do this from then on; no answer that agreed
before stops agreeing. The tables above and below show the counts as first scored.

### Rerun with revision 1 (2026-12-05)

The same 17 rows, output folder `v2-dev-r1` (it began with a copy of run A's images).
The run stopped once on a gateway timeout (HTTP 408) and was resumed; the gateway client
now retries that status.

| Same 17 rows | Run A | Rerun |
|---|---|---|
| Confident number, right | 6 | 8 |
| Confident number, wrong (of which only the suffix) | 7 (1) | 6 (1) |
| Number given as a guess, not counted (right) | 0 | 3 (2) |
| `?` | 4 | 0 |

43% of answers wrong with 82% answered: **the gate is still not met.** Views: 115 against
186; one push; one invalid step. Spent: EUR 0.63 Street View (99 images), 2.19 million
gateway input tokens.

By evidence: `read` 11 given, 6 agree; `label_confirmed` 3 given, 2 agree and 1 differs
in the suffix; `label` (a guess) 3 given, 2 agree.

The pictures of the wrong reads show that the zooms now land on the door. What is left:

| Finding in the 6 answers counted wrong | Rows |
|---|---|
| The right door, close and in frame; a digit misread | 2 |
| A number partly cut off by the frame or a sign, given as if whole | 1 |
| One doorway carrying two numbers; the model took the one on the road map, the register point had the other | 1 |
| Suffix not read; confirmed map label | 1 |
| Right in fact (the prefix-letter row) | 1 |

A second, blind reading of the picture each `read` answer cites, by the same model and
with nothing else shown (23 answers over run A and the rerun, one call each): it confirms
11 of the 14 right answers and 3 of the 9 wrong ones. The 3 confirmed wrong ones are
clear numbers of another door, or the cut-off number.

### The rerun under the changed scorer, and a re-read by stronger models (2026-12-05)

Rescored with the prefix-letter decision above:

| Same 17 rows | Right | Wrong | Share wrong | Answered |
|---|---|---|---|---|
| Earlier version, no Google address | 12 | 4 | 25% | 94% |
| Run A | 7 | 6 | 46% | 76% |
| Rerun with revision 1 | 9 | 5 | 36% | 82% |

The earlier version meets the gate on these 17 rows under the changed scorer, and it
scored 39% wrong on the 50 blind rows. These 17 rows are easier than blind rows: a pass
here does not predict a pass there, and differences of one or two rows between versions
are within chance.

A re-read by stronger models (44 gateway calls): each of the 11 pictures the rerun's
`read` answers cite, shown alone at high reasoning to four models the gateway key lists,
asked for every number and whether it is clear.

| Cited picture | Lite: GPT 6 Luna | Core: GPT 6.1 Sol | Core: Claude Sonnet 5.5 | Max: Claude Opus 5.5 |
|---|---|---|---|---|
| The 7 right answers: same number, marked clear | 5 | 6 | 6 | 6 |
| A legible plate with a misread digit: right number | no | no | yes, marked unclear | yes, marked clear |
| A plate too small to read: marked unclear | yes | yes | yes | yes |
| The doorway with two numbers: both listed | yes | yes | yes | yes |

One right answer is read differently by all four models when the picture is shown
alone. A re-read catches the plate that is too small with any model and the misread
digit only with the strongest one, and it would throw out one right answer.

One revision is left under this plan. Changing the model is not a revision of the
instruction or the constants: it is the user's decision.

Rescored with the prefix-letter decision: run A 7 right and 6 wrong of 13 (46%); the rerun
9 right and 5 wrong of 14 (36%); the earlier version without Google's address 12 right
and 4 wrong of 16 (25%). On these 17 rows the versions lie within two or three rows of
each other, which is about what repeating one version would give.

### Which model reads the pictures (2026-12-05)

The same blind reading of the 23 cited pictures, one call each, by three stronger models
of the gateway. Of the 23 answers, 14 are right and 9 wrong.

| Reader | Confirms a right answer | Confirms a wrong answer |
|---|---|---|
| `Lite: GPT 6 Luna` | 11 of 14 | 3 of 9 |
| `Core: GPT 6.1 Sol` | 12 of 14 | 3 of 9 |
| `Core: Claude Sonnet 5.5` | 12 of 14 | 2 of 9 |
| `Max: Claude Opus 5.5` | 12 of 14 | 3 of 9 |

The two wrong answers every reader confirms are clear numbers of another door. Of the
misread answers, one picture shows the registry's number to all four readers, and a
second shows it only to the two Claude models; the cut-off number is called unclear and
partly hidden by the two Claude models and clear by the two GPT models. Three right
answers' pictures are misread or doubted by at least one reader, one of them by all four,
and three pictures are too blurred for any reader.

Next, on the user's instruction to use every available resource: the 17 rows with
`Core: Claude Sonnet 5.5` as the model and revision 1 otherwise unchanged (folder
`v2-dev-sonnet`). The model was a fixed setting of this plan; this run departs from it.

### The 17 rows with `Core: Claude Sonnet 5.5` (2026-12-05)

Revision 1 unchanged, only the model differs; output folder `v2-dev-sonnet`. Scored with
the prefix-letter decision.

| Same 17 rows | Rerun, `Lite: GPT 6 Luna` | `Core: Claude Sonnet 5.5` |
|---|---|---|
| Confident number, right | 9 | 12 |
| Confident number, wrong (of which only the suffix) | 5 (1) | 3 (1) |
| Number given as a guess, not counted (right) | 3 (2) | 2 (2) |
| Views taken (median per record) | 115 (7) | 82 (3) |
| Gateway input tokens | 2.19 million | 1.48 million |

20% of answers wrong with 88% answered: **the gate of run A is met** (at least 9 answered,
at most 25% wrong), for the first time. By evidence: `read` 14 given, 11 agree, 1 differs
in the suffix, 2 differ. Spent: EUR 0.47 Street View (74 images), 17 road maps.

The 3 wrong answers are all numbers read at a door next to the record's: a doorway with
two numbers, a door whose neighbour has the registry's number while the nearest register
point has the one the model read, and a door without the suffix the registry carries. No
digit was misread.

17 rows cannot carry this result alone: one row is 6 to 7 points of the wrong share. The
model is also no longer the one this plan fixed. Both go to the user before run B or C.

## Run B (2026-12-05)

The 50 rows of the first blind sheet, commit `fc9539b`, `Core: Claude Sonnet 5.5`, output
folder `v2-spent-sonnet`. The user allowed the model and the run. These rows are used up:
this is a check before run C, not the result.

| Model's answer | Records |
|---|---|
| Confident number: `read` (10 `sure`, 7 `fairly`) | 17 |
| Confident number: `label_confirmed` (`fairly`) | 12 |
| Number given as a guess, not counted (9 `register`, 2 `label`) | 11 |
| `none` | 7 |
| `?` | 3 |

58% answered. Views per record: median 7, at most 15; 7 pushes. Spent: EUR 1.96 Street
View (306 images), 6.27 million gateway input tokens.

`compare` against the person's sheet, confident numbers only. This is agreement with the
person, not correctness.

| | Sonnet, run B | Luna, Run 4 |
|---|---|---|
| Both answered, same number | 21 | 21 |
| Both answered, differ only in the suffix | 0 | 1 |
| Both answered, differ | 2 | 1 |
| Only the person answered | 8 | 8 |
| Only the model answered | 6 | 8 |
| Neither answered | 13 | 11 |

Scored on 402 against the registry (2026-12-05), with the prefix-letter decision:

| | Given | Agree | Differ only in the suffix | Differ |
|---|---|---|---|---|
| All confident numbers | 29 | 22 | 1 | 6 |
| `sure` (all `read`) | 10 | 10 | 0 | 0 |
| `fairly`, `read` | 7 | 3 | 1 | 3 |
| `fairly`, `label_confirmed` | 12 | 9 | 0 | 3 |
| Guesses, not counted | 11 | 5 | 0 | 6 |
| Luna, Run 4, for comparison | 31 | 19 | 2 | 10 |
| Person, H1, for comparison | 31 | 25 | 2 | 4 |

**24% wrong with 58% answered: the bar is met on these rows, by one answer** (8 wrong of
29 would be 28%). `cross`: of the 21 numbers the model shares with the person 19 agree
with the registry; of the 6 only the model gave, 3 do; where the two differ, the person
is right or differs only in the suffix both times, the model neither time.

These rows are used up, so this is not the result. Nothing is revised after it: the two
revisions are spent (revision 1 and the model), and no rule that keeps 50% answered does
better here. Run C decides, with commit `fc9539b` and `Core: Claude Sonnet 5.5` frozen.

## Run C: settings fixed before it runs (2026-12-05)

- Rows: all 77 rows of the development workbook that are eligible and were in no earlier
  sheet (`sheet --exclude --rows 100` on 402: 77 eligible, 50 excluded). The plan said 50;
  the user took every fresh row, because at an error rate near the bar a run of 50 can
  fall on either side by chance. No fresh rows of this workbook are left afterwards.
- Code: commit `fc9539b`. Model: `Core: Claude Sonnet 5.5`, medium reasoning,
  `--address-db`, no `--geocode`, at most 25 views.
- Run once; scored once on 402 with `blind_test.py score`. The bar is unchanged: at most
  25% of confident answers wrong, with at least 50% of records answered (39 of 77).

## Run C (2026-12-05)

The 77 fresh rows, run once with the settings fixed above; output folder `v2-full`.

| Model's answer | Records |
|---|---|
| Confident number: `read` (12 `sure`, 11 `fairly`) | 23 |
| Confident number: `label_confirmed` (`fairly`) | 9 |
| Number given as a guess, not counted (7 `register`, 5 `label`, 3 `nothing`) | 15 |
| `none` | 8 |
| `?` | 22 |

32 of 77 answered, 42%: **the answered share of the bar (50%, 39 records) is not met**,
whatever the score on 402 says about the wrong share. Views per record: median 4, at
most 17; 26 pushes. Spent: EUR 2.66 Street View (416 images), 77 road maps, 8.75 million
gateway input tokens.

These rows have less Street View than the first sheet's:

| | Run C, 77 rows | Run B, 50 rows |
|---|---|---|
| No panorama within 45 m | 17 (22%) | 7 (14%) |
| Nearest panorama more than 20 m from the pin | 12 | 6 |
| Nearest panorama photographed before 2020 | 9 | 0 |
| Answered, of the rows with a panorama within 20 m | 27 of 48 (56%) | 26 of 37 (70%) |

Of the 17 rows without a panorama, 3 were answered (confirmed map labels), 6 were guesses
and 8 were `?`.

Scored once on 402 against the registry (2026-12-06):

| | Given | Agree | Differ only in the suffix | Differ |
|---|---|---|---|---|
| All confident numbers | 32 | 23 | 3 | 6 |
| `sure` (all `read`) | 12 | 10 | 0 | 2 |
| `fairly`, `read` | 11 | 5 | 3 | 3 |
| `fairly`, `label_confirmed` | 9 | 8 | 0 | 1 |
| Guesses, not counted (one more was not a single number) | 14 | 7 | 2 | 5 |

**28% wrong with 42% answered: H2 in its second version does not meet the bar** (at most
25% wrong, at least 50% answered). It misses the wrong share by one answer and the
answered share by 7 records.

Runs B and C together, 127 rows, by kind of answer. Run B's rows were used up, and this
split was looked at only after both runs, so it describes them and proves nothing yet.

| Kind of confident answer | Given | Agree | Wrong | Share wrong |
|---|---|---|---|---|
| `sure`, read at the door | 22 | 20 | 2 | 9% |
| `fairly`, confirmed map label | 21 | 17 | 4 | 19% |
| `fairly`, read at the door | 18 | 8 | 10 (4 only the suffix) | 56% |
| All | 61 | 45 | 16 | 26% |

Without the `fairly` reads, both runs have 14% wrong (3 of 22 and 3 of 21), with 44% and
27% of records answered.

Cost of run C per record: 114 thousand gateway input tokens, 5.4 Street View images
(EUR 0.035), one road map.

The result goes to the user as step H3 of `human-method-plan.md`.

## Step H3: the user's decision and what follows (2026-12-06)

The user chose to change what counts as an answer: a number only when the model read it
and is sure, or when a map label is confirmed by a second source; no number otherwise.

In `core.street_agent` this is `WEIGH_RULE = 2`, which changes `_weigh` and nothing the
model sees (the instruction is the one of run C):

| What the model reports | `evidence` | `sure` written |
|---|---|---|
| Read in a shown view, and it says `sure` | `read` | `sure` |
| Read with doubt; the road map prints the number and the register or the neighbours agree | `read_confirmed` | `guess` (first written as `fairly`; see below) |
| Read with doubt, nothing more | `read_doubtful` | `guess` |
| Not read | as in WP3 | as in WP3 |

The stored answers of runs B and C, weighed again with this rule (no request made):

| | Run B, 50 rows | Run C, 77 rows |
|---|---|---|
| `read`, sure | 10 | 12 |
| `label_confirmed` | 12 | 9 |
| `read_confirmed` | 3 | 4 |
| Counted | 25 (50%) | 25 (32%) |
| `read_doubtful`, no longer counted | 4 | 7 |

Scored again on 402 (2026-12-06): of the 7 `read_confirmed` answers 2 agree with the
registry, against 6 of the 11 `read_doubtful` ones. As set down before the score, they
are taken out of the counted answers: a number read with doubt never counts. With that:

| Counted answers | Run B, 50 rows | Run C, 77 rows |
|---|---|---|
| `read`, sure | 10, all agree | 12, 10 agree |
| `label_confirmed` | 12, 9 agree | 9, 8 agree |
| All | 22, 3 wrong (14%), 44% answered | 21, 3 wrong (14%), 27% answered |

None of the 6 wrong answers differs only in the suffix.

Still to do, in this order:

1. Done: `read_confirmed` does not count.
2. Agree the bar of the confirmation with the user, before any holdout row is touched.
3. Freeze code and settings in a commit; write a blind sheet from `holdout.xlsx` on 402
   (`sheet`, which gives ids and map links only); run it once; score it once.
4. Only then plan the work on the application.

### The confirmation on the holdout: fixed before it runs (2026-12-06)

- Bar, agreed with the user before any holdout row was touched: **at most 20% of counted
  answers wrong, with at least 25% of records answered.** Wrong is any difference from
  the registry number, the suffix included, as before.
- Rows: `holdout.xlsx` has only 29 rows, about 10 counted answers, which cannot confirm
  an error rate. Before any of them was run, the user chose (2026-12-06) to enlarge the
  set with one more bounded extract on 402: `eval_extract --base-dev holdout.xlsx
  --auto-streets --seed 4`, which puts the 29 rows and rows of 50 further streets in one
  workbook of at most 200 rows (`n4\dev.xlsx`). The confirmation is every eligible row of
  that workbook, from a blind sheet written with `sheet --rows 200 --captured-rows 0`.
  Rows on a street of the 144-row workbook are left out.
  Done on 402 (2026-12-06): 169 rows, all eligible (the 29 and 140 new ones), on 49
  streets, none of them a street of the 144-row workbook. The bar's answered share is
  43 of 169.
- Code: the commit that adds `WEIGH_RULE = 2`. Model and settings as in run C.
- Run once; scored once on 402 with `blind_test.py score` against `n4\dev.xlsx`. The
  score's `h2_bar` shows the two shares; its `passes` field still applies the old bar and
  is not the verdict here.

### The confirmation: the run (2026-12-06)

Run once on the 169 rows, at commit `a3e6cbc`, model `Core: Claude Sonnet 5.5`. It
stopped twice and was resumed with the same command, which skips finished records: at
98 records on a connection error of the aerial map service, and at 162 records on the
cap of 25 million input tokens per output folder. For the last 7 records the cap was
raised with `--max-input-tokens 26500000`; code and settings did not change.

| | Records |
|---|---|
| Counted: `read`, sure | 34 |
| Counted: `label_confirmed` | 26 |
| **Counted** | **60 of 169 (36%)** |
| Number as a guess (`label` 27, `register` 19, `read_doubtful` 18, `nothing` 9, `read_confirmed` 5) | 78 |
| Cannot tell | 21 |
| No number | 10 |

The answered share of the bar (43 of 169) is met. The wrong share is known only after
the score on 402.

Views: 1,280 (585 `pin`, 393 `view_point`, 259 `heading`, 39 `map_point`), 583 of them
close; 23 push-backs; 2 invalid steps. Paid: 1,240 Street View images (EUR 7.94), 339
aerial maps, 169 road maps, 1,474 gateway calls, 25.94 million gateway input tokens and
0.35 million output tokens. Per record: 153 thousand input tokens and 7.3 Street View
images, against 114 thousand and 5.4 in run C.

### The confirmation: the score (2026-12-09)

Scored once on 402 against `n4\dev.xlsx`.

| Counted answers | Given | Agree | Suffix only | Differ | Wrong |
|---|---|---|---|---|---|
| `read`, sure | 34 | 26 | 2 | 6 | 8 (24%) |
| `label_confirmed` | 26 | 23 | 0 | 3 | 3 (12%) |
| **All** | **60** | **49** | **2** | **9** | **11 (18.3%)** |

**The bar is met: 18.3% of counted answers wrong (at most 20%), 35.5% of records
answered (at least 25%).** The margin is one answer: 12 wrong of 60 would still pass,
13 would not. The score's `passes` field is false because it applies the old bar.

What the result does and does not say:

- On rows of streets never used before, about 1 counted answer in 5 or 6 differs from
  the registry, and about 1 record in 3 gets a counted answer. With 60 answers the true
  wrong share is not known closely: it could be near 10% or near 30%.
- Sure reads were wrong more often here (8 of 34) than in runs B and C (2 of 22).
  Confirmed labels were about as before (3 of 26 here, 4 of 21 there). Over the three
  runs: sure reads 46 right of 56, confirmed labels 40 right of 47.
- The answers that do not count are right about half the time (39 right of 78), so
  leaving them out is what the rule is for. `read_confirmed` was 4 right of 5 here,
  after 2 of 7 before; it stays out, as fixed.
- Of the 109 records without a counted answer, 78 have a number given as a guess, 21
  could not be told and 10 show an entrance without a number.

The rule is not changed after this run. `n4\holdout.xlsx` (35 rows) is untouched.
