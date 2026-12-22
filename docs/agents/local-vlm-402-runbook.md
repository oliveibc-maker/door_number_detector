# Feasibility runbook: llama-server + Qwen2.5-VL-3B on WSTPPORT402

Last updated: 2026-11-13
Scope: WSTPPORT402 deployment notes, runtime feasibility, and the bounded labeled
pilot. The initial runtime feasibility checks used synthetic images only; the
separate pilot below made real Street View calls. `DETECTION_STRATEGY=sweep` remains
the application default.
Source of decisions: `docs/research/local-vlm-runtime-comparison-2026-11-10.md`.

## Pause decision and handoff (2026-11-13)

**Experiments are paused at the user's request. Do not start another live guided
run, image capture, model download, or deployment as part of this handoff.** The
latest source deployment on 402 is v4. Keep sweep as the application default;
guided is not qualified for routine use. Issues #13 and #14 remain unfinished.

The original guided pilot failed 0/17 versus sweep's 4/17. The subsequent
application-controlled implementation recovered only one of those four known
sweep successes across staged v3/v4 checks. Passing synthetic checks, transport
checks, and unit tests did not establish real-scene localization quality.

The latest evidence is 36 localization calls returning zero usable regions on
the three remaining known-success rows. No crop OCR, crop reading, or targeted
zoom branch was reached in that run. Do not lower the confidence threshold or
increase paid budgets to conceal this failure. The immediate failing interface
is localization; the logs do not establish whether the correct plaques were
visible, why no usable regions were returned, or whether another model would help.

### Work implemented

- `core/guided.py`: retain OCR evidence independently of model-selected actions;
  deduplicate readings by panorama/view/number and retain the strongest reading.
  Explicit legacy action-planner injection remains available for diagnostics.
- `core/controlled.py`: application-owned bounded view queue, strict budgets,
  local padded crops, targeted zooms, nearby panorama moves, retargeting after
  moves, camera-local queue completion, and count-only diagnostics. Multiple
  crops of one view cannot manufacture extra votes for the same number.
- `core/perception.py`: narrow localization and crop-transcription interface,
  label-blind prompts, secured cancellable loopback transport, strict responses,
  and a fixed aspect-preserving 896x896 localization canvas mapped back to source
  coordinates. Crop transcription remains diagnostic, not an acceptance override.
- `core/ocr.py`: crop observations preserve corners instead of applying the
  Street View full-frame corner mask. OCR-supported adjacent suffixes can be
  composed inside a selected crop without inventing characters.
- `core/google_street_view.py`: bounded probes cover opposing directions early;
  cancellation is checked between metadata probes. No automatic full-sweep fallback.
- `core/replay.py`: recorded-observation replay, optional pixel OCR and explicit
  loopback-model evaluation, missing-coverage reporting, private image-file opt-in,
  effective configuration and diagnostic summaries. Replay never fetches missing
  Street View imagery; billed image calls are zero.
- `core/batch.py` and `core/sources/excel.py`: preserve numeric/text label types
  through Excel loading and batch iteration, fixing spurious decimal suffixes
  without stripping punctuation or leading zeros from literal text labels.
- Added regression/security/contract tests; updated `.env.example`, README and
  both English/Portuguese flowcharts. Existing public output schemas, candidate
  acceptance threshold, authentication, and cancellation persistence rules remain.

### Deployment sequence

Source-only archives were transferred to 402 through the existing offline/RDP
workflow. No new runtime/model installation was needed. Archives excluded `.env`,
credentials, imagery, workbooks, result data, Python bytecode and model files.
Local bundles remain under ignored `data/compare/`; they are not committed.

| Bundle | Change and observed validation |
|---|---|
| Initial, `...-20261113.tar.gz` | Controlled search and replay; 57 guided/replay tests passed on 402. Model health initially failed because llama-server was not running; starting it restored loopback connectivity. |
| v2 | Fixed native localization-coordinate mismatch. On 402, the original 640x640 synthetic scene then localized correctly and its model-selected crop read correctly. |
| v3 | Fixed discarded panorama-local views and added safe diagnostics. One historical sweep success was recognized; a separate label-formatting defect falsely marked MATCH as NO. |
| v4 | Fixed Excel/batch label coercion. Offline comparison confirmed that v3 prediction as a true match. v4 was extracted on 402; its 19 batch and 8 source tests passed there. The three remaining known-success rows subsequently all missed. |
| OCR discovery, `door-number-detector-ocr-discovery-20261113.tar.gz` | Source of `feat/ocr-discovery-search` at `1f46f78` (OCR tiles and zooms, agreement acceptance, capture and replay tools; no VLM needed). Built with `git archive` from tracked files only, so it has no `.env`, `data/`, models or bytecode. SHA-256 `f8645371350f6af8e1ff12bb8e89953f33a015b8408f07ff5d96c283d166e203`. Extracted on 402; the 113 tests in the regions, controlled OCR, capture, replay, guided and candidate-selection files passed there. |
| OCR discovery v2, `door-number-detector-ocr-discovery-20261113-v2.tar.gz` | Source at `45c1653`: adds replay `--diagnostics` (count-only) and `--single-view-confidence off` / `GUIDED_SINGLE_VIEW_CONFIDENCE=off`. SHA-256 `98bff2dce997643db66a226a773fcdb6393aa8743d3e9cdf1d6e32fe1afc581d`. Extracted on 402; replay (22) and candidate-selection (23) tests passed. Four N2 diagnostic summaries were returned. |
| OCR discovery v3, `door-number-detector-ocr-discovery-20261113-v3.tar.gz` | Source at `2c1cab4`: adds accepted distinct-camera count histograms and fixes the documented `off_axis` threshold. The first 402 replay exposed a bug: per-case camera count was correct, but the wrong-outcome histogram was empty. |
| OCR discovery v4, `door-number-detector-ocr-discovery-20261113-v4.tar.gz` | Source at `079a57b`: groups camera counts by the scorer's correct/wrong flags. All local checks pass (263 tests). SHA-256 `48e018fbdb3402fe2d56c87e3db1d01f4517c0530ccd271efaefd791328fd762`. Extracted on 402; 23 replay tests passed; corrected histogram returned. |
| OCR discovery v5, `door-number-detector-ocr-discovery-20261113-v5.tar.gz` | Source at `f703ed1`: adds `OCRSettings`, crop padding parameter and the offline `core.ocr_eval` tool (see `docs/agents/ocr-coverage-plan.md`). Defaults unchanged. All local checks pass (273 tests). SHA-256 `bfec999a0e730f59761501ffff3ccc4d7e8b2646646d21305fcbafbe2f5a358b`. Extracted on 402; 17 OCR tests passed; O1 and O2 runs returned. |
| OCR discovery v6, `door-number-detector-ocr-discovery-20261113-v6.tar.gz` | Source at `b72da87`: adds `core.grid_capture` (fixed FOV 15 grid from recorded cameras, `--only-unread`, preview without `--confirm-spend`). All local checks pass (278 tests). SHA-256 `350d2c594b17a7835b752da7b1e17f50a1fd3b98198610198b9655089cce3fc3`. Extracted on 402; 5 grid tests passed; O4 grid captured (EUR 1.344). |
| OCR discovery v7, `door-number-detector-ocr-discovery-20261116-v7.tar.gz` | Source at `ac03e23`: adds the explicit-ID `core.eval_extract` mode. Local integrated-auth SQL is unavailable from Linux. |
| OCR discovery v8, `door-number-detector-ocr-discovery-20261116-v8.tar.gz` | Source at `afe1079`: automatic selection uses 300 bounded range targets, requires an unfiltered leading integer `ID_RUA` index, fetches at most 100 rows per street, and writes disjoint dev/holdout files. All local checks pass (289 tests). SHA-256 `4df4ac98b66f0e2a55adbbf1657f7b1be499c5b9b1534b4ab6c96d5742ce5554`. Not yet extracted on 402. Linux local query was unavailable because Windows integrated-auth credentials are not present. |
| OCR discovery v9, `door-number-detector-ocr-discovery-20261119-v9.tar.gz` | Working tree after `e604da5` (later committed as `de5670a`): adds `--reader ppocrv5|florence2` to `core.ocr_eval` (Step O5). SHA-256 `a7a43cd06dc1a76c68c092785c9386f17e8f276f241797aa95d1a0f4056da3f8`. Extracted on 402; O5 runs done. |
| Address lookup v10, `door-number-detector-address-lookup-20261124-v10.tar.gz` | Working tree after `de5670a`: adds `core.address_points`, `core.lookup_eval`, `core.candidate_eval` and `grid_capture --aim-addresses` (`docs/agents/address-lookup-plan.md`). All local checks pass (323 tests). SHA-256 `474ca3fe0e2610a2a84069d53785430cbf2e392053ca1b6e4634ef0062ace603`. Extracted on 402; R1a and R2 run. Needs `ine-pt-2023.sqlite` in `C:\dnd\data\address\`. |
| Address lookup v11, `door-number-detector-address-lookup-20261124-v11.tar.gz` | Working tree after `de5670a`: v10 plus `lookup_eval` street/postcode/suffix diagnostics and the Windows fix that closes the address file in `grid_capture`. All local checks pass (323 tests). SHA-256 `d9a0a35025c8181342746b0219df64de3eabb575be2ac34507e406e9576bbc83`. |
| Address lookup v12, `door-number-detector-address-lookup-20261124-v12.tar.gz` | Working tree after `de5670a`: v11 plus `scripts/windows/address_plan.bat` (finds the GEO_DB server, runs the extract and lookups, asks before the paid capture). Extracted on 402; aimed capture done; server not found. All local checks pass (323 tests). SHA-256 `fc2bfb454b679c23649139efc7b7b0f25872c6cfed5b7390470799c70635ab1c`. |
| Address lookup v13, `door-number-detector-address-lookup-20261124-v13.tar.gz` | Working tree after `de5670a`: v12 plus a fix for `eval_extract`, which set `cursor.timeout` (pyodbc cursors have no such attribute; the connection already carries the timeout). Its test fakes now reject unknown attributes. Extracted on 402; the extract then stopped with "too few distinct streets" or a type check (reported only as ValueError). All local checks pass (323 tests). SHA-256 `b356f995ccfb837088e01a1d624987d623097926c207b9bd49b32738499c0907`. |
| Address lookup v14, `door-number-detector-address-lookup-20261124-v14.tar.gz` | Working tree after `de5670a`: `eval_extract` draws seek targets from the ID_RUA index statistics histogram (street IDs span 5–8 digits, so uniform targets collapse onto a few streets); falls back to `TABLESAMPLE SYSTEM (2000 ROWS)`, then to streets following found ones and the lowest IDs; accepts `numeric`/`decimal` keys with scale 0; ignores blank base `ID_RUA`; prints its own error messages. Extracted on 402; the extract stopped with OperationalError (likely a 10 s query timeout or a lock wait). All local checks pass (329 tests). SHA-256 `384a4e064700d790ac183b7544410c9c325da7d2649f23b5ce214891dd241334`. |
| Address lookup v15, `door-number-detector-address-lookup-20261124-v15.tar.gz` | Working tree after `de5670a`: `eval_extract` samples streets with one small `TOP (1)` seek per target instead of one batched CROSS APPLY, reads street IDs under READ UNCOMMITTED (restored to READ COMMITTED for the street rows), uses a 30 s query timeout, skips and counts streets whose row query fails, and reports failures as step plus SQLSTATE only. All local checks pass (331 tests). SHA-256 `3c77178c586a9dc036d15480cf105049824b1c5e952f8a3df8b934e31b2e7fcf`. |
| Street reading v16, `door-number-detector-street-20261124-v16.tar.gz` | Working tree after `de5670a`: v15 plus `docs/agents/street-reading-plan.md`, `core.vlm_reader` (Claude and local vision-language readers), `core.panoramas`, `core.geometry`, `core.street_capture`, `core.street_model`, `core.street_eval`, `ocr_eval --reader claude|localvlm --max-regions-per-view 0`, the panorama `date` in camera records, and `anthropic==2.13.0` as a dependency (Windows wheels in the transfer folder `wheelhouse-anthropic`). All local checks pass (392 tests). SHA-256 `eba472f4ad000c1aaa65d36586308780a142d45ebbeb058ea212744d7413ddf4`. |
| Street reading v17, `door-number-detector-street-20261124-v17.tar.gz` | v16 plus `scripts/street_stage1.py` and `scripts/windows/street_stage1.bat` (SDK and key checks, API route check through HTTPS_PROXY, one-image smoke test, then the three `ocr_eval --reader claude` runs), `ocr_eval --workers N` for vision-language readers, and thread-safe reader usage counters. All local checks pass (394 tests). SHA-256 `588fae1bc876315f8cb0cd52424fe324d73baccbf8033e79d4f0273167128ad3`. |
| Street reading v18, `door-number-detector-street-20261125-v18.tar.gz` | v17 with the Anthropic reader replaced by `GeminiReader` on Vertex AI (default `gemini-3.8-flash`, `box_2d` boxes, high media resolution, low thinking), `--reader gemini`, `GOOGLE_CLOUD_PROJECT`/`GOOGLE_CLOUD_LOCATION`/`GOOGLE_APPLICATION_CREDENTIALS` settings, `google-genai==3.6.1` instead of `anthropic` (Windows wheels in the transfer folder `wheelhouse-gemini`), and a Stage 1 script that discovers the available Flash model. All local checks pass (396 tests). SHA-256 `a9220cc29dd9739dafdb1d0c3d354662de379dcfdbde6def0819fddda269d4cb`. |
| Street reading v19, `door-number-detector-street-20261125-v19.tar.gz` | v18 plus the local-first Stage 1: `scripts/street_stage1_local.py` and `scripts/windows/street_stage1_local.bat` (model file and SHA-256 checks, free-memory check, llama-server on `127.0.0.1:8081`, smoke test, hour estimates, dev capture first, restart and resume), `ocr_eval --checkpoint` (count-only progress file), and `LocalVLMReader` asking for Qwen's `bbox_2d` (`[x1, y1, x2, y2]`) with the image before the text and a bounded schema. Rehearsed end to end against a stand-in server with synthetic images; not yet run with the real model. All local checks pass (398 tests). SHA-256 `83dc12aeda57f7eb8ee07083af8080d2d967a71c7c70a0bc91f14650d8c39c4d`. |
| Street reading v20, `door-number-detector-street-20261126-v20.tar.gz` | v19 plus Gemma 4 for the local Stage 1: presets `gemma-4-26b-a4b` and `gemma-4-12b` (1,120 image tokens, batch sizes 2048), `LocalVLMReader` using Gemini's `box_2d` for models named `gemma*` and switching off model thinking, and one results file per model (`street-stage1-local-MODEL.json`). Progress files from a v19 Qwen run are still picked up. Rehearsed against a stand-in server only. All local checks pass (399 tests). SHA-256 `5bfd567898f63b92691f5d50f4bc7f72608c0c014f223ef4d2f8de78aa25ab08`. |
| Street reading v21, `door-number-detector-street-20261130-v21.tar.gz` | v20 plus `scripts/copy_model.py` and `scripts/windows/copy_model.bat`: resumable copy of a model preset to 402 with a SHA-256 check. Rehearsed with simulated drops. On 402 the bundled `copy_model.py` failed with ModuleNotFoundError (the embedded Python does not import from the script's folder); fixed after the bundle and delivered as a single replacement file, SHA-256 `4683d1df81bc1b63e95989927da28b1ce9a83b02281dca14fc5196835248ff7d`. All local checks pass (399 tests). SHA-256 `804e734321104af7266c1ebcf9a5de8edf8324d15a597f283ede69c779b652d4`. |
| Street reading v22, `door-number-detector-street-20261201-v22.tar.gz` | v21 plus the `copy_model.py` fix and Stage 1 through the company AI gateway (`--reader gateway`, `AI_GATEWAY_*` settings, `scripts/street_stage1_gateway.py`, `scripts/windows/street_stage1_gateway.bat`). Rehearsed in isolated mode against a fake gateway only. All local checks pass (406 tests). SHA-256 `b9d94d22ae34a3630527b8fe24c5719452be4bcde583c158f053ff8283962626`. |
| Street reading v23, `door-number-detector-street-20261201-v23.tar.gz` | v22 plus `core.street_transfer` (pack, read, merge), `street_capture --skip-reading`, `scripts/export_stage1.py`, and the gateway reader matched to the working knowledge-base client. Rehearsed against a fake gateway; the reader itself has run for real on the dev capture. All local checks pass (413 tests). SHA-256 `7bfd1b77ed771cd95d5922ea61bd192330ae883c042ec3f3236deab88fec5144`. |
| Street reading v24, `door-number-detector-street-20261202-v24.tar.gz` | v23 plus `street_transfer merge --allow-unread N`, for the one Stage 2 image the gateway refused twice (HTTP 400); it is stored as read with nothing found. All local checks pass (413 tests). SHA-256 `b55833a0416ed0e43cbc6951d1dd6fe1533a7e99fccb362d282af0f066529fdb` (recorded after building; the copy inside the bundle predates it). |
| Street reading v25, `door-number-detector-street-20261202-v25.tar.gz` | Source at `cb9dfb6`: work packages 1 to 5 of `docs/agents/door-sequence-plan.md`. The door-sequence street model replaces the plate-centred one (`core.street_model`; `core.street_eval --registry-rows --holdout`); `core.street_capture --doors` and `--doors-only --manifest`; the gateway door inventory; `core.street_transfer` for both kinds of tile, with a drawn-door check; `scripts/street_step3.py` and `scripts/windows/street_step3.bat`; `scripts/street_simulate.py`. Built with `git archive` from tracked files only, so it has no `.env`, `data/`, models or bytecode. All local checks pass (513 tests); from the extracted bundle in isolated mode the 211 street, geometry, panorama and reader tests passed, and step 3 was rehearsed with synthetic data, a stand-in Street View and a stand-in gateway only. SHA-256 `6360c438d051e1442f3624146c4605ec8ca963ba03127bf66090dc6ed001f912` (recorded after building; the copy inside the bundle predates it). Deploy and run as in the plan's "Steps on 402". |
| Answer coverage v26, `door-number-detector-street-20261222-v26.tar.gz` | Source at `e868d1b` plus the uncommitted `scripts/answer_coverage.py` and its test: everything the street agent needs (`core.street_agent`, `blind_test.py`, the current `eval_extract`) and the script that counts a run's answers by outcome and the panoramas within 45 m of its records. Built with `git archive` from tracked files and the two new files, so it has no `.env`, `data/`, models or bytecode. All local checks pass; from the extracted bundle the 8 tests of the script pass and the script ran in isolated mode on synthetic rows. SHA-256 `33bebdceb6c742fb18fdd92df9b258e7f3d0526edaebd1eb0f259daacbc575b6` (recorded after building). Deploy as in the plan's "Steps on 402". |

## Offline OCR coverage baseline (2026-11-13)

The v5 OCR tests passed on 402 (17 tests). O1 ran on all 510 captured images;
all 17 cases had parseable visible labels. Default OCR read the label in 7/17
cases at any confidence, 4/17 at the 99% threshold, and in 2+ images for 3/17.
Threshold-level distractors occurred in 4 cases, repeated in 2+ images for 2.
Median/P90 OCR time per case: 9.50/25.74 seconds. This matches the earlier
replay `label_in_capture` count of 7/17. See O2 in `ocr-coverage-plan.md` for
the no-spend parameter comparisons; no defaults have changed.

O2 one-knob runs (all 17 cases, 510 images): no setting changed `label_read`
from 7/17. A 1280 detection limit raised labels at 99% from 4 to 6 and labels at
99% in 2+ images from 3 to 4, with repeated distractors unchanged at 2 and median
time 12.7 s per case. 1920 gave the same counts. 3x upscale and unclip ratio 2.0
were worse; lower thresholds and crop padding 0.3 each added one label at 99%.
OCR parameters only change confidence for labels already read; they do not
reach the 10 unread addresses. Full table and next steps are in
`ocr-coverage-plan.md`.

O2g combinations did not beat the 1280 limit alone: limit 1280 + padding 0.3
gave 5 labels at 99% (3 in 2+ images), with repeated distractors in 3 cases;
adding lower thresholds kept 5 labels at 99% but dropped 2+ support to 2, still
with 3 repeated-distractor cases.

O4 on 2026-11-16: the fixed FOV 15 grid captured 210 images for 10 unread cases,
no fetch errors, estimated EUR 1.344. Default OCR read the label in only 1/10
cases at any confidence and in 0/10 at 99%. The added views increase the measured
capture ceiling from 7/17 to 8/17, but produce no threshold-eligible answers.
Next run limit 1280, then limit 1280 plus lower thresholds on the grid (free).
If neither finds more labels, stop OCR parameter tuning. A different recognizer
or neighboring panoramas would need a separate plan; the grid does not establish
human-level illegibility.

Grid follow-up (2026-11-16, free): limit 1280 read 0/10 labels; limit 1280 with
lower thresholds also 0/10. OCR parameter tuning is stopped and production OCR
defaults are unchanged. Next options (larger dev set, different recognizer,
neighbouring panoramas) each need a user decision; see the "Decision" section of
`ocr-coverage-plan.md`.

The actual smoke-test service used `http://127.0.0.1:8080` with the web server kept
out of that port. The corporate HTTPS proxy is for Google requests only; local
model transport deliberately ignores proxy environment variables. A refusal on
loopback is not evidence that the Google proxy must be applied to model traffic.
Keep the qualified model/token settings below; no alternative model was benchmarked.

### Measured 2026-11-13 results

| Run | Revision | Matches | Images | Model calls | Panorama moves | Total metadata calls | Detector time | Estimated image cost |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| First manually confirmed row; later checked as a historical sweep miss | v2 | 0/1 | 5 | 5 | 2 | 9 | 246.3 s | EUR 0.0320 |
| One historical sweep success | v3 | 1/1 after offline label check | 3 | 2 | 0 | 5 | 97.9 s | EUR 0.0192 |
| Three remaining historical sweep successes | v4 | 0/3 | 36 | 36 | 6 | 27 | 1756.5 s | EUR 0.2304 |

These are staged checks across revisions, not a single fixed-version acceptance
experiment or a fresh holdout. Across the four selected historical successes,
recognition was 1/4, versus 4/4 in their historical sweep results. That is a failed
recovery checkpoint, not a population-wide accuracy estimate. No new accepted
wrong number was reported in these checks; abstaining on three successes is not
evidence of adequate recall or general precision.

The three live runs above total 44 image attempts and EUR 0.2816 at the recorded
EUR 0.0064/image estimate, excluding the earlier 17-row pilot and local-only
synthetic calls. Per-address ceilings stayed at 12 images, 16 model attempts,
2 panorama moves and 8 metadata discoveries. Total metadata counts include the
initial camera lookup in addition to discovery calls. No resource ceiling was
shown to be exceeded. The confidence threshold was not intentionally changed;
its effective numeric value was not included in the shared diagnostics, so
record it explicitly before any future paired evaluation.

### What the final diagnostics establish

- All 36 localization results contained zero usable regions. The run therefore
  exercised deterministic views and full-view OCR, not the intended crop/zoom loop.
- Full-view OCR did produce some number observations, but none was accepted.
  The logs do not establish whether any of those readings matched the manual label.
- Summed localization wall times were approximately 1737.5 seconds of the run's
  1756.5 seconds (98.9%). Typical calls were about 39-44 seconds, with two outliers
  of 169.17 and 191.14 seconds. This measures elapsed request time, not pure model
  compute; queueing or other host activity was not diagnosed.
- No crop-reading or two-reader-agreement conclusion can be drawn from that run:
  there were no crop operations. The 896x896 synthetic fix remains a valid
  coordinate correction but did not solve real-scene localization.
- The controller logs post-adapter regions, not raw responses. The raw-output
  versus filtering distinction cannot be reconstructed from these diagnostics.

### Evidence retained and gaps

CSV, metrics and logs stay private on 402 under the separate run roots:

- `C:\dnd\data\guided-smoke-20261113`
- `C:\dnd\data\guided-known-success-v3`
- `C:\dnd\data\guided-remaining-successes-v4`

The source pilot workbook and derived one-/three-row workbooks remain local under
`C:\dnd\`. Do not publish rows, coordinates, street names, keys or raw OCR text.
The original v3 CSV's false MATCH flag was not overwritten; its corrected match
was established by read-only comparison with the one-row source workbook.

The user counted zero PNG/JPG/JPEG files under `C:\dnd\data`. No images from
these failed searches are available for pixel replay there. The development
workspace contains 16 older image files under the checked debug/compare roots;
their contents, relevance and permitted reuse were not assessed in this handoff.
They were not transferred to 402 or used for new inference. Organization/Google
imagery storage and reuse permissions remain unconfirmed. Existing retention is
not itself permission for another use or further caching.

Last full local verification before this documentation-only handoff passed all
AGENTS.md gates: lock check, package build, compileall, Ruff lint/format, mypy,
and 219 unit tests. That is not equivalent to running the full suite on 402.
The implementation and tests remain uncommitted in the development worktree;
no commit, push or release was made. The branch is `prototype/agent-search`, with
base HEAD `ee8469b` (`fix(guided): constrain OCR candidate selection`); this HEAD
alone does not contain the uncommitted redesign. v4 does not contain this later
pause record. The frozen local deployment archive is
`data/compare/door-number-detector-guided-20261113-v4.tar.gz`, SHA-256:

```text
d2c2f939587033c0496348ce5410116fa3958c2b784504449fc29046cae5ccc2
```

### Prerequisites to resume

1. Keep routine strategy on sweep. Pause is a workflow decision, not a verified
   remote shutdown: the model console may still be open on 402. Stop it with
   Ctrl+C when finished; this handoff did not remotely stop processes or alter
   the host's `.env`, Windows services or SQL configuration.
2. Obtain an approved representative local image set and retention policy before
   copying/reusing old imagery or capturing new API images. Do not repeat paid
   batches merely to regenerate missing evidence.
3. Use human-marked plaque regions to test localization independently of crop
   transcription and PaddleOCR. Compare outputs on the same permitted pixels,
   withholding labels from model prompts. Capture raw-vs-filtered region counts
   safely if needed; do not infer a model-quality cause from empty counts alone.
4. Evaluate OCR-box-driven regions/zooms and selective VLM crop reading as a
   proposed alternative, not an implemented fix. Compare through replay/ablations
   before another live deployment. Model comparisons (7B, Qwen3-VL, PaddleOCR-VL)
   remain unperformed and must respect 402 compatibility and resource limits.
5. Before any authorized paid checkpoint, freeze source/runtime/model/projector
   revisions, effective threshold and budgets; predeclare spending and accuracy
   gates. A new held-out cohort, no-building calibration, below-threshold agreement
   acceptance, production service hardening, and representative SQL/host load
   testing are all still outstanding. Do not enable guided by default.

## OCR discovery search: dev capture and replay tuning (2026-11-13)

Work resumed under `docs/agents/discovery-search-plan.md` with the OCR discovery
bundle (no VLM). This section records aggregates only.

### Dev capture (U3)

The dev set is the same 17 manually confirmed rows as the 2026-11-12 pilot, with
`MANUAL_CATEGORY=visible` added. The plan asked for about 80 rows; no approved
extract for more rows or for the holdout exists yet.

| Cases | Image attempts | Images saved | Metadata calls | Fetch errors | OCR errors | No imagery | Estimated cost |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 17 | 513 | 510 | 85 | 0 | 0 | 0 | EUR 3.2832 |

The capture is under `C:\dnd\data\eval\dev-capture` on 402 (about 30 images per
address against a cap of 40).

### Replay tuning (U4, round 1)

All runs used `--perception ocr --allow-image-files --summary-only` on the dev
capture. Defaults: threshold 99, 12 images, tile offsets `0,±25,±50`, pitch 0,
3 regions per view, 2 agreeing views, single-view confidence 99, near-camera 5 m.

| Change from defaults | Correct | Wrong | Accepted | Wrong share | Images p50/p90 | Image attempts |
|---|---:|---:|---:|---:|---:|---:|
| None | 4 | 2 | 6 | 33% | 12/12 | 153 |
| Min agreeing views 3 | 4 | 2 | 6 | 33% | 12/12 | 153 |
| Single-view confidence 100 | 3 | 1 | 4 | 25% | 12/12 | 164 |
| Threshold 100 | 2 | 1 | 3 | 33% | 12/12 | 175 |
| Max regions 2 | 4 | 2 | 6 | 33% | 12/12 | 153 |
| Tile pitches 0,15 | 4 | 1 | 5 | 20% | 12/12 | 155 |
| Max images 15 | 4 | 2 | 6 | 33% | 12/15 | 177 |
| Tile offsets `0,±25` | 3 | 2 | 5 | 40% | 12/12 | 148 |
| Tile offsets `0,±25,±50,±75` (wide) | 4 | 1 | 5 | 20% | 12/12 | 155 |
| Wide + max regions 2 | 4 | 1 | 5 | 20% | 12/12 | 155 |
| Wide + max regions 1 | 4 | 2 | 6 | 33% | 12/12 | 155 |
| Wide + pitches 0,15 | 4 | 1 | 5 | 20% | 12/12 | 155 |
| Wide + single-view 100 | 3 | 1 | 4 | 25% | 12/12 | 164 |
| Wide + single-view 100 + min views 3, 4, 5 or 6 | 2 | 1 | 3 | 33% | 12/12 | 174–175 |
| Min views 3 + single-view 100 (+ threshold 100, + max images 15) | 2 | 1 | 3 | 33% | 12/12 (15/15 with 15 images) | 174–205 |

Two runs are not valid comparisons because they asked for views that were not
captured: near-camera 10 m covered 13/17 cases, and wide offsets with 15 images
covered 16/17.

### Findings

1. **No setting meets the 5% wrong-share gate.** The best results are 4 correct
   and 1 wrong out of 5 accepted (20%), from wide offsets or from adding pitch 15.
   Both add tiles at the end of the queue and change one case. That is too small
   an effect to call a real improvement.
2. **Recall, not the image budget, is the main limit.** In every run, 11–14 of the
   17 addresses abstain and the median address uses all 12 images. Raising the
   budget to 15 changed no answer. We don't yet know whether the correct number
   appears anywhere in the ~30 captured images for the abstaining addresses.
3. **Agreement-only acceptance now works.** OCR confidence is rounded to a whole
  percent, so confidence 100 still allows readings at 99.5% or above. The new
  `single_view_confidence=off` switch removes this exception completely.
  Agreement-only defaults produce 3 correct and 1 wrong, compared with 4 correct
  and 2 wrong at defaults. The extra agreement does not by itself clear the
  remaining wrong result.
4. **Diagnostics identify two different false accepts.** With default settings,
  c0017 is a single-view wrong at a 25° target offset; wide offsets or turning
  single-view acceptance off removes it. c0006 remains in every run: it is read
  at 99%, at the target heading, in one camera about 9 m from the target. In
  agreement-only mode, two views in that same camera support it. It is not
  `off_axis`; it may be a registry error, but it is counted as wrong until
  independently verified.
5. **Recall is limited before search acceptance.** The registry label appears
  in any recorded image/crop OCR for only 7/17 cases and in the search for 5/17.
  Two captured labels are not reached by the bounded search. Ten labels are
  absent from the OCR in all captured frames/crops. This points to capture/OCR
  coverage as the larger recall limit, with search order/budget a smaller one.
6. **Cross-camera support is the next question.** The remaining wrong c0006 has
  support 2 but only 1 distinct camera and a 0° target offset. A heading gate
  would not reject it. Before adding a multi-camera acceptance rule, report the
  accepted distinct-camera count distribution for correct and wrong cases; it
  may reject correct one-camera cases too.
5. **The dev set is too small for the gate.** One wrong answer in 5 accepted is
   20%. To support a wrong share of 5% or less at 95% confidence, we need about
   60 accepted answers with no wrong ones (rule of three). At the observed
   ~30% acceptance rate that is about 200 addresses.
6. **Compared with the sweep on the same 17 rows** (live pilot, 2026-11-12), the
   sweep had 4 correct and 3 wrong with 1,106 images (about 65 per address).
   Guided OCR at defaults had 4 correct and 2 wrong with 153 images (about 9 per
   address), so 86% fewer images for the same recall. This is not a qualified
   comparison: the 17 rows were also used for tuning, the sweep ran live while
   guided ran as a replay, and the sweep's threshold for that pilot was not
   recorded.
7. **Detector time without network is small.** Step N1 replayed wide offsets
   with live PaddleOCR on the stored images (`--pixel-ocr`). It reproduced the
   recorded result exactly (4 correct, 1 wrong, 155 image attempts), so the
   recorded OCR is trustworthy for tuning. Median OCR and search time was
   2.5 s per address on 402. Street View fetch latency is not included, so
   criterion 4 (p95 ≤ 120 s) still needs a live check, but OCR is not the
   bottleneck.

### N2 count-only diagnostics (2026-11-13)

All four replays covered 17/17 and shared only sanitized summaries. Captured OCR
contained the expected label in 7/17 cases; the bounded search encountered it in
5/17. Thus 10 labels were absent from the OCR of every captured frame/crop and 2
more were present in the capture but not reached by the search. Five label reads
were found by search but not accepted or incorrect; one unaccepted label read was
98% at defaults, and two reads (98%, 99%) were unaccepted with single-view off.

| Setting | Correct/wrong | Accepted | Wrong share | Accepted path | Wrong case evidence |
|---|---:|---:|---:|---|---|
| Defaults | 4/2 | 6 | 33% | 4 correct single, 2 wrong single | c0006: support 1, 1 camera, 0°; c0017: support 1, 1 camera, 25° |
| Defaults, single-view off | 3/1 | 4 | 25% | 3 correct agreement, 1 wrong agreement | c0006: support 2, 1 camera, 0° |
| Wide offsets | 4/1 | 5 | 20% | 4 correct single, 1 wrong single | c0006: support 1, 1 camera, 0° |
| Wide offsets, single-view off | 3/1 | 4 | 25% | 3 correct agreement, 1 wrong agreement | c0006: support 2, 1 camera, 0° |

Wide offsets removed c0017 without reducing correct answers. Turning off
single-view acceptance also removes c0017, but removes one correct answer too.
Wrong c0006 survives as two same-camera views at the target heading, so neither a
confidence-100 threshold nor more within-camera agreement solves it. Its mismatch
could be a bad registry label; absent an independent label check, it remains a
wrong answer for the gate. There is no evidence for an off-axis explanation.

The v4 histogram confirms all three correct cases and c0006 have one-camera
support. A multi-camera acceptance gate would reject the same number of correct
and wrong cases, so do not add one. The v3 histogram's empty wrong bucket was a
bug; only the corrected v4 histogram is valid. Ten-of-17 capture misses are an
OCR/capture-coverage ceiling; the two label reads missed by search point to a
smaller search-order/budget gap.

Next, run the free full-capture replay in the discovery plan to see whether
additional recorded views find labels missed by the 12-image search. Do not spend
more Street View calls or run the holdout.

### N2b full-capture replay (2026-11-13)

Wide offsets, single-view acceptance off, and a 40-image budget covered 16/17
cases; a 1° view tolerance gave the identical result. The uncovered case asks for
views the capture never fetched, and it is one of the two "label in capture but
not in search" cases. On the 16 covered cases, the larger budget changed nothing:
3 correct, 1 wrong (c0006), label found by search in 5 cases, the other
capture-only label still not reached. Images rose from p50/p90 12/12 to 18/33.

Conclusion: the image budget and search order are not the lever on this set.
In 9–10 of 17 addresses, PaddleOCR never reads the label in any of the ~30
captured frames and crops. OCR/capture coverage is the main limit. Stop search
tuning; keep the 12-image budget.

Decision: don't freeze settings, don't change defaults, and don't run the U5
holdout. Next steps are in the "Status after N2 diagnostics" section of
`docs/agents/discovery-search-plan.md`.

## Results (measured 2026-11-11 on WSTPPORT402)

Runtime feasibility **passed**; guided detection **failed the pilot**:

- llama.cpp b12110 `llama-server.exe` (win-cpu-x64) runs on Server 2019, CPU-only;
  model `Qwen2.5-VL-3B-Instruct-Q4_K_M.gguf` + `mmproj-...-Q8_0.gguf` load fine.
- Initial contract-only test: 3/3 synthetic requests returned parseable closed
  actions (`{"type":"candidate","observation_ids":["o1"]}`) when the mocked OCR
  context already contained the number. This did not establish reliable visual
  candidate selection. Prompt defects found during the test: the model used an
  `"action"` key instead of `"type"` and emitted pixel instead of normalized boxes.
- Cold latency per planner call: ~24–28 s (prompt eval ~29–32 ms/token ≈ 33 tok/s;
  generation ~10.5 tok/s). Prompt caching makes identical repeats ~1.3 s, but the
  planner varies history, so assume cold-call cost per step.
- Disconnect cancels compute: Ctrl+C on curl produced `srv stop: cancel task` in the
  server log and the single slot released within ~2–3 s; follow-up requests ran
  normally. Direct loopback, no proxy — as required.
- With `-np 1`, a cancelled or slow request briefly holds the slot and queues the
  next one (observed as occasional multi-minute curl wall times). Bounded in the app
  by one-job-at-a-time plus `LOCAL_VLM_TIMEOUT_SECONDS=300`.
- Memory: `llama-server.exe` working set ~2.6 GB (2 709 680 K) with model loaded and
  after inference, inside the target ~4 GB envelope. SQL co-residency was not tested.
- The steps below are kept for re-runs (e.g. after a model or build change).

## 2026-11-12 deployment and pilot record

### Offline Windows deployment

- WSTPPORT402 has Windows Server 2019, 32 GB RAM, 8 logical CPUs, and no visible
  GPU. Its account policy blocks the standard Python installer (error
  `0x80070659`); Python 3.11.9 was instead unpacked from the embeddable distribution
  under `%USERPROFILE%\py311`.
- Direct access to PyPI, GitHub, and Hugging Face timed out. The source, Python
  wheels, model files, and PaddleOCR model cache were transferred from the dev box.
  Git is not installed on 402, so source was delivered as a zip.
- The embeddable Python's `python311._pth` was configured with `import site` and
  `C:\dnd\repo\src`. Dependencies were installed offline from the transferred
  wheelhouse. PaddleOCR's English detection, recognition, and angle-classifier
  models are cached under `%USERPROFILE%\.paddleocr`.
- 402 has no direct internet route. The provided proxy `10.220.3.113:8080` returned
  HTTP 400 for a keyless Street View metadata request, confirming that the request
  reached Google. The app uses `HTTPS_PROXY=http://10.220.3.113:8080` for Street
  View. The VLM request is direct loopback; `LocalHTTPPlanner` disables environment
  proxy use.
- The CLI must run with current directory `C:\dnd\repo` so dotenv loads
  `C:\dnd\repo\.env`. Running it from the user profile skipped that file and
  selected the default SQL Server source, which failed for missing `FILTER_VALUE`.
- Do not paste `.env`, API keys, workbook rows, CSV rows, raw OCR text, or coordinates
  into chat. Pilot workbooks and results remain local under `C:\dnd\`.

### Labeled pilot comparison

Both strategies were run against the same 17-row workbook of manually confirmed
visible-number examples. This was an exploratory pilot, not an acceptance test.

| Metric | Sweep | Guided (Qwen2.5-VL-3B) |
|---|---:|---:|
| Manual-label matches | 4/17 (23.5%) | 0/17 (0.0%) |
| Confident model/OCR results | 7/17 | 0/17 |
| Street View image calls | 1,106 | 118 |
| Estimated image cost | EUR 7.0784 | EUR 0.7552 |
| Total detector time | 13m 54s | 35m 12s |
| Runtime errors | 0 | 0 |

The guided run reduced image calls by about 89% and estimated cost by about 89%,
but produced no correct matches and is not suitable for use. Its stop reasons were
10 `duplicate_view`, 4 `search_complete`, 2 `image_budget_exhausted`, and 1
`image_unavailable`; there were no `candidate_found` stops. The aggregate log showed
OCR number candidates on some views, but the model continued to choose view changes
or stops instead of selecting them. Many other views had zero OCR candidate
observations. The one-row run after schema updates also reached eleven unique views,
then stopped on a duplicate; it did not recognize the expected label.

No additional full-batch guided runs should be made unless the local diagnostics
below support a specific change. Keep sweep as the default. Do not treat the lower
guided cost as a win when its match rate is zero.

### Guided debugging findings

The following defects were found and corrected in the local, not-yet-released
guided implementation while diagnosing the pilot:

- The model used `action` instead of the parser's required `type`, and emitted
  pixel boxes instead of normalized `[x, y, width, height]` values. Prompt examples
  were made explicit and llama.cpp JSON-schema constrained output was added.
- A copy/paste defect duplicated the `try_location` schema and omitted a uniqueness
  assertion in the test. The regression test now verifies unique action types.
- The schema initially allowed `candidate` for any OCR text, including watermarks.
  It now offers that action only when OCR produced a number candidate, and the
  parser requires selected IDs to include number-candidate evidence.
- `inspect_region` requires a strictly narrower FOV; `try_location` cannot widen
  the current FOV. These limits are now encoded in the request schema based on the
  current FOV.
- Candidate IDs are supplied dynamically; the model is told to copy exact IDs.
  A synthetic test on the earlier prompt returned `stop` despite an obvious
  synthetic `62` and matching OCR candidate. The prompt was subsequently strengthened
  to explicitly request a candidate when it visually matches; this wording has not
  yet passed the target-machine synthetic diagnostic.
- Exact previously tried heading/pitch/FOV tuples are sent in planner history, but
  the model still sometimes requests a duplicate. The application rejects it
  without fetching another image and returns `duplicate_view`.
- Safe logs report action type, OCR observation count, candidate count, and tried
  view count without logging OCR text or location coordinates.

Current primary diagnosis: the 3B model's action policy is not reliably using
available OCR evidence, and OCR itself returns no number candidates on many views.
The two causes are separable with the synthetic diagnostic script. If this work is
resumed, first consider decoupling OCR candidate collection from model action
selection, while retaining the existing candidate selector and confidence
threshold; do not auto-accept raw OCR output. Verify the policy against synthetic
fixtures before any more Street View calls.

### No-Street-View candidate diagnostic

`scripts/diagnose_guided_candidate.py` sends the production planner a synthetic
facade image and a matching OCR candidate. It uses no Street View or database
calls. Run from the repository root:

```cmd
%USERPROFILE%\py311\python.exe scripts\diagnose_guided_candidate.py
```

`PASS` means the model chose the OCR-supported candidate. `FAIL` reports only the
returned action type. The observed run with the previous prompt returned `stop`,
which failed this check. Do not resume a full guided pilot until this diagnostic
passes and the one-row smoke test demonstrates a valid candidate outcome.

## Validation status

### Application-controlled redesign (2026-11-13)

Configured guided runs now use an application-owned queue and narrow local
perception (`locate_regions` and `read_crop`), not model-selected actions. The old
`diagnose_guided_candidate.py` probe above remains a historical action-planner
diagnostic; it is not an acceptance test for the redesign. Explicit planner
injection remains supported for legacy diagnostics and tests.

Use the offline replay command documented in README before any additional paid
pilot. Recorded replay is network-free by default. Pixel OCR and loopback model
evaluation are explicit flags; use approved image files only after resolving
storage/cropping/retention permissions. Replay gaps are reported, never filled by
live requests. Keep manual labels outside model prompts and freeze the confidence
threshold and budgets when comparing versions.

Synthetic perception was tested on 402 on 2026-11-13: crop transcription returned
`62`, but localization of the 640x640 synthetic scene returned pixel coordinates
matching a 896x896 internal canvas. Sending the same scene at 896x896 localized
the plaque correctly. The adapter now explicitly letterboxes localization inputs
to 896x896 and removes padding when mapping boxes back to the source. Keep
`--image-min-tokens 1024 --image-max-tokens 1280`. Offline tests cover the captured
box, landscape/portrait padding, and automatic source-crop OCR. The updated adapter
passed the original 640x640 synthetic localization and automatic-crop reading test
on 402 after v2 was transferred. This did not predict real-scene performance.

The redesigned controller has had the staged live checks recorded above, but not
a complete fixed-version 17-row comparison or a fresh holdout.
OCR/model agreement does not enable below-threshold acceptance. No-building stops
remain disabled. Keep sweep as default; do not infer accuracy gains from CI.
Before production, measure the combined application/OCR/model peak memory and
typical SQL workload, verify cancellation again after model/runtime changes, and
use a model port distinct from the web server (for example 8081 versus 8080).
The original commands and pilot measurements below retain their historical port.

### First redesigned live smoke test (2026-11-13)

The first manually labelled workbook row, not verified as a prior sweep success,
returned no accepted prediction: 0/1 matches, 5 images, 5 model calls, 2 panorama
moves, 9 total metadata calls, 246.3 seconds, and EUR 0.032 estimated image cost.
The stop reason was `search_complete`; the best OCR reading was year-like at 79%
and was correctly rejected by the unchanged confidence policy. There were no
reported operational errors. Nine metadata calls comprise the initial lookup plus
the eight-discovery ceiling, not a discovery-budget overrun.

Offline reproduction found that moving panoramas could skip queued views on the
previous camera. The controller now finishes pending camera-local views before
moving, including neighbor fallback views; close-camera starts use two opposed
wide views. Regression tests cover a candidate visible only in an abandoned view.
This establishes a scheduling defect, not the cause of the particular live miss.
Count-only view/localization/crop diagnostics have been added to distinguish
perception failures without logging private text or coordinates. Verify the
historical sweep result for this row before another paid comparison; do not lower
the confidence threshold or start the full cohort based on this smoke test.

### Known-sweep-success smoke test with v3 (2026-11-13)

A row selected by matching historical sweep predictions to manual labels produced
a found result at 100% OCR confidence: `candidate_found`, 3 images, 2 model calls,
0 panorama moves, 5 metadata calls, 97.9 seconds, and EUR 0.0192 estimated cost.
The batch incorrectly marked the prediction wrong because numeric label `275`
became `275.0` while iterating a pandas row containing float coordinates. This is
an evaluation false negative, not evidence that the detected number differed.

Excel labels are now explicitly read as text and batch iteration preserves column
types. Regression tests exercise actual Excel round trips and protect leading-zero
and literal dotted text labels. Do not remove decimal suffixes from arbitrary
label strings or change the confidence threshold. The existing result can be
checked against the one-row source workbook offline; a paid rerun is unnecessary
for this comparison defect. One recognized known-success address does not qualify
the full cohort, model accuracy, image savings, or production performance.

| Check | Result |
|---|---|
| Runtime and VLM load on Server 2019, CPU-only | Pass |
| Planner returns parseable, schema-constrained JSON | Pass |
| Planner selects useful OCR evidence on labeled Street View data | Fail: 0/17 matches |
| Client disconnect cancels direct-loopback inference | Pass |
| Model working set within ~4 GB target | Pass: ~2.6 GB measured |
| Memory under representative SQL workload | Not tested |
| Latency | Measured: ~24–45 s typical, occasional longer calls |

## Prerequisites

- RDP access to WSTPPORT402. Admin rights are not available to the pilot account;
  use the Python 3.11 embeddable distribution under the user profile.
- ~6 GB free disk for the runtime and model files.
- Direct access from 402 to PyPI, GitHub, and Hugging Face is blocked. Download
  packages and model files on an approved connected machine and transfer them via
  RDP. Street View requests from 402 use the approved HTTP proxy.
- Do not run this on WSTPPORT401 (source DB host) — 402 only.

## Step 1 — Download llama.cpp (Windows CPU build)

Binaries are published on per-build tags, not the version page (v0.9.0 points to
build `b12110`). Download on an approved connected machine and transfer the file
to 402 via RDP; direct download from 402 times out.

1. Download **Windows x64 (CPU)**:
   <https://github.com/ggml-org/llama.cpp/releases/download/b12110/llama-b12110-bin-win-cpu-x64.zip>
   Do **not** take the CUDA/Vulkan/ROCm/OpenVINO/SYCL variants — 402 has no GPU
   and those builds need extra driver DLLs.
2. Extract the **whole zip** to `C:\llama\` — `llama-server.exe` needs the bundled
   DLLs beside it. (`tar -xf C:\llama.zip -C C:\llama` works on Server 2019.)
3. Sanity check in `cmd`:
   ```cmd
   C:\llama\llama-server.exe --version
   ```

## Step 2 — Download the model (Qwen2.5-VL-3B-Instruct GGUF)

Two files are needed: the model and its multimodal projector (`mmproj`).

1. On an approved connected machine, open
  <https://huggingface.co/ggml-org/Qwen2.5-VL-3B-Instruct-GGUF/tree/main> and
  download:
  - `Qwen2.5-VL-3B-Instruct-Q4_K_M.gguf` (~1.93 GB)
  - `mmproj-Qwen2.5-VL-3B-Instruct-Q8_0.gguf` (~845 MB)
2. Transfer both files to `C:\llama\models\` on 402 via RDP.

## Step 3 — Start the server (single-model mode, loopback only)

From `cmd` (adjust filenames to what you downloaded):

```cmd
C:\llama\llama-server.exe ^
  -m C:\llama\models\Qwen2.5-VL-3B-Instruct-Q4_K_M.gguf ^
  --mmproj C:\llama\models\mmproj-Qwen2.5-VL-3B-Instruct-Q8_0.gguf ^
  --host 127.0.0.1 --port 8080 ^
  -c 8192 -np 1 --threads 8 ^
  --cache-type-k q8_0 --cache-type-v q8_0 ^
  --no-mmproj-offload --no-webui ^
  --image-min-tokens 1024 --image-max-tokens 1280
```

Notes:

- `--host 127.0.0.1` is required — the app refuses non-loopback endpoints, and the
  server must never be reachable off-host.
- `-np 1` keeps a single inference slot; the guided strategy is one job at a time.
- `q8_0` KV cache halves context memory with negligible quality loss.
- `--no-mmproj-offload` keeps the projector on CPU (there is no GPU anyway).
- Qwen-VL logs a warning that grounding tasks need at least 1024 image tokens;
  configure that minimum explicitly.
- `--image-max-tokens 1280` caps prompt size for 640×640 Street View crops; raise
  only if reads are starved of resolution.
- First load takes minutes; wait for the "server is listening" log line.

## Step 4 — Validation and diagnostics

Use `curl.exe` (ships with Windows). The current candidate-selection probe is
`scripts/diagnose_guided_candidate.py`; it talks only to the loopback model server.

### 4a. Health and memory baseline

```cmd
curl http://127.0.0.1:8080/health
```

Expected health response: `{"status":"ok"}`. Measured `llama-server.exe` working
set with the model loaded was about 2.6 GB (2 709 680 K).

### 4b. Street View proxy

402 has no direct internet route. Verify access through the approved proxy:

```cmd
curl.exe -s -o NUL -w "%{http_code}\n" --max-time 20 --proxy http://10.220.3.113:8080 https://maps.googleapis.com/maps/api/streetview/metadata
```

Observed keyless response: HTTP 400, confirming proxy connectivity. The app must
have `HTTPS_PROXY=http://10.220.3.113:8080` in its `.env`.

### 4c. Synthetic planner check

Use the production planner and schema with a synthetic facade and a matching OCR
candidate; this makes no Google API calls:

```cmd
%USERPROFILE%\py311\python.exe scripts\diagnose_guided_candidate.py
```

The observed run with the earlier prompt returned `stop` despite the synthetic
visual and OCR evidence. The script reported `FAIL`; the prompt was then updated to
explicitly direct selection of a visually confirmed candidate, but that wording
has not yet been rerun on 402.

### 4d. Disconnect cancels compute

Observed: pressing `Ctrl+C` on a direct loopback curl request caused the server to
log `srv stop: cancel task`, released the slot in about 2–3 seconds, and allowed a
follow-up request. Do not put an HTTP proxy between the app and llama-server.

### 4e. Memory under SQL co-residency

The model process used about 2.6 GB RSS after inference. A representative SQL
workload was **not** run concurrently, so memory safety under SQL growth remains
unverified. SQL Server's configured max memory is about 28.5 GB; involve the DBA
only if a future approved co-residency test shows memory pressure.

## Step 5 — App configuration used for the pilot

The app ran from `C:\dnd\repo` on 402. The `.env` file is local-only and must not
be committed or shared because it contains the Google API key. Relevant settings:

```
GOOGLE_API_KEY=<stored locally; do not copy into logs or chat>
HTTPS_PROXY=http://10.220.3.113:8080
SOURCE=excel
INPUT_EXCEL=C:\dnd\guided_eval_manual_confirmed_20261110.xlsx
APP_DATA_DIR=C:\dnd\data\guided
DETECTION_STRATEGY=guided
LOCAL_VLM_CHAT_URL=http://127.0.0.1:8080/v1/chat/completions
LOCAL_VLM_MODEL=qwen2.5-vl-3b
LOCAL_VLM_TIMEOUT_SECONDS=300
```

For routine use, restore `DETECTION_STRATEGY=sweep`. The guided pilot had 0/17
matches and did not meet acceptance; do not enable guided by default. Keep the
completed sweep and guided CSV/metrics under their separate `APP_DATA_DIR` paths.

## Step 6 — Service hardening (not performed)

- If the pilot is reconsidered and approved, register as a Windows service with NSSM (`nssm install llamavlm
  C:\llama\llama-server.exe <args>`) or a scheduled task at startup, so the model
  survives logoff. A desktop session is not an acceptable home for it.
- Bind stays `127.0.0.1`; no firewall exception is needed or wanted.
- Model files live under `C:\llama\models\`; they are not secrets but keep them out
  of any synced/shared folder.

## Rollback

Stop the service/process and delete `C:\llama\`. Nothing else on 402 is touched.
