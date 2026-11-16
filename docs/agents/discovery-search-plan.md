# Development plan: OCR-driven discovery search

Created: 2026-11-13. Audience: the implementing agent. Read this whole file before
starting. Work through the tasks in order. Each task is one commit.

## Goal

Find the door number at an address from Street View with **few wrong answers**,
better recall than the current sweep, and about 15 images or fewer per address.
The main use is **discovery**: the registry number (`NOME_COMPLETO_PORTA`) is
unknown to the search. A later opt-in verification mode is out of scope here.

The search works in two stages, like a person zooming in Street View:

1. Fetch a few medium-angle "tiles" (FOV 30) pointed at the building front.
2. Run PaddleOCR on each tile. Treat its text boxes as places worth zooming into.
3. Fetch a zoomed view (FOV 10–15) centred on each promising box.
4. Accept a number only when independent images agree, or one reading is near-certain.

No language or vision model is used. The local VLM path stays in the code as an
option but is not used, changed, or deleted by this plan.

## Why (short)

- Street View images are at most 640 px. At FOV 90 that is about 7 px per degree.
  An 8 cm digit 10 m away is about 3 px tall, so wide views cannot locate plaques.
  The VLM localization returned zero regions in 36 of 36 real calls (see
  `docs/agents/local-vlm-402-runbook.md`).
- The sweep (`core/sweep.py`) uses 91 images at FOV 10 around one heading. It found
  4 of 17 visible numbers in the pilot, with 3 confident wrong answers, and spends
  all 91 images on every miss.
- Address points often lie on the road near the camera. The heading to them then
  points along the street, not at the building (issue #8).
- The new `ControlledSearch` (`core/controlled.py`) already has a bounded queue,
  crops, zooms, neighbour panoramas, and replay support. Only its localization
  step failed. This plan replaces that step with OCR text boxes.

## Ground rules

- Follow `AGENTS.md`. Use `uv run` only. Run focused tests while working and the
  full check list below before each commit.
- Commit subjects: `type(scope): imperative summary`, lowercase. Do **not** push,
  open PRs, or comment on GitHub issues unless the user asks.
- **Never** make live Street View, Google, or SQL calls, and never run the capture
  tool with `--confirm-spend`. Tests use fakes only. Steps marked **USER** are run
  by the user on WSTPPORT402. For those, write **one-line** Windows CMD commands
  joined with `&&`. The user only shares aggregate summaries; never ask for rows,
  coordinates, labels, keys, or raw OCR text.
- The registry number must never reach search, region proposal, or acceptance code.
  Only the replay scorer and the batch `MATCH` column may read it.
- Do not change: CSV columns, database schema, web API, authentication/CSRF,
  `CONFIDENCE_THRESHOLD` default, the default `DETECTION_STRATEGY=sweep`, or the
  VLM code. The only intended change to sweep behaviour is Task 4b.
- Keep images, manifests, and results under `APP_DATA_DIR` or another path outside
  the repository. `data/` is git-ignored. Never commit them.
- Stop and ask the user if: a test would need weakening; a task seems to need a
  contract change not listed here; or a check fails twice for an unclear reason.

Full checks (run from the repo root):

```sh
export PYTHONPATH=src
uv lock --check
uv build
uv run --locked --no-sync python -m compileall -q src tests
uv run --locked --no-sync ruff check src tests setup.py
uv run --locked --no-sync ruff format --check src tests setup.py
uv run --locked --no-sync mypy
uv run --locked --no-sync python -m unittest discover -s tests -v
```

## Existing code to know

| Where | What |
|---|---|
| `core/controlled.py` `ControlledSearch.run` | Queue of `(camera, GuidedView)`. For views with `fov >= 60`, calls `perception.locate_regions`, crops each region, runs crop OCR, calls `perception.read_crop`, then prepends a zoom view. Counts `model_calls`. |
| `core/guided.py` | `GuidedView(heading, pitch, fov)`, `OCRObservation(identifier, candidate, text, confidence, box)`, `SearchLimits`, `GuidedSearch._region_view` (box → zoom view, pitch-correct), `_view_key`. |
| `core/ocr.py` `DoorNumberOCR` | `extract_observations(image)` returns `OCRReading(text, confidence 0–1, box normalized (x, y, w, h), number_candidates)` for **every** detected text line. `WATERMARK_STRIP_FRACTION = 0.06`. |
| `core/candidate_selection.py` | `Candidate(number, confidence 0–100, heading_offset, pitch, fov)`. `CandidateSelector.select`, `should_stop`, `_swap_suspicious`, `_suspicion`. Shared with sweep. |
| `core/parsing.py` | `parse_ocr_text`, `DOOR_NUMBER_PATTERN`, `GOOGLE_WATERMARK_PATTERN`. Shared with sweep. |
| `core/google_street_view.py` | `StreetViewFetcher.get_image`, `resolve_camera`, `find_neighbor_cameras`, `heading_to_target`, `distance_m`. `CameraPosition(latitude, longitude, road_heading, fallback, pano_id)`. |
| `core/replay.py` | Offline replay of a JSON manifest. `ReplayScene` serves recorded frames, OCR, crops, regions. `run_case` scores; `main` is the CLI. |
| `core/detector.py` | Builds `ControlledSearch` with `LocalHTTPPerception` when `DETECTION_STRATEGY=guided`. Computes an "alternative heading" for near-camera starts. |
| `core/config.py` | `GUIDED_*` settings. |

`ControlledSearch` already deduplicates readings per panorama/view/number, so the
number of `Candidate` entries for a number equals the number of distinct images that
read it. Crops of one view merge into that view's entry.

## Tasks

### Task 0 — Bank the current work

The worktree on `prototype/agent-search` holds uncommitted, checked work (controlled
search, perception, replay, Excel label-type fix, docs).

1. Run the full checks. If anything fails, stop and report.
2. Look at `git diff` for `core/batch.py`, `core/sources/excel.py`,
   `tests/test_batch.py`, `tests/test_sources.py`. If their changes are only the
   label-type fix (text dtype for `NOME_COMPLETO_PORTA`, `itertuples` + `dict`),
   commit them alone: `fix(batch): preserve excel label types`. Otherwise include them
   in the next commit.
3. Commit the remaining source and tests: `feat(guided): add application-controlled
   search and offline replay`.
4. Commit the docs, `.env.example`, and flowcharts: `docs(guided): record 402 guided
   pilot results and pause`. This plan file goes in the same commit.
5. Create branch `feat/ocr-discovery-search` from that commit. All later tasks go there.
6. Backport the label fix to main: create `fix/excel-label-types` from `origin/main`
   and cherry-pick the fix commit. If it conflicts, `git cherry-pick --abort`, delete
   that branch, and report. Do not push.

Done when: `git status` is clean on `feat/ocr-discovery-search`.

### Task 1 — OCR region proposer

New module `core/regions.py` with one pure function:

```python
def propose_regions(
    observations: Sequence[OCRObservation], *, limit: int = 3
) -> tuple[tuple[float, float, float, float], ...]:
```

Rules, in order:

1. Ignore observations with no `box`, or whose box top is at or below
   `1 - WATERMARK_STRIP_FRACTION`, or whose text matches `GOOGLE_WATERMARK_PATTERN`.
2. Score: `3` if `candidate is not None`; else `2` if the text has any digit; else `1`
   if the stripped text is 1–4 characters long; otherwise ignore it.
3. Sort by score (high first), then box area (small first).
4. Merge: if a box overlaps a selected box once both are padded by 50% of their own
   width/height, replace the selected box with the union of the two. This keeps
   "12" and an adjacent "A" in one zoom.
5. Skip exact duplicate boxes (one OCR line can produce several observations).
6. Return at most `limit` boxes, normalized `(x, y, w, h)`, each inside `[0, 1]`.

Tests in new `tests/test_regions.py`: watermark-strip and watermark-text exclusion,
scoring order, the merge of a number and an adjacent letter, deduplication, limit,
empty input. No images are needed; build `OCRObservation` values directly.

Commit: `feat(guided): propose zoom regions from ocr boxes`.

### Task 2 — Search plan and OCR mode in `ControlledSearch`

In `core/controlled.py`:

1. Add a frozen dataclass, with validation in `__post_init__` (positive values,
   `10 <= tile_fov <= 120`, non-empty tuples):

   ```python
   @dataclass(frozen=True)
   class SearchPlan:
       tile_fov: int = 30
       tile_offsets: tuple[float, ...] = (0, -25, 25, -50, 50)
       tile_pitches: tuple[float, ...] = (0,)
       near_camera_m: float = 5.0
       max_regions_per_view: int = 3
       zoom_source_min_fov: int = 20
   ```

2. Add a pure function `initial_views(camera, target, plan) -> list[GuidedView]`:
   - `d = StreetViewFetcher.distance_m(camera, target)`.
   - If `d > plan.near_camera_m`: bases = `[heading_to_target]`.
   - Else if `camera.road_heading` is not `None`: bases =
     `[(road + 90) % 360, (road - 90) % 360]`. These face the building fronts on both
     sides of the road.
   - Else: bases = `[heading_to_target, (heading_to_target + 180) % 360]`.
   - Output order: for each pitch, for each offset, for each base →
     `GuidedView((base + offset) % 360, pitch, plan.tile_fov)`. Interleaving bases means
     both sides are tried early.
3. Extract two small helpers from the existing inline code, without changing behaviour:
   `crop_pixel_box(region, image) -> tuple[int, int, int, int]` (the 10% padded crop)
   and `zoom_view(view, image, region) -> GuidedView` (the zoom FOV formula plus
   `_region_view`). Task 5 reuses them.
4. Allow `perception: VisualPerception | None` and add `plan: SearchPlan | None = None`
   to `__init__`. **OCR mode** is `perception is None`. In OCR mode:
   - The initial queue is `initial_views(camera, target, plan)` on `camera`.
     `initial_alternative_heading` is ignored. `initial_heading` is still used for
     candidate `heading_offset`.
   - Regions come from `propose_regions(observations, limit=plan.max_regions_per_view)`
     for views with `fov >= plan.zoom_source_min_fov`. No `model_calls` are counted
     and `read_crop` is not called. Crop OCR and the prepended zoom stay the same.
   - Neighbour panorama views and the two views added after a panorama move use
     `plan.tile_fov` and offsets `±25` instead of FOV 90 / 60 and `±30`.
   - The VLM mode (perception given) behaves exactly as it does now.
5. Log counts only, as now. Never log text, numbers, or coordinates.

Tests in `tests/test_guided.py` (or new `tests/test_controlled_ocr.py`), using the
fake Street View and OCR patterns already in `tests/test_guided.py`:
- `initial_views` for far target, near target with road heading (both sides,
  interleaved), near target without road heading.
- OCR mode makes zero model calls and never touches a perception object.
- A number readable only in the zoom of a tile is found, and the zoom view equals
  `zoom_view(tile, image, region)`.
- The `max_images` limit holds in OCR mode.
- All existing VLM-mode tests still pass unchanged.

Commit: `feat(guided): add ocr-driven tile and zoom search mode`.

### Task 3 — Agreement acceptance for guided OCR mode

In `core/candidate_selection.py` add `AgreementSelector(CandidateSelector)`:

- `__init__(confidence_threshold, *, min_views=2, single_view_confidence=99, logger=None)`.
- `support(number)` = number of candidates with that number and
  `confidence >= confidence_threshold`.
- `select(candidates)`: rank by `(support, confidence, -abs(heading_offset or 0),
  len(number))`, high first. Apply the inherited `_swap_suspicious`. Then
  `accepted = self._qualifies(chosen) and (support(chosen.number) >= min_views or
  (chosen.confidence >= single_view_confidence and
  self._suspicion(chosen.number) is Suspicion.CLEAN))`.
- Keep the inherited `should_stop`. `ControlledSearch.accepted()` already requires
  both `select(...).accepted` and `should_stop([winner])`.

Do not change `CandidateSelector` itself. Sweep keeps using it.

Tests in `tests/test_candidate_selection.py`: one view below `single_view_confidence`
is rejected; two images agreeing are accepted; one view at or above
`single_view_confidence` is accepted when clean but not when year-like; ties are
broken by smaller heading offset; base-class tests are unchanged.

Commit: `feat(guided): require multi-view agreement in ocr mode`.

### Task 4 — Configuration, wiring, docs (4a) and parsing precision (4b)

**4a.** In `core/config.py` add:
- `guided_perception` from `GUIDED_PERCEPTION`, values `ocr` (default) or `vlm`;
  anything else raises `ValueError`.
- `guided_min_agreeing_views` from `GUIDED_MIN_AGREEING_VIEWS`, default 2.
- `guided_single_view_confidence` from `GUIDED_SINGLE_VIEW_CONFIDENCE`, default 99,
  valid range 1–100.
- Change the `GUIDED_NEAR_CAMERA_METERS` default from 2.0 to 5.0.

In `core/detector.py`, when `DETECTION_STRATEGY=guided`, `guided_perception == "ocr"`,
and nothing is injected:
- Build `ControlledSearch(street_view, ocr, None, AgreementSelector(...), limits=...,
  plan=SearchPlan(near_camera_m=config.guided_near_camera_meters))`.
- Set `self.candidate_selector` to that same `AgreementSelector` so the final decision
  uses it. `self.sweep` keeps its own plain `CandidateSelector`.
- Do not require `LOCAL_VLM_*` settings and do not compute the alternative heading.
- `vlm` keeps today's behaviour, apart from the new near-camera default. Injected
  planners/perceptions keep working.

Tests in `tests/test_detector_dependencies.py`: guided+ocr builds without VLM
settings and with no HTTP client; guided+vlm still requires both VLM settings; sweep
is unchanged; invalid `GUIDED_PERCEPTION` raises.

Update `.env.example` (new keys with one-line comments), the README guided section,
and both flowcharts (`flowcharts/flowchart.mmd`, `flowcharts/flowchart_pt.mmd`):
tiles → OCR → zoom → agreement.

Commit: `feat(guided): run guided search with ocr perception by default`.

**4b.** In `core/parsing.py` `parse_ocr_text`, before extracting numbers:
- Return `[]` if the line contains 7 or more digits in total (phone numbers).
- Remove Portuguese postal codes matching `\b\d{4}\s?-\s?\d{3}\b` from the text.

This affects sweep too, so it is a separate commit. Tests in
`tests/test_parsing.py`: `"912345678"`, `"Tel 912 345 678"`, `"1700-123 Lisboa"`,
`"1700-123 Lisboa 12"` → `["12"]`. Existing door-number cases are unchanged.

Commit: `fix(parsing): ignore phone numbers and postal codes`.

### Task 5 — Capture tool for the evaluation set

New module `core/capture.py`, CLI `python -m door_number_detector.core.capture`.
It records each address once, with images and OCR, so strategies can be compared
offline for free. Only the user runs it, on 402.

Arguments:
- `workbook` (xlsx, read with `read_excel_any`; needs `NOME_COMPLETO_PORTA`,
  `LATITUDE`, `LONGITUDE`; optional `MANUAL_CATEGORY`).
- `--output DIR` (required; refuse a path inside the git repository).
- `--max-addresses N` (required, 1–200).
- `--max-images-per-address` (default 40, 1–100).
- `--confirm-spend`.

Without `--confirm-spend`: build no Street View client and make no network calls.
Print the number of rows to capture and the maximum cost
(`rows × max images × 0.0064` EUR), then exit 0.

With `--confirm-spend`, for each of the first N rows with valid coordinates:
1. `resolve_camera`; skip with a count if `NoImageryAvailable`.
2. Capture order, stopping at the per-address image cap:
   - Main camera tiles from `initial_views` with an extended plan: offsets
     `(0, -25, 25, -50, 50, -75, 75)`, pitch `0`. After each tile, run OCR,
     `propose_regions` (limit 3), and fetch each `zoom_view`.
   - `find_neighbor_cameras(max_probes=4)`; for the two nearest neighbours, tiles at
     offsets `(0, -25, 25)` toward the target, each followed by its zooms.
   - Main camera tiles at pitch `15` with the same offsets, with zooms.
3. Save each image as PNG `cases/<case_id>/<n>.png`. Record a frame:
   `camera` (`latitude`, `longitude`, `pano_id`, `road_heading`), `heading`, `pitch`,
   `fov`, `image`, `ocr` (list of `text`, `confidence`, `box`), and for each proposed
   region `crops: [{box, ocr}]`. The crop `box` is `crop_pixel_box` divided by the
   image size, so replay rebuilds identical pixels.
4. Case fields: `id` `c0001`, `c0002`, … in row order; `label` = registry number;
   `category` = `MANUAL_CATEGORY` if it is a valid replay category, else `registry`;
   use `uncertain` if the label does not parse to exactly one number;
   `heading` = heading to target; `target_latitude`, `target_longitude`; `camera`;
   `frames`; `neighbors` (camera records, possibly empty).
5. After each case, rewrite `manifest.json` (`{"version": 1, "cases": [...]}`)
   atomically (temporary file then replace). On restart, skip case IDs already in the
   manifest.
6. Log counts only. At the end print images fetched, estimated cost, cases, and skips.

Tests in new `tests/test_capture.py`, with a fake fetcher returning synthetic PIL
images and a fake OCR: no client is created without `--confirm-spend`; the image cap
holds; resume skips captured cases; the output path inside the repo is refused; and a
captured manifest replays via `replay.run_case(..., allow_image_files=True)` with
`covered is True`.

Commit: `feat(eval): add one-time evaluation capture tool`.

### Task 6 — Replay support for OCR mode and tuning

In `core/replay.py`:
- `_camera` reads optional `road_heading`.
- Accept category `registry`. Score it like `visible`. Report it separately.
- CLI flags: `--perception {recorded,ocr}` (default `recorded`; `ocr` passes
  `perception=None`), `--min-agreeing-views`, `--single-view-confidence`,
  `--near-camera-meters`, `--tile-offsets` (comma list), `--tile-pitches`,
  `--tile-fov`, `--max-regions-per-view`, `--view-tolerance-degrees` (default 0),
  and `--summary-only`.
- With `--perception ocr`, use `AgreementSelector` and a `SearchPlan` built from the
  flags. `run_case` currently does `perception or scene`, so add an explicit mode
  argument rather than relying on `None`. Record every effective setting, including the threshold, in
  `configuration`.
- `--view-tolerance-degrees T > 0`: when an exact view is missing, serve the captured
  frame on the same camera with the same FOV whose heading and pitch are both within
  `T` degrees. Pick the closest one. Otherwise it is missing, as now.
- Summary per category: correct, wrong, abstained, wrong share of accepted, and
  images p50/p90. `--summary-only` prints only `configuration` and `summary`.
- Replay stays network-free.

Tests in `tests/test_replay.py`: the `registry` category; OCR perception mode on a
recorded manifest; tolerance hit and miss; `--summary-only` output has no `cases`.

Update the README replay section. Commit: `feat(eval): tune ocr search via replay`.

After Task 6, run the full checks and stop. Tell the user the branch is ready for
the **USER** steps below. Prepare the source-only zip the same way as earlier 402
deployments (see the runbook). Never include `.env`, `data/`, or models.

## USER steps (402; the agent only writes the commands)

| Step | What | Spend cap |
|---|---|---|
| U1 | Deploy the branch to 402. Run `tests/test_regions.py`, `test_capture.py`, `test_replay.py`, `test_guided.py`, and `test_candidate_selection.py` there. | None |
| U2 | Prepare an approved narrow extract (follow the 401 rules: no broad scans). Put about 80 dev rows, including the 17 manually confirmed rows with `MANUAL_CATEGORY=visible`, in `dev.xlsx`. Put a **separate** set of about 50 fresh rows in `holdout.xlsx` and do not use it until U5. | None |
| U3 | Run capture on `dev.xlsx`: first without `--confirm-spend` to see the cap, then with it. | ≤ 80 × 40 × 0.0064 = EUR 20.48 |
| U4 | Tuning loop: the agent proposes replay commands (`--summary-only`). The user runs them and shares the summary JSON only. For each "wrong" against the registry, the user looks at the stored images and reports **counts** of registry errors versus detection errors. | None |
| U5 | Freeze the commit and settings. Run the sweep and guided OCR live on `holdout.xlsx`. | Sweep ≤ 50 × 91 × 0.0064 = EUR 29.12; guided ≤ 50 × 12 × 0.0064 = EUR 3.84 |
| U6 | The user decides whether guided OCR becomes the default. | None |

Example command shape (one line, run from `C:\dnd\repo` so `.env` loads):

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.capture C:\dnd\eval\dev.xlsx --output C:\dnd\data\eval\dev-capture --max-addresses 80
```

### Tuning (U4) — agent guidance

- Tune on the dev set only. Start with the defaults, then vary one knob at a time:
  `tile_offsets`, `tile_pitches`, `near_camera_m`, `max_regions_per_view`,
  `min_agreeing_views`, `single_view_confidence`, confidence threshold, `max_images`.
- Choose the setting with the most correct answers among those whose wrong share of
  accepted answers is at most 5% (registry errors confirmed by the user are not
  counted as wrong), and whose median images per address is at most 15.
- Write the chosen defaults into `SearchPlan` and `Config`, with tests, in one commit:
  `chore(guided): set tuned ocr search defaults`. Record the dev summary (aggregates
  only) in the runbook.

### Pass criteria for U5 (agree with the user before U5)

On the holdout, guided OCR passes if all of these hold:
1. Correct answers ≥ the sweep's.
2. Wrong accepted answers ≤ the sweep's, and ≤ 5% of guided's accepted answers.
3. Median images per address ≤ 15.
4. 95th-percentile detector time per address ≤ 120 s on 402.

## Status after N2 diagnostics (2026-11-13)

U1 passed on 402. U3 captured only the 17 manually confirmed rows (EUR 3.28),
because there is no approved extract for more dev rows or for the holdout. U4 found
no setting under the 5% wrong-share gate. The best was 4 correct and 1 wrong out
of 5 accepted. N1 reproduced recorded OCR exactly (4/1), with median 2.5 s per
address. See the runbook section "OCR discovery search: dev capture and replay
tuning" for the full tuning table.

N2 diagnostics: the label appears in captured frame/crop OCR in 7/17 cases and in
the bounded search in 5/17. Two cases have the label in the full capture but not
in the search; ten have no parseable label in any captured OCR/crop. The default
wrong c0017 is a single-view reading at 25° and disappears with wide offsets or
single-view acceptance off. Wrong c0006 remains at the target heading: with
single-view off it is supported by two views from one camera about 9 m away. It
may be a registry error, but count it as wrong until independently verified. The
corrected v4 histogram shows all 3 accepted correct cases and c0006 have support
from exactly 1 camera. A multi-camera gate would remove correct answers as well
as the wrong one, so do not add one. No settings are frozen; U5 must not run.

The user will not review images by hand. Use aggregate automated diagnostics
instead of the image checks in U4. Tasks 7 and 8 are in commit `45c1653` and
bundle v2. Task 9 is in `2c1cab4`; commit `079a57b` fixes the first 402 result's
empty wrong-camera histogram. Bundle v4 contains that fix. The v3 histogram is
not valid evidence for deciding a camera gate.

Work through the steps below in order. Each code task is one commit, with the
full checks and a new source-only bundle.

### Step N1 — Free timing and OCR consistency check (USER, no spend)

Replay the best setting with live PaddleOCR on the stored images. This measures
per-address detector time (criterion 4, apart from network latency). It also checks
that recorded OCR matches what PaddleOCR produces now.

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.replay C:\dnd\data\eval\dev-capture\manifest.json --perception ocr --allow-image-files --pixel-ocr --summary-only --tile-offsets 0,-25,25,-50,50,-75,75
```

Expect the same correct/wrong counts as the recorded run (4/1). `median_seconds`
gives the OCR cost per address.

Done 2026-11-13: the result matched exactly (4 correct, 1 wrong, 155 images), with
a median of 2.5 s per address.

### Task 7 — Per-case replay diagnostics (DONE: `45c1653`)

Add `--diagnostics` to `core/replay.py`. It must never print numbers, OCR text,
labels or coordinates; it prints only sanitized case IDs, booleans, counts and
rounded angles. Per case:

- `label_in_capture`: the label is parsed from any captured frame or crop OCR of
  the case, whatever the search did. This is the recall ceiling.
- `label_in_search`: the label is among the search's candidates at any confidence.
- `label_best_confidence`: the highest confidence of a label reading in the search.
- For the chosen candidate: `support`, `max_confidence`, `distinct_cameras`,
  `abs_heading_offset` (rounded to 5°), and `accept_path` (`agreement` or
  `single_view`).
- `wrong_kind` for wrong answers: `suffix` if the prediction and label differ only
  by a trailing letter; `off_axis` if `abs_heading_offset > 30`; otherwise `other`.

Add summary counts for each field: `label_in_capture`, `label_in_search`,
`wrong_kind`, and `accept_path` split by correct and wrong. Only the scorer reads
the label. Search and acceptance must not change. Test with synthetic manifests.

Commit: `feat(eval): add count-only replay diagnostics`.

### Task 8 — Allow turning off single-view acceptance (DONE: `45c1653`)

Confidence is rounded to a whole percent, so `single_view_confidence=100` still
accepts single readings at 99.5% or above. Let `AgreementSelector` take
`single_view_confidence=None`. Then `GUIDED_SINGLE_VIEW_CONFIDENCE=off` and replay
`--single-view-confidence off` require multi-view agreement only. Keep the default
at 99. Add tests in the selector, config and replay suites.

Commit: `feat(guided): allow disabling single-view acceptance`.

### Task 9 — Aggregate camera support in replay diagnostics (DONE: `2c1cab4`, fix `079a57b`)

The summary-only `distinct_camera_counts` is split by correct and wrong accepted
cases. It reports only counts, not case IDs or OCR/label data. Tests cover both
groups. The `off_axis` classifier now follows the exact `>30°` rule regardless of
camera-to-target distance.

Commit after final checks: `feat(eval): summarize camera support in replay diagnostics`.

### Step N2 — Diagnose on 402 (USER, no spend, DONE)

Deploy bundle v4 and run this one free replay. Share its summary JSON only.
Use the correct/wrong distinct-camera counts to decide whether a multi-camera
gate would remove c0006 without also removing correct answers.

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.replay C:\dnd\data\eval\dev-capture\manifest.json --perception ocr --allow-image-files --summary-only --diagnostics --tile-offsets 0,-25,25,-50,50,-75,75 --single-view-confidence off
```

Then pick the branch below from the summary:

| Finding | Next change (tune by replay, one knob at a time) |
|---|---|
| Label in capture for few abstaining cases | OCR is the limit. Stop search tuning and start the separate PaddleOCR plan on the stored images (zoom FOV, crop upscaling, detection thresholds). |
| Label in capture but not in search | Search order or budget is the limit. Try zooms before the remaining tiles, a per-camera tile cap, or neighbour panoramas earlier. |
| Wrong answers are `off_axis` | Add a heading gate to `AgreementSelector`: a candidate needs `abs_heading_offset <= N`. Tune `N`. |
| Wrong answers have one camera, correct answers have multiple | Add a `min_agreeing_cameras` gate to `AgreementSelector`, default 1, and tune it offline. |
| Wrong and correct answers have the same camera support | Do not add a camera gate; improve OCR/search coverage instead. |
| Wrong answers are `suffix` | Fix how letters attach in zoom crops and region merging. Add parsing tests. |
| Wrong answers are `other` and single-view | Keep `single_view_confidence=off` only if it reduces wrong answers without unacceptable loss of correct answers. |

### Step N2b — Replay the full captured view budget (USER, no spend, DONE)

The 12-image search leaves two labels unreached even though they appear in the
stored capture. Replay up to the capture cap with the wide offsets and
agreement-only acceptance. This makes no Street View calls. If coverage is less
than 17/17, discard the comparison. Report the aggregate summary only.

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.replay C:\dnd\data\eval\dev-capture\manifest.json --perception ocr --allow-image-files --summary-only --diagnostics --tile-offsets 0,-25,25,-50,50,-75,75 --single-view-confidence off --max-images 40
```

If the search finds more labels and correct answers without adding wrong answers,
the next experiment is search ordering/coverage within the existing captured
views. If it does not, OCR/capture coverage is dominant; do not keep increasing
budgets or lower the confidence threshold. PaddleOCR tuning remains a separate
offline plan on the approved stored images.

Result: 16/17 covered (also with a 1° view tolerance). On the covered cases,
answers were unchanged (3 correct, 1 wrong) while images rose to p50 18 and p90
33. OCR/capture coverage is dominant. Search tuning stops here; keep the
12-image budget.

### Decision after N2b (2026-11-13)

- Don't freeze settings, change defaults, add a camera gate or heading gate, or
  run U5. The best dev setting is wide offsets with single-view acceptance at 99
  (4 correct, 1 wrong out of 17). That is only a candidate.
- c0006 is the only remaining wrong answer. It is read in two views of one camera
  at the target heading. It may be a registry error, but no gate separates it
  from the correct answers on this set.
- Next work, in order:
  1. **Offline OCR coverage plan (no spend).** See
     `docs/agents/ocr-coverage-plan.md`. The `core.ocr_eval` tool reruns
     PaddleOCR with chosen settings on the stored dev images and counts how
     often the label is read. Success means more labels read without new
     repeated distractor numbers.
  2. **N3 larger dev set (needs approved `ID_RUA` values, ≤ EUR 51.20).** It is
     still needed for the 5% gate, whatever the OCR plan finds.

### Step N3 — A larger dev set and the holdout (USER, needs approval)

The 5% gate needs about 60 accepted answers with no wrong ones, which is about
200 addresses at the current acceptance rate. The user provides approved `ID_RUA`
values for about 200 dev rows and a separate set for about 50 holdout rows, on
different streets, following the 401 rules. The agent writes one-line
extract-to-xlsx commands using the existing per-street SQL source. Rows without
`MANUAL_CATEGORY` are scored as `registry`, and wrong answers are split by Task 7
diagnostics instead of by hand.

Capture spend cap: 200 × 40 × 0.0064 = EUR 51.20. At the observed ~30 images per
address, expect about EUR 38. Re-run the round-1 settings on the new set before any
new tuning.

Chosen by the user on 2026-11-16. Tool: `core.eval_extract` (one parameterized
per-street query per approved `ID_RUA`, the app's own source query; no broad
scans; nothing queried without `--confirm-query`; counts-only output).

- It keeps the 17 confirmed rows first, in order, so capture case IDs
  `c0001`–`c0017` match the existing dev capture and resume skips them.
- It samples up to `--rows-per-street` (default 5) rows per street locally with
  a fixed seed, and drops labels that are not one number (for example `SN`).
- Dev and holdout streets must not overlap, and holdout streets must not
  include the base rows' streets. Caps: 60 streets, 200 dev rows, 100 holdout
  rows.
- About 37 dev streets and 10 holdout streets give ~200 dev and ~50 holdout rows.
- Run it where the approved SQL source is reachable with the `.env` source
  settings. If 402 cannot reach it, run the same command on the dev box and copy
  the two workbooks to `C:\dnd\eval\n3\`.

Commands (replace the ID lists with the approved values):

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.eval_extract --base-dev C:\dnd\eval\dev.xlsx --dev-streets 101,102,103 --holdout-streets 201,202 --output-dir C:\dnd\eval\n3
```

Add `--confirm-query` to query and write `dev.xlsx` and `holdout.xlsx`. Then
preview and run the capture into the existing dev capture so the first 17 cases
are skipped (preview first, then add `--confirm-spend`):

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.capture C:\dnd\eval\n3\dev.xlsx --output C:\dnd\data\eval\dev-capture --max-addresses 200
```

The preview overstates cost because it counts the 17 already-captured rows. Do
not capture or replay `holdout.xlsx` before U5.

### Notes

- Tuning `near_camera_m` needs views the capture doesn't have. Use
  `--view-tolerance-degrees` or leave that setting alone.
- Don't run U5 until a dev setting meets the gate with at least 60 accepted answers.

## Out of scope for this plan

- Verification mode (registry-assisted). It needs a new outcome and CSV/database
  fields, so it gets its own spec after U6.
- Any VLM change or removal; model downloads.
- Street-level batching, image caching between addresses, odd/even inference.
- PaddleOCR model or parameter upgrades. Do these later, offline, on the stored
  dev images, as a separate plan.
- Changing the default `DETECTION_STRATEGY`. That is U6's decision.
