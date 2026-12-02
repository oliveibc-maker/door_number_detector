# Plan: read the street, not the door

Created: 2026-11-24. Audience: the implementing agent and the user on 402.
Supersedes the next-step lists in `docs/agents/discovery-search-plan.md`,
`docs/agents/ocr-coverage-plan.md` and `docs/agents/address-lookup-plan.md`.
Those files stay as the record of what was measured.

**Superseded (2026-12-02) by `docs/agents/door-sequence-plan.md`**, which keeps the
business question and replaces the plate-centred design. This file stays as the record of
Stages 1 and 2 and of the transfer procedure.

**Status (2026-12-02): Stage 2 failed its gate** (2 correct, 4 wrong on the 17 confirmed
rows; required at least 10 correct and at most 1 wrong). Stages 3 and 4 have not been
started, and the next direction is the user's decision. See "Stage 2 result" under the
steps on 402.

## Brief

The user's direction on 2026-11-24: make the pipeline as automated and intelligent
as possible, rethink the approach on the evidence collected so far, and optimise for
performance. Street View spend and running time are not constraints. The output must
stay autonomous: coordinates in, door number or abstention out, no registry number
as input, no human review in the product.

## What the evidence says

Everything measured since 2026-11-12, on the same 17 manually confirmed addresses
unless stated. "Read" means the registry number appears in the OCR of at least one
stored image at any confidence; it is the recall ceiling of a capture-plus-reader pair.

| Experiment | Result | What it rules out |
|---|---|---|
| Sweep: 91 FOV 10 images around one heading, one camera (live, 2026-11-12) | 4 correct, 3 wrong, 1,106 images | Brute-force zoom from one camera |
| Guided search planned by a local 3B vision model (live, 2026-11-12) | 0 correct, 118 images | A small local model as planner or localiser |
| Guided OCR search: FOV 30 tiles, PaddleOCR boxes, zooms, agreement (replay, 2026-11-13) | Best 4 correct, 1 wrong. Label read in 7/17 captures, reached by search in 5/17. A 40-image budget changed no answer | Search order and image budget |
| PaddleOCR 2.7 parameters, 9 settings on 510 images (2026-11-13) | Label read 7/17 in every setting | OCR parameter tuning |
| FOV 15 grid, 14–28 images for each of the 10 unread cases (2026-11-16) | 1/10 read | Zooming blindly from the same camera |
| PP-OCRv5 on the same images (2026-11-19) | 8/17 dev, 0/10 grid, 3x the repeated distractors | A newer PaddleOCR |
| Florence-2 base and large on the same images (2026-11-19) | 8–9/17 dev, 3/10 grid; 9–12/17 per address | Nothing. It shows the pixels hold more than PaddleOCR reads |
| INE address lookup, 17 rows (2026-11-24) | Nearest point within 10 m: 7 correct, 3 wrong | Nothing on its own |
| INE address lookup, 144 rows (2026-11-24) | 30–40% wrong under every rule; the registry number is absent from INE within 50 m for 75/144 rows | Lookup alone. It also shows the registry and INE disagree for about half the rows |
| FOV 20 views aimed at INE points from 3 cameras, 290 images (2026-11-24) | 2/17 read | Aiming at address points without zooming on text |
| Street View readings restricted to INE numbers (2026-11-24) | +1 case over lookup | Candidate restriction as the main lever |
| GPT-6 Luna via the AI gateway on the dev capture, 510 images (Stage 1, 2026-12-01) | Label read 10/17 (low reasoning), 11/17 (medium, upscale 2) | The reader as the main lever |
| Street pipeline: up to 5 panoramas, 70 FOV 20 tiles per address, Luna, localisation and nearest-plate decision, 44 rows (Stage 2, 2026-12-02) | Label read 11/17; default rule 2 correct, 4 wrong; all 44 rows 7 correct, 9 wrong | Street View Static reading as a production source at the 5% gate |

Two numbers frame everything: PaddleOCR reads the confirmed number somewhere in
the stored images for 8 of 17 addresses, and no acceptance rule separates its right
answers from its wrong ones, because the wrong ones are real numbers on neighbouring
doors.

## Diagnosis: four separate failures

1. **The reader.** PaddleOCR's detector works on the full 640 px tile. At FOV 30
   that is 21 px per degree; a 10 cm digit 10 m away spans 0.6°, about 12 px.
   The detector misses most plaques at that size, and the search only zooms where
   the detector saw text, so undetected plaques are never zoomed. Florence-2 read
   3 of the 10 FOV 15 grids that PaddleOCR could not, and a frontier
   vision-language model reads small, slanted street text far better than either.
2. **The capture.** One camera, aimed at the registry coordinate. Registry points
   are often on the road or offset, so the aim sometimes points along the street
   (issue #8). Plaques hidden by a car, a tree or a gate pillar from that camera are
   often visible from the next panorama 10 m away, which the search rarely visits.
3. **The assignment.** The pipeline has no idea where a read number is in the
   world. Every number read anywhere in a view is a candidate for the target. The
   wrong answers in every experiment are neighbours' numbers; a confidence threshold
   cannot reject them, and on 17 rows no gate removed the wrong answer without
   removing a correct one.
4. **The reference.** The registry label is the only reference for 127 of the 144
   N3 rows, and INE disagrees with it for about half of them. Every gate computed on
   registry-only rows is computed against a noisy label.

Limits that cannot be moved: the Street View Static API returns at most 640 px per
image, and the panorama's own resolution is about 37 px per degree, so FOV 20 is
the useful floor; FOV 10–15 only upsamples. A plaque more than about 15 m from
every nearby camera, or occluded from all of them, is unreadable from any API
image. Only the newest panorama is served.

## Design

The unit of work changes from "the door" to "the street in front of the door".

```
coordinates
  -> S0 discover every panorama within 45 m (metadata, free)
  -> S1 capture FOV 20 tiles across the facade band from each panorama (paid)
  -> S2 read every tile with a vision-language model: text, box, what it is on
  -> S3 localise each reading in the world (bearing from the pixel, facade line,
       triangulation across cameras) and merge readings into plates
  -> S4 build the street model: plates ordered along the road, INE points as a prior
  -> S5 decide: direct read at the target, inferred from the sequence, or abstain
```

### S0: panorama discovery

Metadata requests are free. From the panorama nearest the target, probe along the
road heading at 10, 20, 30 and 40 m in both directions, plus the target itself;
keep distinct `pano_id`s within 45 m of the target, nearest first, at most five.
Record position, road heading and capture date for each.

### S1: capture

For each panorama: headings from the bearing to the target at −45° to +45° in 15°
steps, pitches 0 and 12, FOV 20 (14 tiles). If the camera is within 6 m of the
target, the side of the road is ambiguous, so use both road-perpendicular bearings
as bases (28 tiles). Five panoramas give at most 70 images, EUR 0.45 per address at
EUR 0.0064 per image. Addresses on the same street share panoramas, so a batch
costs much less per address. The capture tool stores each frame with its camera,
heading, pitch and FOV in the existing version-1 manifest format, so `ocr_eval`,
`candidate_eval` and `replay` work on it unchanged.

### S2: reading

Each tile goes to a vision-language model with one instruction: list every house or
door number visible, with the text as printed, a bounding box, the object it is on
(door, gate, wall, mailbox, other) and whether it is clearly legible; ignore phone
numbers, postcodes, dates, licence plates, prices, street-name signs and the
watermark. The output is a fixed JSON schema. The reader returns the same
`[[polygon, (text, confidence)], ...]` shape as every other reader in
`core.ocr_backends`, so the whole offline toolchain accepts it.

Reader options, measured or estimated for 640 px tiles:

| Reader | Where it runs | Per image | Reads small street text | Status |
|---|---|---|---|---|
| PaddleOCR 2.7 | 402 CPU | 0.2–0.5 s | Weak (8/17) | Production today |
| Florence-2 large | 402 CPU | 10–30 s | Better (9–12/17), confidence meaningless | Evaluated, not integrated |
| Gemini Flash on Vertex AI (default `gemini-3.8-flash`) | Google Cloud, through the org's project; 402 already reaches `googleapis.com` through its proxy | 2–5 s, parallelisable | Good on scene text, natively trained to return boxes; also classifies what the number is on | `core.vlm_reader.GeminiReader`, this plan |
| Qwen3-VL 8B through `llama-server` | 402 CPU | about 90 s (estimate, not measured) | Not measured yet | `core.vlm_reader.LocalVLMReader`; first rung of the local ladder below |

**Local first (user, 2026-11-25, after the Gemini switch).** Before asking for a
cloud reader, exhaust the local ones: improve the process with the best local
models, step by step, and go to the cloud only when nothing local is left to try.
What the earlier runs established is narrower than "local models failed": three
local OCR readers fall short on the old captures, and the 3B Qwen2.5-VL scored 0/17
while *driving the search*, which says nothing about reading plates. A current
local vision-language model has never been measured as a reader, and no reader has
been measured on the new capture. The local ladder, each rung judged by the Stage 1
gate on the same stored images:

1. **Qwen3-VL 8B, Q4_K_M weights, 1,024 image tokens** (`scripts/street_stage1_local.py`,
   the default). The baseline. The reader asks for Qwen's own `bbox_2d`
   (`[x1, y1, x2, y2]`, 0–1000) and llama-server constrains the answer to the schema.
2. **More pixels per character and fuller weights**: `--image-min-tokens 2048`, and
   `--preset qwen3-vl-8b-q8` (Q8_0 weights, F16 projector). Each roughly doubles the
   time per image.
3. **Gemma 4** (suggested by a colleague of the user, 2026-11-26; Apache 2.0),
   `--preset gemma-4-26b-a4b` and `--preset gemma-4-12b`. Google lists OCR, reading
   small text and object detection among its abilities, and it is trained on the same
   `box_2d` convention as Gemini, which the reader uses for any model whose name
   starts with `gemma`. 26B A4B is a mixture of experts: 15.4 GB of files in memory
   but about 4B parameters used per token, so on a CPU it should run nearer the speed
   of a small model; it is the larger and stronger of the two and the one to try
   first if 402 has about 18 GB free. 12B needs about 9.5 GB. Gemma 4 reads an image
   at 1,120 tokens at most, and llama-server must be given batch sizes above that,
   which the presets do. None of this is measured on door plates yet.
4. **Other local models** through the same script (`--model-file`, `--mmproj-file`,
   `--alias`): newer general models such as Qwen3.5 9B and OCR-specialised ones.
   These are candidates from a search, not measured or vetted. Other model families
   may use another box convention; the Stage 1 count does not depend on boxes, but
   localisation in Stage 2 does, so check it before Stage 2.
5. **Stage 2 with the best local reader.** The capture is the other half of the
   failure, and only Stage 2 changes it.

On 402 (8 logical CPUs, no GPU) time is the price: at the estimated 90 s per image,
Stage 1 is about 13 hours for the dev capture and 25 for all three, and the street
method (70 tiles) about 1 h 45 min per address, some 14 addresses a day. Whether that
is acceptable depends on the production volume, which is not recorded here. A GPU
host would bring it to seconds per image.

**Scale and the AI gateway (user, 2026-12-01).** The user asked about one fifth of 6
million addresses, about 1.2 million. Gemma 4 26B on 402 took 182.8 s for one image
(no plate count to judge accuracy by), which is centuries at that scale, so the user
moved to GPT-6 Luna through the company's LiteLLM gateway: `core.vlm_reader.GatewayReader`,
`--reader gateway`, `scripts/windows/street_stage1_gateway.bat`. The Stage 1 gate is
unchanged (`label_read` ≥ 12/17 on dev). Answered since: 402 does not reach the gateway
(VPN only, so reading runs on the user's PC through `core.street_transfer`); the model
is called `Lite: GPT 6 Luna` there; the drawn-plate probe confirmed the box order; rate
limits were never hit with 6 workers. List price: USD 0.10
input and 0.50 output per million tokens, half in Batch; the image-token count for this
model is not documented, so cost per tile comes from the run's token counts. At 1.2
million addresses the Street View images cost more than the reading, so reading each
street's panoramas once is the main lever. The local ladder above is paused.

The Gemini reader stays implemented as the fallback. The user chose Gemini on
2026-11-25 as the cheap reader that should be good enough; Claude was dropped on
cost. Gemini Flash is used rather than Flash-Lite
because reading small, slanted plaques is the hard part; Flash-Lite is cheaper again
and can be tried with `--model` if Flash passes Stage 1 comfortably. The reader asks
for boxes in Gemini's native `box_2d` form (`[ymin, xmin, ymax, xmax]`, 0–1000),
sends each tile at high media resolution (1,120 image tokens) and uses a low
thinking level.

Cost per 640 px tile on Gemini Flash at the introductory Vertex AI price (USD 0.75
input and 3.75 output per million tokens until 31 December 2026, double from
1 January 2027): about 1,370 input and 350 output tokens including thinking, so
roughly USD 0.0025 per tile, USD 0.17 per address at 70 tiles and USD 170 per
thousand addresses (twice that in 2027). Street View adds about EUR 450 per thousand.

Settled by the user on 2026-11-25: imagery may be sent to the model provider, and
the org's GCP project pays for it. Still open:

- **Network.** 402 reaches Google through `HTTPS_PROXY`, and Vertex AI is also a
  `googleapis.com` endpoint, so it will probably pass; the Stage 1 script checks it
  first. If it does not, Stage 1 runs on the dev box with the captures copied there.
- **Google's terms.** Deriving a door-number dataset from Street View imagery has
  been an open terms question since the project began. This plan does not change
  that question; it only makes the pipeline better at it.

### S3: localisation

A reading at normalised position (cx, cy) in a tile with heading h, pitch p and FOV
f has bearing `h + atan((2cx − 1) · tan(f/2))` from the camera. Two or more cameras
seeing the same number give a position by least-squares ray intersection. One
camera gives a position by intersecting the ray with the facade line: the line
through the target point parallel to the road heading, which is where the door
fronts stand. Rays within 15° of the facade direction are ill-conditioned and are
not localised. Readings of the same number within 4 m become one plate with the
count of cameras and tiles that saw it; different numbers within 1.5 m are a
conflict and the better-supported one wins.

### S4: street model

Plates are projected onto the road axis through the target and ordered by that
coordinate. INE points within 60 m on the same side become prior plates with low
weight: they say which numbers exist around the target and in which order, which is
exactly what INE is good for, even though its position for the target's own
number is wrong for half the registry rows. Parity (odd and even sides) and
monotonic order are checked; a read number that breaks the order of its neighbours
is flagged as a distractor rather than a door.

### S5: decision

In order:

1. **Direct.** A plate within `D` m of the target, nearer than any differently
   numbered plate by at least `M` m: answer it. Confidence from cameras and tiles
   that read it.
2. **Inferred.** The target lies between two read plates of the same parity whose
   numbers differ by exactly one step, and INE either agrees or has no point there:
   answer the middle number, marked `inferred`. The eval reports direct and
   inferred answers separately so the gate can accept or reject inference on its
   own numbers.
3. **Abstain**, with a reason: no plates read, conflict, target outside the read
   span, or no imagery.

Every answer carries evidence: how many tiles and cameras read it, its distance from
the target, and whether INE agrees. The CSV contract does not change; evidence goes
to the metrics file and the log as counts.

### Why the sources will finally be comparable

Street View reading, INE and the registry are three independent sources. On each
address where at least two of them give a number, the eval counts the agreement
pattern (all three agree; reading and INE against the registry; reading and
registry against INE; reading alone). This is the first measurement that can say
which source is wrong when the registry and INE disagree, without anyone looking
at an image.

## Stages and gates (fixed before the runs)

**Stage 1: the reader, on the stored images (no Street View spend).** Run
`core.ocr_eval` with the reader under test (`--reader localvlm` for each rung of the
local ladder; `--reader gemini` only if that ladder is exhausted) on the dev capture
(510 images), the grid (210) and the aimed capture (290). Compare `label_read` with PaddleOCR (7, 1, 2) and
Florence-2 large (9, 3, not run).

- Reader is the lever: `label_read` ≥ 12/17 on dev, or ≥ 14/17 per address across
  the three captures. Continue to Stage 2 with this reader.
- 10–11/17: the reader helps but the captures do not show most plaques. Stage 2 is
  still the right next step, because it changes the capture.
- Below 10/17: the stored pixels do not contain the number for most addresses.
  Stage 2 decides whether more viewpoints change that; if not, the ceiling is real.

**Stage 2: the street pipeline on the 17 confirmed rows and the first 30 N3 rows
(about 47 × 70 × EUR 0.0064 ≈ EUR 21, plus about USD 8 of reading).** Run
`core.street_capture` then `core.street_eval`.

- On the 17 confirmed rows: at least 10 correct and at most 1 wrong, counting direct
  answers only. The sweep and guided search had 4 and 1.
- Report the three-source agreement table on all 47 rows.

**Stage 3: the N3 dev set (144 rows) and then the holdout (29 rows).** The
production gate stays: wrong answers ≤ 5% of answered rows at ≥ 50% answered. A
"wrong" answer on a registry-only row where Street View and INE agree with each
other against the registry is counted separately as `registry_disputed`; the gate is
computed both with and without those rows, and both numbers are reported.

**Stage 4: integration.** `DETECTION_STRATEGY=street` in the application: the same
discovery, capture, reading, localisation and decision code, with a per-run tile
cache so a street's panoramas are fetched once. CSV columns, the database schema,
the web API and the sweep default stay as they are until the gate passes.

## Steps on 402 (USER; share summary JSON only)

Deploy the bundle that contains this plan. The address file
`C:\dnd\data\address\ine-pt-2023.sqlite` from the previous plan is still needed.

**Stage 1 with a local model, one command (no spend, nothing leaves 402).**

1. On a PC with internet, download the two files of the default preset from
   `https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-GGUF` (Apache 2.0):
   `Qwen3VL-8B-Instruct-Q4_K_M.gguf` (5.0 GB) and
   `mmproj-Qwen3VL-8B-Instruct-Q8_0.gguf` (0.75 GB). Copy both to `C:\llama\models\`
   on 402. `C:\llama\llama-server.exe` (b12110) is already there from the guided pilot.
2. Run `scripts\windows\street_stage1_local.bat`.

The script checks the files against their published SHA-256, checks that enough
memory is free (the model needs about 8 GB, and SQL Server on 402 may hold up to
28.5 of the 32 GB), starts llama-server on `127.0.0.1:8081`, reads one stored image
and prints the estimated hours per capture. It then reads the dev capture first,
then the grid and the aimed capture, and stops the server at the end. It writes
counts and timings only to `C:\dnd\eval\street-stage1-local-qwen3-vl-8b.json` (one
results file per model).

For Gemma 4, download `gemma-4-26B-A4B-it-Q4_0.gguf` (14.6 GB) and
`mmproj-gemma-4-26B-A4B-it-Q8_0.gguf` (0.8 GB) from
`https://huggingface.co/ggml-org/gemma-4-26B-A4B-it-GGUF` to the same folder and run
`scripts\windows\street_stage1_local.bat --preset gemma-4-26b-a4b --captures dev-capture`.
The smaller one is `gemma-4-12B-it-Q4_0.gguf` (7.2 GB) and
`mmproj-gemma-4-12B-it-Q8_0.gguf` (0.2 GB) from
`https://huggingface.co/ggml-org/gemma-4-12B-it-GGUF`, with `--preset gemma-4-12b`.
One model runs at a time: the script refuses to start while another model is being
served on its port.

Copying files this size to 402 by clipboard loses everything when the link drops. Use
`scripts\windows\copy_model.bat SOURCE --preset NAME` on 402 instead, where SOURCE is
the PC folder seen through Remote Desktop drive sharing (`\\tsclient\C\...`) or a
network share. It resumes from the last byte after a drop, Ctrl+C or a restart, and
checks the SHA-256 before giving a file its final name.

The run is long and uses every CPU core (`--threads` lowers that). It can be stopped
with Ctrl+C and started again with the same command: each capture has a count-only
progress file next to the results (`core.ocr_eval --checkpoint`), so finished
addresses are not read twice. `--captures dev-capture` reads only the dev capture,
which is what the gate needs. `--fresh` discards the progress files. If llama-server
stops mid-run, the script restarts it and continues, up to three attempts.

**Stage 1 through the AI gateway, one command (no Street View spend).** Add to
`C:\dnd\repo\.env` (never paste the key into chat):

```
AI_GATEWAY_BASE_URL=https://<gateway>
AI_GATEWAY_API_KEY=<virtual key>
AI_GATEWAY_MODEL=Lite: GPT 6 Luna
```

If the gateway uses a company certificate, export the root certificate as Base-64 and set
`AI_GATEWAY_CA_FILE`. Then run `scripts\windows\street_stage1_gateway.bat --probe-only`
(one drawn plate, no real data) and, when it passes, the same command without
`--probe-only`. It writes counts only to `C:\dnd\eval\street-stage1-gateway.json` and can
be rerun to continue. The requests go straight to the gateway, not through `HTTPS_PROXY`.

On 2026-12-01 402 timed out connecting: the gateway needs the VPN, as the terminals
knowledge base's notes say, and the user's PC on the VPN reaches it with no extra
certificate. Until 402 has a route (a firewall request), Stage 1 runs on that PC:
`scripts/export_stage1.py` on 402 packs the dev images with neutral names and no
coordinates, panorama ids, dates or original ids, and `scripts/street_stage1_gateway.py
--data-dir` reads them on the PC. Production volume still needs 402, or another server,
to reach the gateway.

**Google Cloud setup (only if the gateway is not usable; once, by whoever
administers the org's project).**

1. Enable the Vertex AI API in the project.
2. Check that the Gemini Flash model is available there (Model Garden). The script
   tries `gemini-3.8-flash`, `gemini-3.7-flash`, `gemini-3-flash-preview` and
   `gemini-2.5-flash` in that order and keeps the first that answers.
3. Create a service account with the **Vertex AI User** role and a JSON key for it.
   Put the key on 402 outside the repository, for example
   `C:\dnd\keys\vertex-reader.json`. Never paste it into chat.
4. Add to `C:\dnd\repo\.env`:

```
GOOGLE_CLOUD_PROJECT=<project id>
GOOGLE_CLOUD_LOCATION=global
GOOGLE_APPLICATION_CREDENTIALS=C:\dnd\keys\vertex-reader.json
```

`global` is the default endpoint for current Gemini models; use a region such as
`europe-west1` if the org requires data to stay in the EU and the model is offered
there.

**Install the client once (no spend).** The Google Gen AI SDK is now an application
dependency (`pyproject.toml`). Copy `wheelhouse-gemini\` from the dev box
(`~/dnd-eval-envs/transfer/`, 26 Windows wheels plus `requirements-gemini-win.txt`,
pinned from `scripts/ocr_readers/gemini.in` to the application's lock versions) to
`C:\dnd\ocr-readers\`, then install it into the application's Python with the pip
wheel already in the PP-OCRv5 wheelhouse:

```cmd
cd /d C:\dnd\ocr-readers && for %f in (wheelhouse-ppocrv5\pip-*.whl) do %USERPROFILE%\py311\python.exe %f/pip install --no-index --find-links wheelhouse-gemini -r wheelhouse-gemini\requirements-gemini-win.txt
```

Then run the new tests there:

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m unittest discover -s tests -k street -k vlm -k panoramas -k geometry
```

**Stage 1, one command (about USD 3 of Gemini, no Street View spend):**
`scripts\windows\street_stage1.bat` checks that the SDK is installed and the Google
Cloud settings are present, sends one short text request per candidate model through
`HTTPS_PROXY` (this is the route and permission check), reads one stored image as a
smoke test, then runs the three evaluations below with 6 worker threads (about 10–20
minutes) and writes counts only to `C:\dnd\eval\street-stage1-results.json`.
Errors are reported as exception names and HTTP codes only: 401/403 means the key or
its role, 404 the model, 429 quota, and a connection error the proxy.

If the route check fails, run the same script on the dev box instead: copy
`C:\dnd\data\eval\dev-capture`, `grid-capture` and `aimed-capture` to
`~/dnd-eval-envs/captures/` and the key file to the dev box, and run, from the
repository with its `.env` holding the three Google settings, `PYTHONPATH=src uv run --locked --no-sync python scripts/street_stage1.py
--data-dir ~/dnd-eval-envs/captures --results ~/dnd-eval-envs/street-stage1-results.json`.

The same evaluations, one at a time:

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.ocr_eval C:\dnd\data\eval\dev-capture\manifest.json --allow-image-files --summary-only --reader gemini --upscale 1 --max-regions-per-view 0 && %USERPROFILE%\py311\python.exe -m door_number_detector.core.ocr_eval C:\dnd\data\eval\grid-capture\manifest.json --allow-image-files --summary-only --reader gemini --upscale 1 --max-regions-per-view 0 && %USERPROFILE%\py311\python.exe -m door_number_detector.core.ocr_eval C:\dnd\data\eval\aimed-capture\manifest.json --allow-image-files --summary-only --reader gemini --upscale 1 --max-regions-per-view 0
```

`--max-regions-per-view 0` skips PaddleOCR-style crops: the model reads the whole
tile. `--upscale 1` sends the tile at its native 640 px. Add `--workers 6` to run
cases in parallel. The summary adds `reader_calls`, `reader_input_tokens` and
`reader_output_tokens`.

**Stage 1 result through the gateway (2026-12-01).** `Lite: GPT 6 Luna`, low reasoning,
native 640 px: `label_read` 10/17 on dev (PaddleOCR 7, Florence-2 8–9), at threshold 9,
in two or more images 5; 11 cases with a wrong number at threshold. 510 reads, no invalid
answers or refusals, 517 s with 6 workers, 378,420 input and 82,825 output tokens (about
USD 0.08 at list price). Below the 12/17 mark, in the 10–11 band: Stage 2 is next. One
last reader check (medium reasoning, `--upscale 2`) was fixed beforehand: 12 or more and
Stage 2 uses those settings, 11 or fewer and it uses the cheaper ones. It is a second try
on the same 17 addresses, so weaker evidence than a first pass.
Result: 11/17 (at threshold 9, two or more images 4; 10 cases with a wrong number at
threshold), 759,900 input and 151,819 output tokens, about USD 0.15. Stage 2 therefore
uses low reasoning at native size.

**Stage 2 while 402 cannot reach the gateway** (`core.street_transfer`): 402 captures with
`street_capture --skip-reading` and `pack`s the images into a zip where each is named by
its SHA-256 (no coordinates, labels, ids, dates or grouping); the PC `read`s them through
the gateway (resumable) into a readings file; 402 `merge`s the readings into a copy of the
manifest for `street_eval`. `merge` refuses while any image has no reading, unless
`--allow-unread N` accepts up to N images the gateway keeps refusing, stored as read with
nothing found (this can only lower a score). On the Stage 2 run 1 of 2,891 images was
refused twice with HTTP 400 `invalid_request_error`; it looked like a normal 640 px photo,
so a provider content filter is the likely cause. The readings
file holds the numbers read: never paste it, and delete it and the zip afterwards.

**Stage 2 result (2026-12-02): failed.** Capture on 402: 44 of 47 rows (3 had no
panorama within 45 m, none of them confirmed), 2,891 images, about EUR 18.64. Reading
through the gateway on the PC: Luna, low reasoning, native size, 2,890 images read, 1
refused (counted as read with nothing found), 2,144,380 input and 323,435 output tokens
(about USD 0.38). `street_eval` on the 17 confirmed rows:

- `label_read` 11/17 (Stage 1 on the old capture: 10 low, 11 medium). Five viewpoints
  instead of one barely changed what is readable.
- Label plate localised within 6 m of the target: 6/17; within 20 m: 9/17.
- Default rule 6m/2m/1cam: 6 answered, 2 correct, 4 wrong. Gate: at least 10 correct
  and at most 1 wrong. No rule in the grid gets above 4 correct on these rows, and
  every one-camera rule is wrong at least as often as right. Two-camera rules answer 1
  row (correct) with a margin of 2 m or more, and 2 rows (1 wrong) with no margin.
  Inference never fired.
- All 44 rows: `label_read` 26; default rule 16 answered, 7 correct, 9 wrong; the best
  one-camera rule is still 45% wrong. Agreement: all three sources agree on 6, reading
  alone on 8, the eval abstains on 28 (14 ambiguous, 7 no plates, 7 none near).

Reading: the number is in the pixels for about 60% of addresses (26/44), so even a
perfect choice of plate could barely reach the Stage 3 floor of 50% answered. The
choice is the failure: with door spacing of a few metres, the target coordinate and a
one-camera bearing cannot say which read plate is the target's, and two cameras rarely
see the same plate. Per the Stage 1 rule ("if not, the ceiling is real"), Street View
Static reading does not meet the production gate; no rule was tuned on these rows.

**Stage 2 preview (no spend), then capture:**

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.street_capture C:\dnd\eval\n3\dev.xlsx --output C:\dnd\data\eval\street-capture --max-addresses 47 --reader gemini
```

Review the printed cap, then add `--confirm-spend`. Then:

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.street_eval C:\dnd\data\eval\street-capture\manifest.json --address-db C:\dnd\data\address\ine-pt-2023.sqlite
```

The first 17 rows of `n3\dev.xlsx` are the confirmed rows; `street_eval` reports
`visible` and `registry` categories separately.

## Out of scope

- Human labelling and verification mode (ruled out by the user).
- Historical panoramas, panorama tiles outside the Static API, or any scraping.
- Changing the sweep default or any contract before Stage 3 passes.
- Resolving Google's terms question; it is recorded, not decided, here.
