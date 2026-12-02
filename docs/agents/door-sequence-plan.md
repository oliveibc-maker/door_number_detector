# Plan: doors, sequence and the street model

Created: 2026-12-02. Audience: the implementing agent (Sonnet 5.5 at extra high effort)
and the user, who runs every paid step and every step on 402.
Supersedes `docs/agents/street-reading-plan.md` as the plan. That file stays as the
record of Stages 1 and 2 and of the transfer procedure between 402 and the PC.
Research behind this plan: `docs/research/house-number-localisation-prior-work-2026-12-02.md`.

**Status (2026-12-02): stopped before step 3.** Work packages 1 to 5 are built, step 1
did not carry, and the record offset check says the records are too far from their doors
("Record offset check"). The proposed next steps are in
`docs/agents/human-method-plan.md`; they are the user's decision.

## Brief

The business question is fixed: records in the company database that have only a
coordinate and no door number. For each, say the door number if one exists and can be
seen, say that the door carries no visible number when that is what the imagery shows,
and abstain when uncertain. Everything else may change: the pipeline, the decision, the
data sources used as priors, the gates and the evaluation. The output stays autonomous:
coordinates in, answer or abstention out, no human review in the product, and the
target's own registry number is never an input (for the records in question it does not
exist).

The user runs all paid steps (Street View captures with `--confirm-spend`, gateway
reading) and all steps on 402. The agent writes code, tests, scripts and docs, rehearses
402 scripts locally with `python -I`, and never prints or asks for coordinates, labels,
keys, raw readings or image contents. Every diagnostic prints counts only.

## What the evidence says

Measured on the same 17 manually confirmed addresses unless stated (details in the
superseded plan and the research note).

| Fact | Evidence | Consequence for the design |
|---|---|---|
| The number is in the pixels for about 60% of addresses | `label_read` 11/17 and 26/44 with five panoramas and GPT-6 Luna; 8/17 with PaddleOCR on one camera | Coverage is capped near 60% from Street View Static imagery. Coverage is an outcome to report, not a gate to chase |
| The reader is no longer the bottleneck | Luna found the label wherever Florence-2 or PaddleOCR did and more; no reader setting changed `label_read` by more than one case | No more reader tuning |
| The failure is assignment | Default rule 2 correct / 4 wrong on the 17; 7 / 9 on all 44; every one-camera rule wrong at least as often as right; the wrong answers are neighbours' numbers | The decision must change, not the capture or the reader |
| One-camera placement on a line through the target is the main geometric error | No prior work does this; the along-street shift is offset / tan(ray angle), 5 to 14 m for a road-snapped target, against door spacing of 3 to 8 m | Never place anything using the target coordinate |
| Two-camera agreement is right when it fires and rarely fires | 2 of 2 correct on 44 rows; one row in 17 with a margin; plates are 10 cm objects seen from one camera | Triangulate doors, which are 2 m objects seen from several panoramas, and attach plates to doors |
| Order is exact, position is not | Street View camera positions are off by 0.1 to 6 m in independent measurements; left-to-right order within a panorama does not depend on camera position | Decide by position in the ordered door sequence, with a margin |
| The target coordinate is noisy at door scale | Registry and INE disagree for about half the rows; nearest INE point within 10 m right 7 times, wrong 3 | Estimate and remove the database's coordinate bias per street from its numbered records; abstain when the corrected coordinate falls between two doors |
| Inference never fired | `decide` only tries it when no plate is within the distance limit; parity and side are not used | Inference and parity become part of the sequence model |

## Design principles

1. **The street segment is the unit of work.** All coordinate-only records on a segment
   are answered from one street model built once. Panoramas and tiles are shared.
2. **The door is the geometric unit, not the plate.** Doors, gates and garage doors are
   triangulated across panoramas; number readings attach to the door they sit on.
3. **Order beats position.** Door sequences from adjacent panoramas are aligned in
   order; the street model is an ordered list of door slots per side.
4. **The facade comes from data, never from the target.** The facade line per side is
   the median across-axis position of triangulated doors, with INE points and the
   street's numbered records as fallbacks.
5. **Three sources are fused per street with a robust fit.** Read doors and numbers are
   the evidence, INE points are the prior, the street's numbered database records
   calibrate the database's coordinate bias. A monotone fit of number against
   along-street position per side and parity flags whatever breaks the sequence.
6. **Abstention is calibrated.** Every answer carries a margin in metres against the
   fitted residual. Precision is the gate; coverage is reported.

## Pipeline

```
coordinate-only records of one street
  -> S0 assemble the segment: all records of the street, all panoramas along it
  -> S1 capture two tile sets per panorama: wide door tiles, narrow number tiles (paid)
  -> S2 read: door inventory on wide tiles, numbers on narrow tiles (gateway)
  -> S3 localise: align door sequences between panoramas, triangulate, estimate the facade
  -> S4 street model: ordered door slots per side, numbers attached, INE and registry fitted
  -> S5 assign: corrected target -> side -> slot -> number, inferred number, no number, or abstain
```

### S0: street assembly

Input rows come from the existing sources. `core.sources.sqlserver.query_sqlserver`
filters `SGM_PORTA` by `ID_RUA` (the `rua` filter), so a street query returns every
record of the street: the numbered ones (non-empty `NOME_COMPLETO_PORTA`) and the
coordinate-only ones. Add `ID_RUA` to the selected columns so the batch can group by
street; the Excel source may carry an `ID_RUA` column, and when it does not, group rows
whose coordinates are within 60 m of one another along a common road axis. The CSV
output columns do not change.

Panorama discovery stays `core.panoramas.discover_panoramas` (free metadata calls), run
from every target of the segment and merged by `pano_id`. Keep panoramas at most 45 m
from at least one target, nearest first, and at most one per 8 m of road to avoid
duplicates from re-captures. Record `pano_id`, position, `road_heading` and date as the
version-1 manifest already does.

### S1: capture, two tile sets

Narrow number tiles stay as `core.street_capture.tile_views` builds them: FOV 20,
headings at the bearing to the target from −45° to +45° in 15° steps, pitches 0 and 12.

Wide door tiles are new, built by a `door_views` function next to `tile_views`: FOV 40,
pitch −5, three headings per side at −40°, 0° and +40° around the road-perpendicular
bearing, both sides, six tiles per panorama. The vertical field then runs from −25° to
+15°. With the camera about 2.4 m above the ground, a door bottom 10 m away sits 13.5°
below the horizon and a door bottom 6 m away 22° below; the current pitch 0 FOV 20 tiles
cut both off, which is why nothing on the ground is available to the geometry today.
Doors nearer than 5 m lose their bottom in the wide tiles too; they are seen from the
other panoramas.

Each frame in the manifest gets a `task` field: `"number"` for narrow tiles (the default
when the field is absent, so existing manifests keep working) and `"doors"` for wide
tiles. `street_capture` gains `--doors` (capture both sets) and `--doors-only --manifest
PATH` (append wide tiles to the cases of an existing manifest without recapturing the
narrow ones). The spend preview prints the number of tiles and the cost before
`--confirm-spend`, as now. Cost per panorama: six wide tiles at EUR 0.0064, about EUR 0.04.

### S2: reading, two tasks

Number reading stays `core.vlm_reader.GatewayReader.ocr` with `INSTRUCTION` and
`PLATE_SCHEMA` unchanged.

Door inventory is a second method `GatewayReader.doors(image)` sharing the transport,
retries, usage counters and refusal handling, with its own instruction and schema:

```
doors: list of {box_2d: [ymin, xmin, ymax, xmax] on 0-1000,
                kind: door | gate | garage | shop | other,
                number_visible: yes | no | unsure,
                number_text: string, empty when not readable}
```

Instruction: "This is a street-level photo of building fronts. List every entrance you
can see, from left to right: house doors, gates, garage doors and shop entrances. For
each one give its box_2d as [ymin, xmin, ymax, xmax] normalized to 0-1000 covering the
whole door or gate including its frame, its kind, whether a house number is visible on or
beside it, and that number's text if you can read it, otherwise an empty string. Do not
list windows, balconies, vehicles or openings in fences without a gate. Return an empty
list when there is none." Parse like `plate_lines`: drop entries with a malformed box
or no area, clip to the scale, sort by `xmin`. `number_text` is a cross-check only; the
number of a door comes from the narrow tiles.

`core.street_transfer` carries the task: `pack` keeps the SHA-256 naming, `read` runs
`ocr` or `doors` according to the frame's task and stores the result under `ocr` or
`doors` in the readings file, `merge` writes both back. The readings file still holds
numbers read from the street: never paste it, delete it after the merge.

### S3: localisation

Geometry helpers stay in `core.geometry`. A door observation from one frame is the
camera, the bearing interval `[bearing_from_pixel(h, fov, xmin), bearing_from_pixel(h,
fov, xmax)]`, the bottom elevation `elevation_from_pixel(pitch, fov, ymax)` and the kind.
Observations of the same door in overlapping wide tiles of one panorama are merged when
their bearing intervals overlap by more than half of the narrower one.

**Ordered alignment between panoramas.** For each pair of panoramas within 30 m of each
other, sort each panorama's doors on one side by bearing in the along-street direction,
then align the two sequences with a dynamic-programming alignment that preserves order
(the Needleman-Wunsch form: match, skip left, skip right). The match cost is the
geometric residual of the pair: the two centre rays must intersect (`intersect_rays`, at
least 10° apart) in front of both cameras within 25 m of each, with compatible kinds; the
cost is the implied physical door width (apparent angular width times distance) outside
0.7 to 4 m plus, once a facade estimate exists, the distance of the intersection from
the facade line. The skip cost is fixed (start at the cost of a 2 m residual). Matched
pairs chain across panoramas into door tracks. Tracks with two or more cameras are
triangulated with `intersect_rays`; the ray consistency tolerance starts at 3 m and the
eval reports the track counts at 2, 3 and 5 m.

**Facade line per side.** The median across-axis position of triangulated doors on that
side when there are at least two tracks; otherwise the median across-axis position of
INE points on that side within 60 m; otherwise that of the street's numbered database
records; otherwise no facade, and every target on that side abstains with `no_facade`.
The eval counts which source was used.

**Single-camera doors** are placed where their centre ray meets the facade line
(`ray_line_intersection`, 15° minimum angle as now). Ground-contact distance from the
bottom elevation is a diagnostic only in this plan: Google does not document the camera
height, and the Static API's pitch is relative to the vehicle, so slope enters the
estimate. Report its disagreement with the facade placement as counts; do not use it in
the decision until that count says it is reliable.

**Number attachment.** A number reading from a narrow tile attaches to the door of the
same panorama whose bearing interval, widened by 1°, contains the reading's bearing and
whose elevation span, from the bottom to 1.2 times the top, contains the reading's
elevation. A reading that falls on no door becomes a wall plate: its own slot in the
sequence, placed on the facade line, marked `on_door=False`. Readings are never merged by
text alone: two readings merge only when they attach to the same door track, or, for
wall plates, when their placements are within 2 m and their normalised numbers agree.

### S4: street model

Each side of the street is an ordered list of slots: door tracks and wall plates with
along-axis positions, each with the cameras and tiles that saw it. The number of a slot
is the majority of its attached readings after normalisation: uppercase, spaces removed,
digits plus an optional letter suffix; `12` and `12A` on one door give `12A` with a flag;
the digits form the key used by the sequence fit, the full text is the answer.

Three sources enter the fit per side:

- Read slots with numbers (weight 1).
- INE points within 60 m of the segment on that side (`AddressPoints.near`, weight 0.3),
  the same prior as before.
- The street's numbered database records (weight 0.3), matched to read slots by number
  key where possible.

The fit is a robust monotone model of number key against along-axis position per side
and parity: Theil-Sen slope and median offset, then residuals; a source point whose
residual exceeds one door step is flagged `out_of_sequence` and dropped from the fit.
A read slot that is flagged stays in the model but is marked, and the eval counts it.

**Database coordinate bias.** When at least three numbered database records of the
street match read slots by key, the bias is the median of their (along, across) offsets
from the matched slot. It is applied to every target on the street before assignment and
its magnitude is reported as counts (p50 along, p50 across). On the 44-row evaluation
set the rows are scattered across streets, so the bias will mostly be inactive there;
it is exercised properly by a full street query in Stage 3.

### S5: assignment

For each coordinate-only record:

1. Correct the coordinate by the street bias when one exists.
2. **Side.** The sign of the across-axis position chooses the side when its magnitude is
   at least 2 m. Below that the record is road-snapped and the side is unknown; if only
   one side has slots within 15 m along the axis, take it, otherwise abstain
   `side_ambiguous`.
3. **Slot.** Each slot owns the along-axis interval from the midpoint to its previous
   neighbour to the midpoint to its next one, capped at 6 m on each side. The target's
   slot is the one whose interval contains its along-axis position. The margin is the
   distance to the nearest interval boundary.
4. **Answer** when the margin is at least `k` times the residual scale of that side's
   fit, with `k = 1.0` and a floor of 1.5 m on the scale:
   - `direct`: the slot has a read number.
   - `inferred`: the slot is a door with no read number, both neighbouring slots have
     read numbers, the step between them is exactly two in the side's parity scheme (or
     one when the side mixes parities), and INE has no different number within 5 m of
     the slot.
   - `no_number_seen`: the slot is a door track seen from at least two cameras whose
     narrow tiles cover it, no reading attached to it in any tile, and at least one
     neighbouring slot has a read number. Reported as its own kind and scored only on
     rows whose label says there is no number; otherwise it counts as an abstention.
5. Otherwise **abstain** with a reason: `ambiguous_slot`, `side_ambiguous`, `no_doors`,
   `no_facade`, `target_outside_span`, `no_imagery`.

Every answer carries evidence as counts: cameras and tiles on the slot, margin in metres,
residual scale, whether INE agrees, whether a numbered database record agrees. The CSV
columns stay as they are; evidence goes to the metrics file and the log.

## Evaluation and gates, fixed before the runs

Scoring stays in `core.street_eval` on the version-1 manifest, count-only, no network.
Categories as before: `visible` (the 17 confirmed rows), `registry` (label from the
registry only), the 29-row holdout scored separately and never used for tuning.

**Primary gate, unchanged in spirit from Stage 3:** wrong answers at most 5% of
answered rows, counting `direct` and `inferred` together, on the 17 confirmed rows plus
the holdout, with `direct` and `inferred` also reported apart. Coverage (answered rows
over scored rows) is reported, not gated. A `wrong` on a registry-only row where the
reading and INE agree against the registry is counted separately as `registry_disputed`
and the gate is computed both with and without those rows, as before.

**Precision-coverage curve.** The eval reports answered, correct and wrong at `k` in
0.5, 1.0, 1.5 and 2.0, so the margin that meets the gate is read off the table rather
than tuned by hand. The default `k` stays 1.0 unless the holdout says otherwise.

**Diagnostics the eval prints, all counts:** doors per case (p50, p90), door tracks and
tracks with two or more cameras, tracks at ray tolerance 2, 3 and 5 m, facade source
(doors, INE, registry, none), facade across-axis offset from the target (p50, p90, and the
count above 3 m), ground-contact disagreement with the facade placement (p50), slots per
side, readings attached to doors against wall plates, out-of-sequence flags, bias
applied (count, p50 along and across), assignment kinds and abstain reasons, and the
agreement table (reading, INE, registry) from the superseded plan.

### Step 1: rescore Stage 2 with plates as doors (free)

Before any new imagery, run the new S3 to S5 on `manifest-luna.json`, which has number
readings with boxes but no door inventory. `street_eval --model sequence` treats every
reading as a wall plate, aligns and triangulates them as it would doors, estimates the
facade from the triangulated ones (falling back to INE), fits the sequence and assigns.
Expectation written down now: on the 17 confirmed rows the wrong count falls below the
current 4 of 6 answered. If wrong is still at least equal to correct, the facade and
sequence changes do not carry the result on their own and step 2 says why before any
spend.

### Step 2: synthetic street simulator (free)

A generator under `tests/support/` builds streets with doors every 3 to 8 m on both
sides, numbered with a parity scheme and occasional gaps and suffixes, panoramas every
8 to 12 m with camera-position noise of 0 to 6 m, a readability of 60% per plate, box
noise of half a degree, and target coordinates offset by 0 to 8 m along and 0 to 6 m
across. It feeds unit tests of every S3 to S5 function and a count-only script that
prints the precision-coverage curve for each noise setting. The curve tells which
coverage the 5% gate can buy at each camera error before any Street View spend.

### Step 3: one paid round, then the gate (user)

Wide door tiles for the 44 captured rows, appended to the existing manifest, and the full
two-set capture for the 29-row holdout, which has never been captured. About 1,500 wide
tiles and 2,000 narrow tiles, roughly EUR 23 of Street View and under USD 1 of reading.
Reading goes through the transfer procedure while 402 cannot reach the gateway. Then
`street_eval` on both manifests. Gate: wrong at most 5% of answered on the 17 confirmed
plus the holdout. Report coverage.

### Step 4: Stage 3 on the N3 dev set (user)

The 144 N3 rows by street where possible, so the bias correction is exercised. Same gate.

### Step 5: integration (agent, after the gate)

`DETECTION_STRATEGY=street` in the application: street grouping in `core.batch`, the
same discovery, capture, reading, localisation and assignment code, a per-run tile cache
so a street's panoramas are fetched once, and `OBSERVATION` reasons for the new abstain
kinds. CSV columns, the database schema, the web API and the sweep default stay as they
are until the gate passes. README and the flowcharts are updated at this step.

## Implementation notes (WP2)

Written while implementing, before any run on real data. Each item departs from the text
above or fills a gap in it. Values chosen here were tried on synthetic streets only.

| Finding | What the code does |
|---|---|
| Street View metadata documents no road heading, and the 14 live lookups in the local logs reported none. The axis of the superseded model therefore came from the camera-to-target line | The axis is the line through the panorama positions (`panoramas.road_axis`); a reported heading still wins. Panoramas more than 10 m off the axis, or heading more than 30° from it, are left out. One panorama without a heading gives no axis, so `no_facade` |
| A first alignment without a facade cannot tell a door from its neighbour, since two rays nearly always cross. On synthetic streets fewer than half the tracks were one door and the facade was 2 to 3 m off | The first alignment tries every facade distance from 2 to 25 m in 0.5 m steps, with a skip cost of 1 m, and keeps the one with the most matched support. The facade is still the median of the triangulated doors |
| The wide tiles abut without overlapping, so the halves of a door cut by a tile edge never overlap | Halves that touch a shared edge within 1.5° and agree in height are also merged. Overlapping them instead (headings −35, 0, +35) was tried on synthetic streets and rejected: seeing ±55° instead of ±60° found the facade within 1 m on 70 of 80 sides instead of 80 at 1 m camera error, and with exact cameras the door model went from 61 correct / 0 wrong to 52 / 5. The headings stay as pre-registered |
| A camera about 2.4 m up sees door tops below the horizon, so "1.2 times the top" as an angle would shrink the door | A number attaches up to 1.2 times the door's angular height above its bottom |
| Number tiles reach along the road past the wide tiles, so one plate became a second slot on top of its own door | A wall plate within 2 m of a door joins it when their numbers agree, or when the door is unread and the plate was read only from panoramas that did not see it |
| A slot can be found and still support no answer | Extra abstain reason `unread_slot` |
| The inventory can say a number is there although no number tile read it | Such a door is never `no_number_seen` |
| Open values | One door step in the sequence fit is twice the slope, at least 3 m; the residual scale is 1.4826 times the weighted median absolute residual of fits with three or more sources; INE points and records farther than 25 m across the axis are ignored |

Synthetic streets also showed two things that need no change but bear on reading results.
Without a door inventory (step 1) answers are more frequent and more often wrong, because
an unread door falls inside a neighbouring plate's 6 m stretch. And the residual scale is
mostly uneven door spacing, not placement error, so `k = 1.0` is conservative; the curve
at 0.5 matters.

## Step 2 result: synthetic streets (2026-12-02)

`python scripts/street_simulate.py` (20 streets, 143 scored targets per setting, 60%
plate readability, 0.5° box noise, INE and numbered records present). Correct / wrong
answers at `k = 1.0`. "Camera" is each panorama's own position error; "target" is the
record's error along / across.

| Camera | Doors: 0/0 | 2/2 | 4/3 | 8/6 | Plates only: 0/0 | 2/2 | 4/3 | 8/6 |
|---|---|---|---|---|---|---|---|---|
| 0 m | 61/0 | 37/0 | 20/0 | 8/16 | 65/7 | 59/8 | 43/15 | 18/29 |
| 1 m | 39/3 | 28/2 | 11/5 | 8/10 | 66/9 | 55/9 | 37/14 | 20/30 |
| 2 m | 18/6 | 11/7 | 6/3 | 3/10 | 57/7 | 52/11 | 34/13 | 13/33 |
| 3 m | 9/6 | 8/4 | 4/6 | 4/6 | 48/12 | 44/11 | 30/21 | 13/21 |
| 6 m | 7/2 | 9/9 | 7/10 | 6/9 | 27/17 | 22/20 | 16/25 | 8/27 |

What it says about the 5% gate:

- With exact panorama positions the door model meets it comfortably while the record is
  within 4 m along and 3 m across: 26% coverage at 2/2 and 43% at 0/0 (`k = 1.0`).
- At 1 m of independent camera error the door model is at the edge for records within
  2 m (about 7% wrong) and fails beyond; at 2 m and more it fails at every `k` with
  useful coverage.
- Plates alone meet it only at `k = 2`, and only for near-exact records (up to 2 m of
  camera error at 0/0, or exact cameras at 2/2), at 15 to 20% coverage.
- A record 8 m off along the road is answered mostly wrong at every setting: it lands
  firmly inside another door's stretch, and the margin cannot see that.
- Reading the numbers into the match cost (never matching two doors that read
  differently) was tried outside the code and helps too little to change the picture.

The camera column is the pessimistic case, errors independent between panoramas. An
error shared by all panoramas of a drive acts like a record offset instead, which the
street bias removes when three records match. The research note found Google reporting
good relative accuracy along a drive, but no measurement for Portugal. The simulator
is optimistic elsewhere: every door in range is detected and every readable plate is
read within 20 m.

## Step 1 result (2026-12-02): not carried by the new model

Bundle v25 on 402, `manifest-luna.json` (plates only, no door tiles), INE and the N3 dev
workbook. At `k = 1.0`:

| | Answered | Correct | Wrong |
|---|---:|---:|---:|
| 17 confirmed rows, sequence model | 3 | 1 | 2 |
| 17 confirmed rows, Stage 2 default rule | 6 | 2 | 4 |
| All 44 rows, sequence model | 8 | 3 | 5 |
| All 44 rows, Stage 2 default rule | 16 | 7 | 9 |

At `k = 0.5` the 44 rows give 3 correct and 12 wrong. The expectation written above
holds in its first half (fewer than 4 wrong) and fails in its second: wrong is at least
equal to correct, so the facade and sequence changes do not carry the result.

- The capture is not the limit: 5 panoramas per case, road axis from their positions in
  41 of 44.
- Plates hardly triangulate: 10 of 206 tracks were seen by two panoramas, so the facade
  came from INE on 73 of 88 road sides and from the imagery on 2.
- Where the record's number was read (24 rows with it on a slot), that slot was within
  4 m of the record in 9 and within 10 m in 18. Step 2 shows records that far off are
  answered mostly wrong at every `k`, and the lookup measurement of 2026-11-24 put the
  INE point carrying the record's number a median 6.1 m (p90 10.6 m) from the record.
- The bias correction never ran: the cases had a median of one numbered record.
- For comparison, the nearest INE number within 10 m is the label on 27 of 32 rows (8 of
  11 confirmed).

**Before any spend: are the records off by a shift per street?**
`scripts/record_offsets.py` measures, on the dev workbook, how far each record sits from
the INE point with its number, and what is left after removing the shift the other
records of its street agree on. Rule fixed before the run, on the p50 of what is left:

- 2 m or less: the error is mostly a street shift, which the bias correction removes
  given three records. Go on to step 3, after making sure it gets them.
- 4 m or more: the records are scattered at more than door spacing. Stop; step 3 would
  very likely fail whatever the imagery shows.
- In between, or fewer than 20 rows on streets with three matches: buy only the dev
  door tiles (at most EUR 8.45) and look before the holdout.

What is left includes INE's own placement error, so a low value is conclusive and a high
one overstates the scatter of the records.

## Record offset check (2026-12-02): stop

Run on 402 on the 144 dev rows; 69 have an INE point with their number within 50 m.

| Record to INE point | p50 | p90 |
|---|---:|---:|
| Distance | 6.1 m | 10.7 m |
| Along the road (55 rows with a road direction) | 2.6 m | 7.6 m |
| Across the road | 4.6 m | 9.9 m |
| On the 12 streets with three or more such rows (48 rows) | 5.9 m | 10.5 m |
| The same after removing each street's shift | 4.7 m | 13.8 m |

4.7 m is over the 4 m of the rule above: **step 3 was not run.** The rule was written on
the whole distance although the error along the road is what picks a door, so it was
checked in the simulator, which now takes measured record errors
(`scripts/street_simulate.py --streets 40 --camera-noise 0 1 --record-error ALONG_P50
ALONG_P90 ACROSS_P50 ACROSS_P90`). Correct / wrong at `k = 1.0`, 283 scored targets:

| Record error (along p50/p90, across p50/p90) | Doors, exact panoramas | Doors, 1 m |
|---|---:|---:|
| As measured: 2.6/7.6, 4.6/9.9 | 14/26 | 12/18 |
| Two thirds of it: 1.7/5.1, 3.1/6.6 | 24/9 | 18/17 |
| A third: 0.9/2.5, 1.5/3.3 | 53/2 | 42/4 |
| A quarter: 0.65/1.9, 1.15/2.5 | 69/2 | 49/3 |
| Along-road error alone: 2.6/7.6, 0.8/1.5 | 19/23 | 13/17 |

- With the measured error and plates only the simulator gives 29/58, a wrong share of
  67%; step 1 on real imagery gave 3/5, 63%. The sample is small, but they agree.
- The verdict holds if a third of every distance were INE's own error (27% wrong), and
  on the along-road error alone (55%).
- To meet the gate the records would need to be three to four times closer to their
  doors (about 1 m along the road at the median) with near-exact panorama positions; at
  1 m of panorama error it is still 6 to 9% wrong.

The record's coordinate is the only thing that ties a door to a record, and no capture,
reader or geometry repairs it. What is open, for the user: a more accurate coordinate
or another field that identifies the door; a different definition of an answer; or
ending this line of work. WP6 is not started.

## Work packages for the implementing agent

Do them in order; each ends with the CI checks in `AGENTS.md` green and a commit in the
`type(scope): summary` form. Keep shared logic in `core/`, tests offline with synthetic
fixtures, and every printed figure a count.

**WP1 geometry (`core/geometry.py`, `tests/test_geometry.py`).** Add: a robust median
helper; `align_ordered(left, right, cost, skip_cost)` returning matched index pairs in
order; `theil_sen(points)` returning slope and offset; `implied_width_m(angular_width,
distance)`. Pure functions, tested on synthetic data, including the alignment's behaviour
with missing doors on either side.

**WP2 street model (`core/street_model.py`, `tests/test_street_model.py`).** Replace the
plate-centred model with: `DoorObservation`, `DoorTrack`, `Slot`, `SideModel`,
`StreetModel`, `Assignment` dataclasses; `door_observations(case)`,
`align_panoramas(observations, scene)`, `triangulate_tracks(tracks)`,
`estimate_facade(tracks, ine_points, registry_points, side)`, `attach_numbers(readings,
tracks, scene)`, `fit_sequence(side_model, ine_points, registry_points)`,
`estimate_bias(registry_rows, side_models)`, `assign(target, street_model, k)`. The
existing `localise`, `infer_between` and `decide` stay only until WP3 switches the eval,
then go. Tests use the WP2 synthetic generator (`tests/support/street_synthetic.py`) and
cover: order alignment under camera noise, facade fallback order, attachment of a reading
to the right door, `12` against `12A`, the out-of-sequence flag, bias estimation with
three matches, side ambiguity, each assignment kind and each abstain reason.

**WP3 evaluation (`core/street_eval.py`, `tests/test_street_eval.py`).** `--model
sequence` (default once it passes its tests) with the diagnostics and the
precision-coverage table above; `--registry-rows PATH` to load the street's numbered
records from the evaluation workbook; `--holdout` to score a manifest as the holdout.
Keep the agreement table. The summary JSON holds counts only. This closes step 1.

**WP4 capture, reader and transfer (`core/street_capture.py`, `core/vlm_reader.py`,
`core/street_transfer.py`, their tests).** `door_views`, `--doors`, `--doors-only
--manifest`, the `task` field; `GatewayReader.doors` with its schema and parser (mock
the gateway in tests; include one refusal and one malformed answer); the two-task
transfer. Rehearse the 402 commands locally with `python -I` on a synthetic manifest.

**WP5 scripts and bundle (`scripts/windows/*.bat`, `docs/agents/local-vlm-402-runbook.md`).**
`street_step3.bat` that previews the spend, stops, and after `--confirm-spend` captures,
packs and prints counts; the bundle recipe and SHA-256 appended to the runbook's bundle
history (v25). Delete nothing on 402 yourself; list what the user should delete.

**WP6 integration**, only after the step 3 gate passes, as described in step 5.

## Pre-registered constants

| Constant | Value | Reported at |
|---|---|---|
| Wide tile FOV / pitch / headings | 40 / −5 / −40, 0, +40 per side | fixed |
| Panorama spacing | at most one per 8 m of road | fixed |
| Pair distance for alignment | 30 m | fixed |
| Door distance limit | 25 m from each camera | fixed |
| Triangulation angle | ≥ 10° | fixed |
| Ray consistency for tracks | 3 m | 2, 3, 5 m |
| Implied door width | 0.7 to 4 m | fixed |
| Facade from doors | ≥ 2 tracks | fixed |
| Side decision | across ≥ 2 m | fixed |
| Slot interval cap | 6 m each side | fixed |
| Margin factor `k` | 1.0 | 0.5, 1.0, 1.5, 2.0 |
| Residual scale floor | 1.5 m | fixed |
| Bias correction | ≥ 3 matched records | fixed |
| INE radius | 60 m along the segment; 5 m for inference checks | fixed |

Changing a fixed value after seeing the holdout is tuning on the holdout; do not do it.

## Steps on 402 (USER; share counts only)

**Deploy (no spend).** Bundle v25 (name and SHA-256 in the bundle history of
`docs/agents/local-vlm-402-runbook.md`) holds WP1 to WP5. Copy it to `C:\dnd\transfer\`
on 402, check it, extract it over the repository and run the new tests:

```cmd
certutil -hashfile C:\dnd\transfer\door-number-detector-street-20261202-v25.tar.gz SHA256
tar -xzf C:\dnd\transfer\door-number-detector-street-20261202-v25.tar.gz -C C:\dnd\repo
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m unittest discover -s tests -k street -k geometry -k panoramas -k vlm
```

On 402 (2026-12-02) 206 of the 211 tests passed. The five errors are `GeminiReaderTests`:
the Google SDK is not installed there, and nothing in these steps uses it. The `Camera
lookup failed` lines are tests simulating network errors.

The address file `C:\dnd\data\address\ine-pt-2023.sqlite` is still needed.

**Step 1, free:**

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.street_eval C:\dnd\data\eval\street-capture\manifest-luna.json --address-db C:\dnd\data\address\ine-pt-2023.sqlite --model sequence --registry-rows C:\dnd\eval\n3\dev.xlsx > C:\dnd\eval\street-step1.json
```

Share `street-step1.json`. It contains counts only. Read it for two things before
paying for step 3:

- `gate`: the expectation written above (fewer than 4 wrong on the 17 confirmed rows).
  Without door tiles every reading is a wall plate, which answers more and is wrong more
  often than the door model.
- `summary.all.axis_source`, `panoramas_per_case` and `cameras_excluded`: the road is now
  found from the panorama positions, and discovery probes without a road heading, so
  few panoramas per case here would mean the capture needs fixing first.

**Step 3, paid.** Check that `C:` on 402 has about 5 GB free (images are stored and
packed uncompressed). The Gemma files in `C:\llama\models\` can go if the local models
stay paused.

1. On 402, preview. It spends nothing and prints the largest tile count and cost
   (about EUR 23 expected, at most about EUR 27):

   ```cmd
   cd /d C:\dnd\repo && scripts\windows\street_step3.bat
   ```

2. Capture and pack (Street View is billed here). It adds wide tiles to
   `manifest-luna.json`, keeping `manifest-luna.before-doors.json`, captures the holdout
   into `C:\dnd\data\eval\street-holdout`, and writes two zips to `C:\dnd\transfer\step3`.
   Running it again continues without paying twice for tiles already saved:

   ```cmd
   cd /d C:\dnd\repo && scripts\windows\street_step3.bat --confirm-spend
   copy C:\dnd\transfer\step3\*.zip \\tsclient\C\Users\<windows user>\Downloads\
   ```

3. On the PC (VPN on; `.env` with the `AI_GATEWAY_*` settings of Stage 2, under USD 1).
   Each `read` first reads a drawn door; if it stops there, share that line only and do
   not skip the check:

   ```sh
   cd ~/workspace/door_number_detector && export PYTHONPATH=src
   for set in dev-doors holdout; do
     uv run --locked --no-sync python -m door_number_detector.core.street_transfer read \
       /mnt/c/Users/<windows user>/Downloads/step3-$set.zip \
       --output ~/dnd-eval-envs/step3/step3-$set.jsonl
   done
   cp ~/dnd-eval-envs/step3/step3-*.jsonl /mnt/c/Users/<windows user>/Downloads/
   ```

4. Back on 402, merge, evaluate and get the combined gate:

   ```cmd
   copy \\tsclient\C\Users\<windows user>\Downloads\step3-*.jsonl C:\dnd\transfer\step3\
   cd /d C:\dnd\repo && scripts\windows\street_step3.bat finish
   ```

Share `gate.json`, `dev.json` and `holdout.json` from `C:\dnd\eval\street-step3` (counts
only). `gate.json` is the primary gate: wrong at most 5% of answered on the 17 confirmed
rows plus the holdout, with the curve at each `k`.

**Delete afterwards**, on 402 and on the PC (Downloads and `~/dnd-eval-envs/step3`): the
two zips and the two `.jsonl` readings files; and the Stage 2 zip and readings file if
they are still there. The readings hold numbers read from the street: never paste them.
Keep the captures and manifests.

## Rules for the agent

- Never run a command with `--confirm-spend`, and never call the gateway except through
  tests with a mocked transport. Street View metadata calls are free but still belong to
  the user's runs, not to tests.
- Count-only output everywhere: no coordinates, labels, pano ids, raw text or image
  names in any summary, log line or test fixture derived from real data. Synthetic
  fixtures only in `tests/`.
- Keep the version-1 manifest readable by `ocr_eval`, `candidate_eval`, `replay` and the
  old `street_eval` mode until WP3 lands; the `task` field defaults to `"number"`.
- Rehearse every 402 script locally with `python -I` and a synthetic manifest before
  bundling.
- Run the CI checks from `AGENTS.md` before each commit. Do not weaken lint, types or
  tests to pass.
- Update README and the flowcharts in WP6, not before; until then README's status line on
  the street evaluation points to this plan.

## Out of scope and open

- Google's terms. Section 3.2.3 of the Maps Platform Terms is quoted in the research
  note. It is recorded, not decided, here, and needs a legal read before Stage 3 at
  scale.
- Historical panoramas, panorama tiles outside the Static API, depth data or any
  scraping.
- Human review of the ambiguous band, and Mapillary as a second imagery source. Both
  were ruled out earlier; the user may reopen them. Neither is needed for this design.
- Changing the sweep default or any output contract before the step 3 gate passes.
