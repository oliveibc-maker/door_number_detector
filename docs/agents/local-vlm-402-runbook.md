# Feasibility runbook: llama-server + Qwen2.5-VL-3B on WSTPPORT402

Date: 2026-11-12
Scope: WSTPPORT402 deployment notes, runtime feasibility, and the bounded labeled
pilot. The initial runtime feasibility checks used synthetic images only; the
separate pilot below made real Street View calls. `DETECTION_STRATEGY=sweep` remains
the application default.
Source of decisions: `docs/research/local-vlm-runtime-comparison-2026-11-10.md`.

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
