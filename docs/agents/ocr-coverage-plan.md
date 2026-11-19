# Plan: offline OCR coverage on the stored dev images

Created: 2026-11-13. Audience: the implementing agent and the user on 402.
Follows `docs/agents/discovery-search-plan.md` ("Decision after N2b").

## Why

On the 17-row dev capture, PaddleOCR never reads the registry label in any of
the ~30 captured frames and crops for 9–10 addresses. More search budget changed
nothing. OCR coverage is the main limit on recall, so tune OCR offline on the
510 stored images before any more Street View spend.

## Hypotheses

1. **Detection runs at lower resolution than the scan.** Frames are 640 px and
   are upscaled 2x to 1280 px, but PaddleOCR 2.7 shrinks the detection input to
   `det_limit_side_len` (default 960). Small plaques may be lost before
   detection. Try 1280 and 1920.
2. **A 3x upscale helps small digits** only if detection is allowed to use it
   (pair with `det_limit_side_len` 1920).
3. **Lower detection thresholds find faint text** (`det_db_thresh`,
   `det_db_box_thresh`), at the risk of more distractor numbers.
4. **Wider text boxes help recognition** of tightly cropped digits
   (`det_db_unclip_ratio` 2.0).
5. **More crop padding helps** crop OCR of plaques near box edges
   (`crop padding` 0.2–0.3).

Zoom FOV cannot be tuned offline: new zoom views need new Street View images.

## Tool (done)

`python -m door_number_detector.core.ocr_eval MANIFEST --allow-image-files`
reruns OCR on every stored frame and on crops of the regions that OCR proposes.
It makes no network calls and prints counts only. Flags: `--upscale`,
`--det-db-thresh`, `--det-db-box-thresh`, `--det-db-unclip-ratio`,
`--det-limit-side-len`, `--crop-padding`, `--max-regions-per-view`,
`--confidence-threshold`, `--summary-only`. `OCRSettings` defaults reproduce the
production reader; `crop_pixel_box(padding=0.1)` is unchanged by default; the
sweep keeps its fixed 2x scan.

Summary metrics (scored = labelled cases with one parseable label):

| Metric | Meaning |
|---|---|
| `label_read` | Label read in any frame or crop, any confidence (recall ceiling). |
| `label_at_threshold` | Label read at or above the threshold in at least 1 image. |
| `label_at_threshold_2plus` | ... in at least 2 images, so agreement could accept it. |
| `cases_with_distractor_at_threshold_2plus` | Cases where another number reaches the threshold in 2+ images (wrong-answer risk). |
| `median_seconds_per_case`, `p90_seconds_per_case` | OCR time for all stored images of a case. |

## Step O1 — Baseline (USER, no spend)

Run the defaults. `label_read` should be close to the replay diagnostic
`label_in_capture` = 7; small differences come from re-proposing crop regions.

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.ocr_eval C:\dnd\data\eval\dev-capture\manifest.json --allow-image-files --summary-only
```

Measured on 402 (2026-11-13): 17/17 scored, 510 images; `label_read` 7,
`label_at_threshold` 4, `label_at_threshold_2plus` 3, cases with threshold-level
distractors 4 (2 repeated in 2+ images). Median/P90 time per case: 9.50/25.74 s.
This agrees with replay's 7/17 `label_in_capture`. Keep this as O1 baseline.

## Step O2 — One knob at a time (USER, no spend)

Compare each run with O1. Share summaries only.

| Run | Flags |
|---|---|
| O2a | `--det-limit-side-len 1280` |
| O2b | `--det-limit-side-len 1920` |
| O2c | `--upscale 3 --det-limit-side-len 1920` |
| O2d | `--det-db-thresh 0.1 --det-db-box-thresh 0.3` |
| O2e | `--det-db-unclip-ratio 2.0` |
| O2f | `--crop-padding 0.3` |

Then combine the helpful knobs in one run.

Measured on 402 (2026-11-13), 17 cases and 510 images each:

| Run | Read | At 99% | At 99% in 2+ | Distractor cases | Repeated distractor cases | Median / P90 s |
|---|---:|---:|---:|---:|---:|---:|
| O1 baseline | 7 | 4 | 3 | 4 | 2 | 9.5 / 25.7 |
| O2a limit 1280 | 7 | 6 | 4 | 7 | 2 | 12.7 / 32.4 |
| O2b limit 1920 | 7 | 6 | 4 | 7 | 2 | 12.9 / 30.6 |
| O2c upscale 3, limit 1920 | 7 | 5 | 2 | 6 | 3 | 24.6 / 46.6 |
| O2d thresholds 0.1/0.3 | 7 | 5 | 3 | 4 | 2 | 8.5 / 24.1 |
| O2e unclip 2.0 | 7 | 4 | 2 | 4 | 2 | 7.9 / 23.9 |
| O2f crop padding 0.3 | 7 | 5 | 3 | 3 | 2 | 9.0 / 27.5 |
| O2g1 limit 1280, padding 0.3 | 7 | 5 | 3 | 5 | 3 | 15.0 / 38.2 |
| O2g2 O2g1 + thresholds 0.1/0.3 | 7 | 5 | 2 | 4 | 3 | 13.4 / 40.6 |

Findings:

- **No setting raises `label_read`.** Under the decision rule below, OCR
  parameters are not the lever for the 10 unread addresses: PaddleOCR never
  reads their label at any confidence, in any stored frame or crop.
- Settings only change confidence for labels already read. The detection limit
  of 1280 (hypothesis 1) is the best single knob: 6 labels at 99% and 4 in 2+
  images, with repeated distractors unchanged at 2. It also raises single-image
  distractor cases from 4 to 7, which matters only while single-view acceptance
  is on. 1920 gives the same counts; 1280 is cheaper.
- 3x upscale (hypothesis 2) and unclip 2.0 (hypothesis 4) are worse. Lower
  thresholds (3) and crop padding 0.3 (5) each add one label at 99%; padding
  also lowers distractor cases to 3.

### Step O2g — Combinations (USER, no spend)

| Run | Flags |
|---|---|
| O2g1 | `--det-limit-side-len 1280 --crop-padding 0.3` |
| O2g2 | `--det-limit-side-len 1280 --crop-padding 0.3 --det-db-thresh 0.1 --det-db-box-thresh 0.3` |

## Step O4 — Do the plaques ever reach the camera at readable size? (needs approval)

Zoom views are only fetched for regions where OCR already sees text in a FOV 30
tile. If PaddleOCR cannot detect the plaque at FOV 30, the search never zooms on
it, and no offline OCR setting can fix that. The manual confirmations were made
in the Street View viewer, where the user can zoom far beyond a 640 px FOV 30
tile.

Test this before more tuning: for the 10 addresses whose label is never read,
capture a fixed FOV 15 grid around the target heading (offsets −30 to +30 in
10° steps, pitch 0 and 10; 14 images each), then run `ocr_eval` on it.

- Cost: 10 × 14 × EUR 0.0064 = EUR 0.90 for far cameras; close cameras face
  both street sides, so up to 28 images. Spend approved by the user on
  2026-11-13. Tool: `core.grid_capture` (no metadata calls; preview without
  `--confirm-spend`).

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.grid_capture C:\dnd\data\eval\dev-capture\manifest.json --output C:\dnd\data\eval\grid-capture --only-unread
```

Then, with the previewed cost confirmed, add `--confirm-spend`, and evaluate:

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.ocr_eval C:\dnd\data\eval\grid-capture\manifest.json --allow-image-files --summary-only
```

Done 2026-11-16: the tool selected 10 cases, saved 210 images with no fetch
errors, at an estimated cost of EUR 1.344 (close-camera cases use both road
sides). Default OCR read the label in 1/10 cases at any confidence, 0/10 at 99%,
and in 0/10 at 99% in 2+ images. One label in ten is not evidence that an OCR-
independent zoom sweep is worthwhile yet.

Next, run the two most promising OCR configurations on this small grid set.
First use detection limit 1280, which led O2; then add the lower thresholds,
which helped O2d. Share summaries only:

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.ocr_eval C:\dnd\data\eval\grid-capture\manifest.json --allow-image-files --summary-only --det-limit-side-len 1280 && echo ===== && %USERPROFILE%\py311\python.exe -m door_number_detector.core.ocr_eval C:\dnd\data\eval\grid-capture\manifest.json --allow-image-files --summary-only --det-limit-side-len 1280 --det-db-thresh 0.1 --det-db-box-thresh 0.3
```

If neither reads additional labels, stop OCR parameter tuning: the grid raised
the any-confidence ceiling by only 1 case (7/17 to 8/17) and no label reaches
acceptance confidence. Remaining routes are a different OCR recognizer (separate
plan), neighboring panoramas (needs another approved spend decision), or a larger
dev set to test whether these patterns generalize. The grid does not prove that
the labels are physically unreadable to a person or to another recognizer.

Measured 2026-11-16 on the grid (10 cases, 210 images): limit 1280 read 0/10
labels (2 cases with a distractor at 99%, none repeated); limit 1280 plus lower
thresholds read 0/10 (1 distractor case). Both are worse than the default's 1/10.

## Decision (2026-11-16)

**Stop PaddleOCR parameter tuning. Keep the production OCR defaults.**

- No setting raised `label_read` on the dev capture (7/17 throughout).
- The 1280 limit raised dev labels at 99% from 4 to 6, but lost the only grid
  read and raised single-image distractors. The evidence is mixed on 17 rows, so
  Step O3 (wiring settings into the guided path) is not started.
- The FOV 15 grid (EUR 1.344) lifted the any-confidence ceiling from 7/17 to
  8/17 and gave no 99% reads. An OCR-independent zoom sweep is not justified.

With PaddleOCR 2.7 on these images, about 7–8 of 17 confirmed-visible labels
are readable at all, and the guided search already finds 4 of them correctly.
The remaining options each need a user decision:

1. **Larger dev set (N3).** About 200 rows, ≤ EUR 51.20, needs approved
   `ID_RUA` values. It tests whether the 17-row patterns generalize, gives the
   sample size the 5% gate needs, and provides images for option 2.
2. **Different recognizer (new plan).** Evaluate another OCR model offline on
   the 720 stored images with `ocr_eval`. Needs a dependency change and model
   files transferred to 402.
3. **Neighbouring panoramas for unread cases.** Another paid capture; only
   worth it if option 1 shows many addresses fail from the main camera.

## Step O5 — Other recognizers on the stored images (USER, no spend)

Added 2026-11-18. PaddleOCR 2.7 settings are exhausted (see the Decision above).
This step asks whether a newer recognizer reads labels that PaddleOCR 2.7 never
reads, using the same 720 stored images (510 dev + 210 grid) and the same counts.
No Street View calls, no change to the application or its dependencies.

`core.ocr_eval` takes `--reader` and `--model-dir`:

| Reader | Model | Notes |
|---|---|---|
| `paddle` (default) | PaddleOCR 2.7 (production) | Unchanged; O1 baseline. |
| `ppocrv5` | PP-OCRv5 server det + rec (PaddleOCR 3.4.1, Paddle 3.2.2) | Detector input capped at 1280 px. Apache-2.0. |
| `florence2` | Florence-2 base or large (Transformers 5.23, CPU torch) | Prompt `<OCR_WITH_REGION>`, greedy decoding. MIT. |

All readers get the same 2x upscale, watermark mask, parsing, region proposals and
crops; `--upscale` still applies. The `--det-*` flags apply only to `paddle`.
Readers load from `--model-dir` with local files only and never download.

Confidence scales differ. PP-OCRv5 scores are its own recognizer scores. Florence
line confidence is the product of its text-token probabilities, so it is typically
a little lower (97–98 on clean synthetic plaques). **Compare `label_read`
(any confidence) across readers.** Threshold counts are only comparable within
one reader.

### Why separate environments

PaddleOCR 3 / Paddle 3 cannot be installed next to the pinned PaddleOCR 2.7, and
torch is not an application dependency. Each reader gets its own embeddable
Python on 402. The application's `pyproject.toml`, `uv.lock` and
`requirements.txt` do not change. Pinned Windows wheel sets are in
`scripts/ocr_readers/requirements-{ppocrv5,florence2}-win.txt`, generated from
the `.in` files beside them with
`uv pip compile X.in --python-platform x86_64-pc-windows-msvc --python-version 3.11 --only-binary :all:`
(add `--torch-backend cpu` for Florence).

Use Paddle 3.2.2, not 3.3.x: with 3.3.1, oneDNN CPU inference fails on these
models, and turning oneDNN off pushed memory above 4 GB per process.

### Measured on the Linux dev box (synthetic 3-case manifest, 15 frames)

All three readers read the pasted plaques (`275`, `63A`) and nothing in the
blank case. Measured with a memory guard and proxies pointed at a dead port
(any network attempt would have failed):

| Reader | Peak memory | Seconds per image incl. crops (14 threads) |
|---|---:|---:|
| `paddle` | — | ~0.2 |
| `ppocrv5` | 2.8 GB | ~6 |
| `florence2` base | 1.7 GB | ~6 |
| `florence2` large | 4.0 GB | ~24 |

Real frames have more text, hence more crops and tokens. Expect 402 (8 vCPU) to be
1.5–2x slower: roughly 1.5–2 h each for `ppocrv5` and Florence base on the 510
dev images, and an overnight run for Florence large. Run one reader at a time.

### Transfer bundle (prepared on the dev box)

`~/dnd-eval-envs/transfer/` on the dev box holds everything 402 needs: two
Windows wheelhouses (each with a pip wheel), the pinned requirement files, the
Python 3.11.9 embeddable zip, and model folders `models/ppocrv5`,
`models/florence-2-base`, `models/florence-2-large`. Copy it to `C:\dnd\ocr-readers\`
on 402. Models come from Hugging Face (`PaddlePaddle/PP-OCRv5_server_det`,
`PaddlePaddle/PP-OCRv5_server_rec`, `florence-community/Florence-2-base|large`).

### Setup on 402 (USER, once per reader)

Unzip `python-3.11.9-embed-amd64.zip` twice, to `%USERPROFILE%\py311-ppocrv5`
and `%USERPROFILE%\py311-florence2`. In each, edit `python311._pth`: uncomment
`import site` and add a line `C:\dnd\repo\src`, exactly as for the existing
`py311`. Then install offline (one line per environment; pip runs from its wheel):

```cmd
cd /d C:\dnd\ocr-readers && for %f in (wheelhouse-ppocrv5\pip-*.whl) do %USERPROFILE%\py311-ppocrv5\python.exe %f/pip install --no-index --find-links wheelhouse-ppocrv5 -r requirements-ppocrv5-win.txt
```

```cmd
cd /d C:\dnd\ocr-readers && for %f in (wheelhouse-florence2\pip-*.whl) do %USERPROFILE%\py311-florence2\python.exe %f/pip install --no-index --find-links wheelhouse-florence2 -r requirements-florence2-win.txt
```

Use the existing `C:\dnd\repo` source after deploying the bundle that contains
this step.

### Runs (USER, share summary JSON only)

PP-OCRv5 on the dev capture, then the grid:

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311-ppocrv5\python.exe -m door_number_detector.core.ocr_eval C:\dnd\data\eval\dev-capture\manifest.json --allow-image-files --summary-only --reader ppocrv5 --model-dir C:\dnd\ocr-readers\models\ppocrv5 && %USERPROFILE%\py311-ppocrv5\python.exe -m door_number_detector.core.ocr_eval C:\dnd\data\eval\grid-capture\manifest.json --allow-image-files --summary-only --reader ppocrv5 --model-dir C:\dnd\ocr-readers\models\ppocrv5
```

Florence-2 base on both (replace `florence-2-base` with `florence-2-large` for
the overnight run, only if base is promising):

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311-florence2\python.exe -m door_number_detector.core.ocr_eval C:\dnd\data\eval\dev-capture\manifest.json --allow-image-files --summary-only --reader florence2 --model-dir C:\dnd\ocr-readers\models\florence-2-base && %USERPROFILE%\py311-florence2\python.exe -m door_number_detector.core.ocr_eval C:\dnd\data\eval\grid-capture\manifest.json --allow-image-files --summary-only --reader florence2 --model-dir C:\dnd\ocr-readers\models\florence-2-base
```

### Decision rule (fixed before the runs)

Baseline (PaddleOCR 2.7): `label_read` 7/17 on dev, 1/10 on the grid.

- **Recognizer is the main lever** if a reader reaches `label_read` ≥ 10/17 on dev
  (at least +3) or ≥ 3/10 on the grid. Next: run that reader through the search
  replay and plan its integration (a dependency change for the application).
- **Marginal** if it gains 1–2 cases on dev: recognition is not the dominant gap.
  Viewpoint and target geometry (street-level capture) come first.
- **No gain**: the stored pixels, not the reader, are the limit for these cases.
- In every case, report `cases_with_distractor_at_threshold_2plus` alongside;
  a reader that reads more labels but also many more repeated distractors needs
  acceptance work before it is useful.

### Results on 402 (2026-11-19)

Same 510 dev and 210 grid images, `--summary-only`. PaddleOCR 2.7 rows are the
O1 baseline and the 2026-11-16 grid run.

Dev capture (17 cases):

| Reader | Threshold | Read | At threshold | At threshold in 2+ | Distractor cases | Repeated distractor cases | Median / P90 s per case |
|---|---:|---:|---:|---:|---:|---:|---|
| PaddleOCR 2.7 | 99 | 7 | 4 | 3 | 4 | 2 | 9.5 / 25.7 |
| PP-OCRv5 | 99 | 8 | 7 | 4 | 9 | 6 | 207 / 351 |
| Florence-2 base | 99 | 8 | 0 | 0 | 0 | 0 | 111 / 210 |
| Florence-2 large | 80 | 9 | 5 | 2 | 4 | 2 | 310 / 544 |

Grid (10 cases, FOV 15):

| Reader | Threshold | Read | At threshold | Distractor cases | Repeated distractor cases | Median / P90 s per case |
|---|---:|---:|---:|---:|---:|---|
| PaddleOCR 2.7 | 99 | 1 | 0 | — | — | — |
| PP-OCRv5 | 99 | 0 | 0 | 2 | 1 | 160 / 211 |
| Florence-2 base | 99 | 3 | 0 | 0 | 0 | 74 / 101 |
| Florence-2 large | 80 | 3 | 0 | 1 | 1 | 252 / 350 |

The grid cases are the dev addresses whose label PaddleOCR 2.7 never read in the
dev capture (`grid_capture --only-unread`); they are not new addresses. Per
address, PaddleOCR 2.7 reads 8/17 across both captures. Florence reads 8–11/17
(base) or 9–12/17 (large); the exact union depends on overlap, which summaries
do not show.

Findings:

- **PP-OCRv5 is no better.** One more dev read, the only grid read lost, and
  three times as many cases with a repeated confident distractor.
- **Florence-2 meets the grid part of the rule (3/10) but not the dev part**
  (+1 base, +2 large). It reads labels on the zoomed FOV 15 views that the
  Paddle readers miss.
- **Florence confidence does not separate right from wrong.** At 99 nothing
  passes. At 80, large is level on dev (2 labels and 2 repeated distractors in
  2+ images) and gives 0 labels against 1 repeated distractor on the grid.
- **Florence is 10–30x slower** than PaddleOCR 2.7 per case on 402 (base and
  large on dev), so it cannot run on every frame within the 120 s budget.

## Decision (2026-11-19)

**Do not integrate a new recognizer now. Keep PaddleOCR 2.7 in the application.**

The grid part of the rule was met by Florence-2, so recognition is part of the
gap. But no reader improves confident answers, and 4–5 of 17 addresses are not
read by any reader in either capture. Two cheap checks come before more work:

1. **Visibility audit (USER, no spend).** For each of the 17 dev addresses, look at
   the stored dev and grid images and count addresses where a person can read the
   door number in at least one image. Share only the count. Near the 9–12 that
   Florence reads: capture is the limit. Clearly higher: detection and cropping
   miss numbers that are visible.
2. **Per-address union (USER, no spend).** Run Florence-2 large on dev and grid
   without `--summary-only`, then count locally the case ids with `label_read`
   true in either run. Share only the count.

Options after those checks, each needing a user decision:

- **Capture:** higher-resolution views or neighbouring panoramas for addresses
  that no reader reads.
- **Verification:** if the expected number is known, check whether it appears
  in the views instead of choosing among all numbers read; distractors then
  matter much less.
- **Targeted second reader:** run Florence only on zoomed crops or unread
  addresses, with an acceptance rule calibrated on its own confidence scale.

`core.ocr_backends`, `--reader` and `--model-dir` stay as offline eval tools.

## Decision rule

Pick the setting with the most `label_at_threshold_2plus`, then `label_read`,
among those that do not raise `cases_with_distractor_at_threshold_2plus` above
the baseline. Reject any setting whose median time per case is more than 3x the
baseline (criterion 4 allows p95 ≤ 120 s per address, including network).

If no setting raises `label_read` by at least 2 cases, OCR parameters are not
the lever on this set. Then the remaining options are a different recognizer
(out of scope here) or a larger dev set to confirm the pattern (N3).

## Step O3 — Apply and verify (agent, then USER)

1. Add `--upscale`, `--det-*` and `--crop-padding` to replay's `--pixel-ocr`
   mode, and run the search replay with the chosen settings. New OCR boxes may
   ask for zoom views that were never captured; treat coverage below 17/17 as
   inconclusive, not as a failure.
2. If the search replay improves correct answers without more wrong ones, add
   the chosen values to `Config` (with `GUIDED_OCR_*` keys, defaults unchanged
   until the larger dev set confirms them) and wire them into the guided path
   only. The sweep's OCR must not change.
3. Commit: `feat(guided): make guided ocr settings configurable`.

## Out of scope

- Changing the application's OCR model or PaddleOCR version (dependency change);
  Step O5 evaluates other readers offline only, in separate environments.
- New Street View capture (zoom FOV); that waits for N3.
- Any change to sweep OCR or to the 5% acceptance gate.
