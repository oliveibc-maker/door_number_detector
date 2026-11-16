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

- A different OCR model or PaddleOCR upgrade (separate plan, dependency change).
- New Street View capture (zoom FOV); that waits for N3.
- Any change to sweep OCR or to the 5% acceptance gate.
