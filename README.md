# Door Number Detector

Automatic door number detection from geographic coordinates using Google Street View images and PaddleOCR.

## What it does

- Fetches Street View panoramas from the Google Street View Static API for each coordinate (latitude/longitude)
- Runs PaddleOCR to extract and validate the most likely door number from each image
- Supports two data sources: **SQL Server** (live query) or **Excel file** (batch upload)
- Provides a web interface and a CLI entry point
- Stores detection results in a SQLite database and writes a CSV + metrics JSON per run

---

## Requirements

### System requirements

- Python **3.11** (the version selected and tested for the Linux container)
- SQL Server ODBC driver (only needed for SQL Server source mode outside Docker)

### Python dependencies

Runtime dependencies are declared in `pyproject.toml` and pinned in `uv.lock`; `requirements.txt` is generated for pip-based installs. PaddleOCR downloads its models on first startup. SQL Server mode also requires the Microsoft SQL Server ODBC driver; the Docker image installs it. The Google Gen AI SDK is a dependency for the offline evaluation reader only; the detection path does not call it.

---

## Setup

### Step 1: Install uv

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) as a standalone tool (not inside the project environment).

### Step 2: Create the virtual environment and install dependencies

~~~bash
uv sync --locked
~~~

This creates `.venv` with Python 3.11 (downloaded by uv if needed) and installs the locked dependencies. Run project commands through `uv run`, or activate `.venv` first.

### Step 3: Configure the environment

~~~bash
cp .env.example .env
~~~

Edit `.env` and fill in at minimum:

~~~env
# Required
GOOGLE_API_KEY=your_actual_google_api_key_here
WEB_USERNAME=your_username
WEB_PASSWORD=a_long_random_password

# Web server behaviour: "True" = background (hidden window), "False" = foreground
RUN_IN_BACKGROUND=False

# Optional — SQL Server source
SRC_DB_SERVER=...
SRC_DB_DATABASE=GEO_DB
SRC_DB_TRUSTED=True
~~~

Guided detection is experimental and remains opt-in. `DETECTION_STRATEGY=sweep` is the default. **Live guided experiments are paused as of 2026-11-13 after a failed accuracy checkpoint.** The original model-directed pilot matched 0/17 manually labelled examples versus sweep's 4/17. Across staged v3/v4 checks, the application-controlled redesign recovered only 1/4 of those historical sweep successes. On the other three, all 36 localization calls returned zero usable regions; no crop or targeted zoom was reached. The full fixed-version cohort and a fresh holdout have not been evaluated. Do not treat passing tests or lower image use as evidence of adequate detection. See the [pause record and handoff](docs/agents/local-vlm-402-runbook.md#pause-decision-and-handoff-2026-11-13) for implementation, deployments, measured costs/timing, evidence gaps and prerequisites to resume. The setup instructions below are reference material, not a recommendation to restart paid tests.

Guided mode now defaults to `GUIDED_PERCEPTION=ocr` and does not require a model service. This OCR-driven search is also experimental and has not been evaluated on a new live cohort; the pause on paid tests remains in force. `DETECTION_STRATEGY=sweep` remains the application default. To use the previous local vision path explicitly, set `GUIDED_PERCEPTION=vlm`, `LOCAL_VLM_CHAT_URL`, and `LOCAL_VLM_MODEL`. Use a separate port from the web server, for example `http://127.0.0.1:8081/v1/chat/completions`. The service URL must be an HTTP loopback OpenAI-compatible chat-completions endpoint; hosted endpoints and redirects are rejected, and proxy environment settings are not used for model requests.

OCR mode aims a small set of FOV 30 tiles toward the building front, using both sides of the street when the camera is close to the address point. PaddleOCR text boxes select up to three local padded crops and targeted zoom views; the VLM is not on this path. Crop OCR preserves plaque corners rather than applying the full-frame watermark mask. Candidate support is counted across distinct views: two agreeing views are required, except a clean single-view reading at `GUIDED_SINGLE_VIEW_CONFIDENCE` (default 99; `off` requires agreement). Confidence is rounded to a whole percent, so 100 still accepts single readings at 99.5% or above. `GUIDED_MIN_AGREEING_VIEWS` defaults to 2. Each camera's queued views are processed before moving away, and every panorama move recomputes the target heading. Duplicate views are skipped. All work remains within the image and metadata budgets; the full sweep is never invoked automatically.

Guided diagnostics log per-view OCR/number observation counts, OCR region counts, and crop OCR counts. VLM mode additionally logs model timing and crop-reader agreement. These diagnostics omit OCR/model text, images, and location coordinates. Use offline replay with approved, retained imagery before authorizing any live test.

The default per-address ceilings remain 12 image attempts, 16 model attempts (VLM mode only), 2 panorama moves, and 8 nearby-panorama metadata requests. The default close-camera threshold is 5 m. Override these values with `GUIDED_*`. Failed requests count toward their ceilings. No total address deadline is imposed. Cancellation closes the local HTTP request in VLM mode; backend cancellation still depends on the runtime. Errors retain controlled failure outcomes rather than triggering paid fallback.

Sweep continues to use `CandidateSelector` and `CONFIDENCE_THRESHOLD`. OCR-guided mode uses a separate agreement selector with the same confidence threshold; multiple crops of the same view cannot create extra votes. The VLM path retains its existing acceptance policy, and VLM-only text is never a found result. Terminal no-building stops remain disabled.

In VLM mode, the adapter letterboxes the source onto a fixed 896x896 canvas, preserving aspect ratio, and requests pixel `[left, top, right, bottom]` boxes. It removes padding and maps boxes back to normalized source coordinates before cropping or aiming. Padding-only boxes are ignored; partial boxes are clipped to image content. This addresses the observed Qwen2.5-VL/llama.cpp resize mismatch. Keep the qualified runtime settings `--image-min-tokens 1024 --image-max-tokens 1280`; another model, runtime, or token configuration must pass a known-box localization test before use. Crop transcription keeps its original input dimensions.

ODBC Driver 18 encrypts connections and rejects self-signed server certificates. Prefer installing the issuing CA; for an internal server you trust, set `SRC_DB_TRUST_SERVER_CERTIFICATE=True` (optionally `SRC_DB_ENCRYPT=True|False`). Both are unset by default, which keeps the driver defaults.

Get a Google Street View API key from: https://developers.google.com/maps/documentation/streetview/get-api-key

---

## Running the application

### Option A: Windows — local development

Double-click:

~~~
scripts/windows/start.bat   — starts the web server
scripts/windows/stop.bat    — stops the web server
~~~

Or run from CMD:

~~~
.\scripts\windows\start.bat   — starts the web server
.\scripts\windows\stop.bat    — stops the web server
~~~


`RUN_IN_BACKGROUND` in `.env` controls the launcher mode:
- `False` → runs in the current window (logs visible)
- `True` → runs hidden on Windows or in the background on Linux, WSL, and macOS; logs go to `server.log` / `server_error.log`; PID saved to `server.pid`

Then open **http://127.0.0.1:8080** in your browser.
The browser will prompt for the configured web credentials. The application only binds to loopback. For remote access, terminate HTTPS at a reverse proxy on the same host and have it forward to `127.0.0.1:8080`. Uploads are limited to 25 MiB by default; adjust `MAX_UPLOAD_BYTES` if your spreadsheets require more space.
All POST requests require the `X-CSRF-Token` header. Browser requests use the token embedded in the page; authenticated API clients can fetch it from `GET /api/csrf` and must send it with each POST.

### Option B: Linux, WSL, and macOS

From the repository root, run:

~~~sh
./scripts/unix/start.sh
~~~

Use `./scripts/unix/stop.sh` to stop a background server. The scripts use the project `.venv` and `.env`.

Then open **http://127.0.0.1:8080** in your browser.

### Option C: Run the web server manually

~~~bash
uv run door-number-detector-web
~~~

Then open **http://127.0.0.1:8080** in your browser.

### Option D: Run in Docker on Linux

Create `.env` as described above, then run:

~~~bash
docker compose up --build -d
docker compose ps
docker compose logs -f door-number-detector
~~~

Compose uses Linux host networking so the app remains bound to `127.0.0.1`; configure a same-host HTTPS reverse proxy to reach it remotely. SQLite, outputs, uploads, and the PaddleOCR model cache use the persistent `door_detector_data` volume. SQL Server authentication uses `SRC_DB_TRUSTED=False` and the configured SQL credentials in `.env`. Run one instance only: job coordination is process-local and SQLite is not configured for multi-instance access.

### Option E: Run the CLI directly

Set `SOURCE`, `FILTER_BY`, and `FILTER_VALUE` in `.env` for SQL Server, or set `SOURCE=excel` and `INPUT_EXCEL` for Excel, then:

~~~bash
uv run door-number-detector
~~~

Supported sources:
- `SOURCE=sqlserver` — queries SQL Server by `localidade`, `freguesia`, `concelho`, or `rua`
- `SOURCE=excel` — processes an Excel file with columns `NOME_COMPLETO_PORTA`, `LATITUDE`, `LONGITUDE`

Excel door-number labels are read as text, and batch iteration preserves column types. A numeric cell containing `275` must not become `275.0` merely because its row contains floating-point coordinates. Text labels retain leading zeros and literal punctuation; the comparison does not silently equate an explicit text label `275.0` with `275`. Keep lettered labels as text in the source workbook.

To resume an interrupted CLI run, set `RESUME_CSV` to the previous output CSV. Its rows are copied into the new CSV and source rows with the same coordinates are skipped. Resume compares latitude/longitude only, so it is suitable for this POC but not a durable source-row identity. The web interface always starts a fresh run.

The CLI writes CSV and metrics files under `APP_DATA_DIR/outputs`. Web uploads are temporary and removed after the batch ends; completed CSV/metrics and the SQLite database (`APP_DATA_DIR/door_detector.db` unless `DATABASE_PATH` is set) are retained.

---

## Output

Each run writes two files under `APP_DATA_DIR/outputs`:

| File | Description |
|---|---|
| `predictions_<filter>_<timestamp>.csv` | Per-row results (`;` separated, UTF-8 BOM) |
| `predictions_<filter>_<timestamp>.metrics.json` | Aggregated performance and cost metrics |

### CSV columns

| Column | Description |
|---|---|
| `LATITUDE` | Input latitude |
| `LONGITUDE` | Input longitude |
| `NOME_COMPLETO_PORTA` | Expected door number from source |
| `PREDICTION` | Detected door number (empty if not found) |
| `CONFIDENCE` | OCR confidence (%) |
| `PREDICTION_FOUND` | `YES` / `NO` / `NO_IMAGERY` |
| `MATCH` | `YES` if the prediction matches the expected value, otherwise `NO` |
| `OBSERVATION` | Empty when found; otherwise explains low confidence, missing imagery, unavailable images, or detection failure |

A detection cancelled mid-run writes no CSV row and no database row, so resume picks that coordinate up again. Its Street View calls still count in the metrics.

### SQLite results

Every finished detection is saved to the `door_detection_results` table. `status` is `success` when a door number was found and `error` otherwise. For non-found rows, `error_message` holds the same fixed reason as the CSV `OBSERVATION`; internal error details stay in the log only.

### Single-coordinate analysis (`POST /api/analyze`)

Form fields: `latitude`, `longitude`, and optional `heading` (0–359) and `pitch`. Leave `heading` blank to aim the camera at the target coordinate; a supplied heading is used as given. The JSON response keeps its existing fields and adds `outcome` (`found`, `low_confidence`, `no_imagery`, `image_unavailable`, `cancelled` or `failed`) plus `image_calls` and `metadata_calls`, the Street View requests made for that detection.

### Offline CSV viewer

To inspect an existing CSV without starting the server, open `src/door_number_detector/web/templates/results_viewer.html` directly in a browser and select or drop the CSV file. This standalone viewer reads the selected file locally; it does not submit data to the application.

---

## Offline guided replay

Capture fixtures only after confirming image retention permission and an explicit spend cap. The capture command's default is a no-network preview; `--confirm-spend` is required before it creates a Google client or requests imagery. Keep the output outside the repository. Example preview:

~~~cmd
%USERPROFILE%\py311\python.exe -m door_number_detector.core.capture C:\dnd\eval\dev.xlsx --output C:\dnd\data\eval\dev-capture --max-addresses 80
~~~

The preview reports the selected row count and maximum image cost. To actually capture, the operator must add `--confirm-spend` after reviewing that cap. Capture writes a version-1 manifest, each source image, OCR observations, detected regions and OCR from padded crops. It resumes existing case IDs and reports counts only. Capture and real-image replay are never run by tests.

Run the application-controlled search without a Google key, database, model, or network access using a local version-1 JSON manifest:

~~~sh
PYTHONPATH=src uv run --locked --no-sync python -m door_number_detector.core.replay data/compare/replay.json --confidence-threshold 99
~~~

For an approved captured set, run the OCR-driven policy locally and share only aggregate metrics:

~~~cmd
%USERPROFILE%\py311\python.exe -m door_number_detector.core.replay C:\dnd\data\eval\dev-capture\manifest.json --allow-image-files --perception ocr --summary-only
~~~

Minimal synthetic manifest (coordinates below are synthetic):

~~~json
{
	"version": 1,
	"cases": [{
		"id": "synthetic_62",
		"category": "visible",
		"label": "62",
		"camera": {"latitude": 0, "longitude": 0},
		"heading": 90,
		"frames": [{
			"heading": 90,
			"ocr": [{"text": "62", "confidence": 0.99, "box": [0.2, 0.2, 0.3, 0.3]}]
		}]
	}]
}
~~~

- Frames identify `heading`, optional `pitch` (default 0), `fov` (default 90), optional `camera`, and recorded `ocr`. Synthetic images default to 100x100; set `size` explicitly when needed. Cameras may carry `pano_id`; supply explicit `neighbors` (including an empty list) for metadata replay. Case-level `target_latitude`, `target_longitude`, and `alternative_heading` exercise close-camera geometry.
- When localization is needed, supply `regions`: normalized `[left, top, width, height]` boxes. Each `crops` entry supplies the actual padded normalized `box`, recorded `ocr`, and `transcription` (string or null). The app pads each region by 10% per side and rounds outward to pixels. OCR confidence is 0 to 1. OCR boxes are relative to the frame or crop being read. Recorded crop pixels must be unambiguous.
- Categories are `visible`, `registry`, `uncertain`, `no_number_visible`, and `no_building`. `visible` requires a manually confirmed visual label; `registry` is scored against the registry after search. In both cases the label is withheld from search, region proposal, and acceptance. Registry disagreements require review because the source label may itself be wrong. Uncertain and no-number-visible cases are not counted as known-number misses; accepted results on labelled no-building cases are reported separately.
- Missing views, crops, OCR, regions, transcriptions, or neighbor discovery are coverage gaps, not accuracy misses. The command exits 2 for incomplete coverage. Logical image/model attempts are reported separately from billed image calls, which are always zero. Default recorded-replay timings are harness timings, not inference benchmarks.
- `--perception ocr` runs the new OCR-driven tile/zoom policy against recorded observations. Tune it on captured fixtures with `--tile-fov`, `--tile-offsets`, `--tile-pitches`, `--near-camera-meters`, `--max-regions-per-view`, `--min-agreeing-views`, `--single-view-confidence` (1–100 or `off`), and `--confidence-threshold`. `--view-tolerance-degrees` allows nearby recorded headings and pitches when a strategy requests a slightly different view; zero is exact matching. `--max-images`, `--max-model-calls`, `--max-panorama-moves`, and `--max-metadata-discoveries` reproduce bounded limits.
- Output includes effective settings, category-level correct/wrong/abstained counts, wrong share of accepted results, and image p50/p90. Use `--summary-only` when sharing aggregate results; it omits per-case rows. In OCR mode, local replay timings are harness/OCR timings, not a 402 benchmark.
- `--diagnostics` adds count-only evidence per case and in the summary. It reports whether the label appears anywhere in the capture or among the search's candidates, and the chosen candidate's support, confidence, distinct-camera count and angle from the target bearing. It also reports whether acceptance came from agreement or a single view, and an outcome: `correct`, `suffix`, `off_axis` or `other` for wrong answers; `label_not_in_capture`, `label_not_in_search` or `label_not_accepted` for abstentions. It never prints numbers, OCR text, labels or coordinates.
- Diagnostic summaries include accepted `distinct_camera_counts`, split by correct and wrong outcomes. This shows whether a multi-camera agreement requirement could reject wrong answers without also rejecting correct ones.
- `python -m door_number_detector.core.ocr_eval MANIFEST --allow-image-files` reruns PaddleOCR on every stored frame and on crops of OCR-proposed regions, with `--upscale`, `--det-db-thresh`, `--det-db-box-thresh`, `--det-db-unclip-ratio`, `--det-limit-side-len` and `--crop-padding`. It reports counts only (label read, label at threshold in 1 or 2+ images, cases with repeated distractor numbers, OCR time) and makes no Street View calls. Defaults reproduce the production reader. `--reader ppocrv5|florence2 --model-dir DIR` evaluates PP-OCRv5 or Florence-2 instead; these need a separate Python environment (`scripts/ocr_readers/`) because they conflict with the pinned PaddleOCR 2.7, and the application itself is unchanged. See `docs/agents/ocr-coverage-plan.md` (Step O5). `--reader gemini [--model ID]` reads each tile with a Gemini model on Vertex AI (`GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION` and a service-account key in `GOOGLE_APPLICATION_CREDENTIALS` in `.env`; `HTTPS_PROXY` honoured; default `gemini-3.8-flash`), and `--reader localvlm --model-url http://127.0.0.1:PORT/v1/chat/completions --model NAME` uses a local OpenAI-compatible vision model; and `--reader gateway [--model NAME]` uses the company's OpenAI-compatible AI gateway (LiteLLM; `AI_GATEWAY_*` in `.env`, HTTPS required, `HTTPS_PROXY` not used); all three are asked for every house number with a box and a legibility flag (`core.vlm_reader`). Use them with `--upscale 1 --max-regions-per-view 0`, and `--workers N` to evaluate several cases at once; the summary then adds reader call and token counts. `--checkpoint FILE` keeps a count-only progress file so a long run can be restarted without reading finished cases again. `scripts/windows/street_stage1_local.bat` runs the three stored captures through a local model in one go (Qwen3-VL by default, Gemma 4 with `--preset gemma-4-26b-a4b`): it checks the model files, starts llama-server on loopback, smoke-tests one image, estimates the hours and resumes after an interruption; nothing leaves the machine. `scripts/windows/street_stage1_gateway.bat` evaluates the dev capture through the AI gateway, after checking the route, key and box order on a drawn plate. `scripts/windows/street_stage1.bat` does the same with Gemini (route and key checks first). See `docs/agents/street-reading-plan.md`.
- `python -m door_number_detector.core.street_capture WORKBOOK --output DIR --max-addresses N [--reader gemini|gateway|localvlm|paddle]` finds every panorama within 45 m of each address with free metadata requests (`core.panoramas`), fetches FOV 20 tiles across the facade band from up to five of them (14 per panorama, 28 when the camera is within 6 m of the address), reads each tile with the chosen reader and stores frames with their camera in a version-1 manifest. Without `--confirm-spend` it only prints the row count and the maximum cost. The output must be outside the repository. `--skip-reading` stores the images only.
- `python -m door_number_detector.core.street_transfer pack|read|merge` reads such a capture on another machine when the capturing one cannot reach the AI gateway: `pack` zips the images alone (named by hash, no coordinates or labels), `read` runs the gateway reader on the zip and can be resumed, and `merge` writes a copy of the manifest with the readings for `street_eval` (`--allow-unread N` accepts up to N images the gateway keeps refusing, as read with nothing found). Counts only are printed.
- `python -m door_number_detector.core.street_eval MANIFEST [--address-db DB] [--registry-rows WORKBOOK] [--holdout]` evaluates the street model of `docs/agents/door-sequence-plan.md` (`core.street_model`) offline against the labels, at several margin factors, with the gate and diagnostics defined there. Counts only, no network calls.
- `python -m door_number_detector.core.street_agent probe|run TARGETS --output DIR` lets a vision-language model work each record as a person does (step H2 of `docs/agents/human-method-plan.md`; its second version follows `docs/agents/h2-harness-plan.md`): it gets satellite maps with the pin and the nearby panoramas (optionally INE points with `--address-db` and Google's street address with `--geocode`, which needs the Geocoding API; the maps need the Maps Static API), chooses up to 25 Street View views per record through the AI gateway, zooming where it likes on a point of an earlier view, and writes `answers.xlsx` for `scripts/blind_test.py score`. The code sets how sure an answer is from the evidence the model reports: a number counts as confident when the model read it in a picture it was shown and is sure, or when the road map prints it and a register point within 15 m (`--address-db`) or the neighbouring doors agree; a number read with doubt, or not read, does not count by itself. An answer without a read number after fewer than three close views is sent back once. The `EVIDENCE` column of `answers.xlsx` says what each number rests on, and `score` then also counts by it. View pictures go to the model at 1000 by 1000 pixels, the scale it points in. `score` and `cross` count a registry number written with a letter in front (`J 182`) as agreeing with or without the letter. `scripts/blind_test.py sheet --exclude SHEET` (repeatable) writes a new blind sheet without the rows of earlier ones. For records that have no registry number, `scripts/blind_test.py pilot-sheet WORKBOOK ANSWERS --output SHEET` writes the sheet of the model's counted answers without them, and `compare PERSON_SHEET ANSWERS` sets a person's blind reading of it against the model's answers (counts, the answered share and the agreement band of the pilot gate: pass from 90%, unclear from 85%; agreement is not accuracy). `pilot-sheet --uncounted K` also puts K records the model did not answer, drawn at random and mixed in, on the sheet, and `compare` then adds a `retest` block: what the person reads in that sample scaled to all uncounted records (with a 95% interval), the share of all records a person reads (`R`), the counted share over `R`, and the reading fixed before the retest (`docs/agents/application-plan.md`). TARGETS is a blind-test sheet or a workbook with coordinates; the model gets no registry number. Without `--confirm-spend` it only prints the maximum spend. The output must be outside the repository; `compare` counts agreement between two answer sheets. `ledger.json` counts the gateway's input tokens gross (the figure `--max-input-tokens` caps) and also split into tokens read from the gateway's prompt cache, written to it and uncached (`gateway_cache_read_tokens`, `gateway_cache_written_tokens`, `gateway_uncached_input_tokens`); the run summary shows the split as `input_tokens_by_cache` with the share read from cache, and leaves it out for a folder whose runs did not keep it (made before 2026-12-22). The ledger also keeps the time spent waiting for each service in milliseconds (`gateway_wait_ms`, `street_view_images_wait_ms`, `google_road_maps_wait_ms`, `aerial_maps_wait_ms`; a map request that failed is timed too, a failed gateway call is not), and the run summary gives the mean wait per request of each service as `mean_wait_ms_per_request`, so a service that slows or throttles shows up; a folder of an earlier run has no waits. `scripts/gateway_cost_probe.py` (add `--confirm-spend` to send) makes one gateway call and prints, as counts and names, what the gateway reports about its cost and limits: the usage fields, every response header name, and the value of the headers that speak of cost, spend, budget or limits, next to the call's cost at Anthropic's list price; with `--cache-limits` it makes two calls, the second reading the first from the cache, to show how a cached token counts against the gateway's token limit (about 5 cents; `docs/agents/worker-trial-plan.md`). `scripts/cache_probe.py` (add `--confirm-spend` to send) makes 5 gateway calls with synthetic pictures and prints, as counts, the cache fields the gateway reports and whether a call read the earlier conversation from the cache, with and without a marker (`docs/agents/application-plan.md`, WP4). `scripts/answer_coverage.py WORKBOOK [--answers ANSWERS.xlsx] [--confirm-lookups]` counts, for the records a run worked on, the answers by outcome and evidence and how many notes of the "cannot tell" and "no number" answers use each of a few fixed terms (no network), and with `--confirm-lookups` the panoramas within 45 m of each record by the agent's own `nearby_panoramas` (free Street View metadata requests, kept in a checkpoint without coordinates), as counts by coverage and by outcome; it never prints numbers, coordinates, street names or notes.
- `python -m door_number_detector.core.street_driver run TARGETS --output ROOT --workers N [--limit N]` scales the street agent (WP5 of `docs/agents/application-plan.md`): it deals the records round-robin into `ROOT/shard-001` to `shard-N`, one output folder and one `street_agent run` process each (the agent keeps one process per folder), and watches them. Row ids are kept, so a case has the id it has in a single-process run. Without `--confirm-spend` it prints the plan (records, the most Street View images, gateway calls and tokens) and writes and starts nothing. Run the same command again to resume; a different target list or `--workers` is refused, and a lock file keeps a second driver off the folder. `--max-input-tokens` is the agent's cap per folder, so each worker has it and the total is N times it. Ctrl-C makes each worker finish its record and stop (the agent ends its run when a `STOP` file is in its folder; a second Ctrl-C ends the workers at once), and a worker that fails asks the others to stop the same way. `--limit N` takes only the first N rows, as the agent's does. `street_driver merge ROOT` writes `ROOT/answers.xlsx` for `scripts/blind_test.py` and the summed counts, `status ROOT` shows records done per worker; both give the mean wait per request of each service. The driver passes the agent's settings through unchanged. Output is counts only; the folder holds real coordinates, must be outside the repository, and has each worker's `run.log`. The road map and aerial photograph requests are now tried again (up to five times) on a dropped connection or a 408, 429 or 5xx answer, as the gateway's already were; before, one lost connection stopped a run.
- Status of the street-reading evaluation (2026-12-02): it failed its Stage 2 gate (2 correct and 4 wrong on the 17 manually confirmed addresses), so `DETECTION_STRATEGY=street` was not built and the application is unchanged. Results and reasoning are in `docs/agents/street-reading-plan.md`; the redesign that follows (doors as the geometric unit, ordered door sequences, a per-street model fused with INE and the street's numbered records) is `docs/agents/door-sequence-plan.md`.
- `python -m door_number_detector.core.grid_capture SOURCE_MANIFEST --output DIR [--only-unread]` captures a fixed FOV 15 grid (offsets ±30° in 10° steps, pitch 0 and 10, both street sides for close cameras) using each case's recorded camera, so it makes no metadata calls. `--only-unread` keeps labelled cases whose label never appears in the recorded OCR. Without `--confirm-spend` it only prints the case count and maximum cost. The output must be outside the repository and separate from the source capture; evaluate it with `core.ocr_eval`. `--aim-addresses DB` instead aims FOV 20 views (pitch 0 and 10) at the four numbered address points nearest each target, from the recorded camera and two recorded neighbouring panoramas.
- `python -m door_number_detector.core.address_points ADR.gpkg --output DB` converts an INSPIRE Addresses GeoPackage, such as INE's Base Nacional de Moradas (EU GISCO copy `ADR_PT.gpkg`), into a local SQLite file of numbered address points indexed by grid cell. The output must be outside the repository. Address data: Fonte: INE, Base Nacional de Moradas (CC BY 4.0).
- `python -m door_number_detector.core.lookup_eval WORKBOOK --address-db DB` measures answering with the nearest address point's number for workbook rows with one registry number: distances to the nearest point and to the point with the label, and answered/correct/wrong for a grid of distance and margin rules. Counts and distance quantiles only.
- `python -m door_number_detector.core.candidate_eval MANIFEST --address-db DB` scores Street View readings restricted to the numbers of nearby address points, with fallback to the lookup. It uses recorded OCR, or `--rerun-ocr --allow-image-files [--reader ...]` on stored images. See `docs/agents/address-lookup-plan.md`.
- `python -m door_number_detector.core.eval_extract --base-dev DEV.xlsx --auto-streets --output-dir DIR` builds `dev.xlsx` and `holdout.xlsx` using bounded, seeded key-range seeks on a leading integer `ID_RUA` index, then reads at most 100 rows per selected street. The streets are disjoint from each other and the base rows. It aborts without the index rather than scanning the table. Without `--confirm-query` it queries nothing; output is counts only. The explicit `--dev-streets` / `--holdout-streets` mode remains available. `--no-number` (instead of the street options) draws the records the application is for: usable records whose door label holds no digit, from random pages of the table (`TABLESAMPLE`, six draws of about 2,000 rows at most), a few per street at most, 200 in `dev.xlsx` and up to 50 in `holdout.xlsx`; the rows of `--base-dev` are not copied, and its streets and those of `--exclude-streets-of WORKBOOK` (repeatable) are left out (`docs/agents/application-plan.md`, phase 1).
- Real image files require `--allow-image-files` and an `image` path relative to the manifest directory. Resolve Google storage/cropping/retention terms and company permissions first. This tool does not create an image cache or grant permission to retain imagery. Keep private manifests and images under ignored local data, never in Git.
- `--pixel-ocr` reruns PaddleOCR on pixels; ensure its models are already cached for offline operation. For explicit local-model evaluation add both `--model-url http://127.0.0.1:8081/v1/chat/completions` and `--model <approved-model>`. That makes loopback model calls only, never Street View calls. New model-selected crops need recorded OCR coverage or `--pixel-ocr`. Pin runtime/model/projector revisions and benchmark models sequentially on 402; measure peak host/Python/OCR/VLM memory separately.

Keep the 17 pilot rows as a regression set. A fresh, street/panorama-separated holdout, reviewed image permissions, an approved spend limit, wrong-number rate no worse than sweep, match rate at least sweep, and clearly lower image use are prerequisites to rollout. Production also requires representative resource/cancellation tests on 402. No-building and below-threshold agreement acceptance are not enabled by this implementation.

## Project structure

~~~
.
├── Dockerfile                    # Python 3.11 Linux container
├── compose.yaml                  # Single-instance POC deployment
├── pyproject.toml / uv.lock      # Runtime dependencies and lock
├── requirements.txt              # Generated pip-compatible dependency list
├── src/door_number_detector/
│   ├── cli.py                    # CLI entry point (door-number-detector)
│   ├── logging_config.py         # Rotating root logger with API-key redaction
│   ├── runtime.py                # Process startup and shutdown order
│   ├── core/
│   │   ├── batch.py              # Shared CSV/resume/detection orchestration
│   │   ├── candidate_selection.py # Shared candidate ranking and selection policy
│   │   ├── config.py             # Environment configuration
│   │   ├── controlled.py         # Application-owned guided search and evidence
│   │   ├── database.py           # SQLite result persistence
│   │   ├── detector.py           # Detection coordinator
│   │   ├── guided.py             # Bounded opt-in guided search and local planner adapter
│   │   ├── geometry.py           # Local-metre frame, pixel bearings, ray intersections
│   │   ├── google_street_view.py # Street View API client
│   │   ├── metrics.py            # Per-run performance and cost metrics
│   │   ├── models.py             # Typed detection result
│   │   ├── ocr.py                # PaddleOCR candidates and guided OCR geometry observations
│   │   ├── outcomes.py           # Outcome mapping for CSV, database, and metrics
│   │   ├── panoramas.py          # Nearby panorama discovery from free metadata
│   │   ├── parsing.py            # OCR text parsing
│   │   ├── perception.py         # Narrow loopback plaque localization/transcription
│   │   ├── redaction.py          # API-key redaction helper
│   │   ├── replay.py             # Offline search replay with explicit coverage
│   │   ├── street_agent.py       # A model that picks its own views per record (eval)
│   │   ├── street_capture.py     # Street-scale tile capture from nearby panoramas (eval)
│   │   ├── street_driver.py      # Run the street agent in N worker processes (eval)
│   │   ├── street_eval.py        # Offline street-model evaluation, counts only
│   │   ├── street_transfer.py    # Read a capture on another machine, images only
│   │   ├── street_model.py       # Place readings in the world and decide the number
│   │   ├── sweep.py              # Street View image sweep
│   │   ├── vlm_reader.py         # Vision-language model readers (Gemini on Vertex AI, AI gateway, local)
│   │   └── sources/              # Excel and SQL Server adapters
│   └── web/
│       ├── app.py                # Authenticated loopback HTTP server (door-number-detector-web)
│       ├── healthcheck.py        # Container readiness check
│       ├── security.py           # Upload, CSRF, and loopback helpers
│       └── templates/            # Web app and offline CSV viewer
├── tests/                        # unittest suite for core, guided search, sources, OCR and web
├── flowcharts/                   # English/Portuguese Mermaid sources
├── scripts/
│   ├── windows/                  # Windows start/stop scripts
│   └── unix/                     # Linux, WSL, and macOS start/stop scripts
├── .github/workflows/tests.yml   # Python 3.11 CI
├── .env.example                  # Environment template
└── data/                          # Ignored local runtime data
~~~

The Mermaid files in `flowcharts/` are the editable diagram sources.

## Development checks

Install only the test and tooling groups:

~~~bash
uv sync --locked --no-install-project --no-default-groups --group test --group dev
~~~

Run the same checks used in CI:

~~~bash
export PYTHONPATH=src
uv lock --check
uv build
uv run --locked --no-sync python -m compileall -q src tests
uv run --locked --no-sync ruff check src tests setup.py
uv run --locked --no-sync ruff format --check src tests setup.py
uv run --locked --no-sync mypy
uv run --locked --no-sync python -m unittest discover -s tests -v
~~~

---

## Notes

- OCR is handled exclusively by **PaddleOCR** (no Tesseract or EasyOCR required).
- The pipeline uses **Street View metadata** (free) to locate the nearest panorama and compute camera heading before fetching images (billed at ~€0.0064/image).
- Door number patterns supported: plain numbers, numbers with letters (e.g. `12A`), and keyword formats such as `LOTE`, `SECTOR`, `BLOCO`.
- CLI runs can be **resumed** with `RESUME_CSV` — already-processed coordinates are skipped by latitude/longitude. This is best-effort for the POC because multiple doors may share coordinates.
- Logs are written to `APP_DATA_DIR/logs/door_detector.log` (UTF-8).
- The SQLite database stores all detection results and can be queried from the web interface.
