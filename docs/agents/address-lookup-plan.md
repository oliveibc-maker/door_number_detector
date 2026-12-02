# Plan: door numbers from address data, with Street View as evidence

Created: 2026-11-24. Audience: the implementing agent and the user on 402.
Follows `docs/agents/ocr-coverage-plan.md` ("Decision (2026-11-19)").

## Why

Street View alone reads the registry number at all for about 8–12 of 17 dev
addresses and answers correctly for 4. The output must stay autonomous: from
coordinates only, with no registry number as input and no human review.

Public address data gives the door numbers that exist near a coordinate:

| Source | Numbered points | Notes |
|---|---:|---|
| OpenStreetMap Portugal (Geofabrik, 2026-11-23) | 607,522 address objects | Patchy: half of the 308 municipalities have addresses for ≤ 5.5% of mapped buildings; 117 have fewer than 100. Not used. |
| INE Base Nacional de Moradas, EU GISCO copy `ADR_PT.gpkg` (2023-04) | 2,550,614 of 3,566,025 points | 72% of points carry a door number (Algarve 47%, Norte 75%, Azores 84%). One point per address; mainland and islands. |

INE's own download (`inspire.ine.pt`) was in maintenance on 2026-11-18 and
2026-11-24; the GISCO copy is the same INSPIRE dataset, two years older. The
data is INE's, CC BY 4.0: attribute "Fonte: INE, Base Nacional de Moradas".

Half of all numbered INE points have a differently numbered point within 14 m
(a quarter within 9 m). A lookup therefore works only if registry coordinates
lie within a few metres of the door point; that is what Route 1 measures.

## Tools (done, no network calls, counts only)

- `core.address_points SOURCE.gpkg --output DB`: converts the GeoPackage to a
  188 MB SQLite file indexed by grid cell (about 20 s). Output must be outside the
  repository. Lookup takes under 1 ms.
- `core.lookup_eval WORKBOOK --address-db DB` (Route 1): for rows with one
  registry number, reports how far the nearest point and the point carrying the
  label are, how often the label is the nearest number, and answered/correct/wrong
  for a grid of rules: nearest point within 5–30 m, no differently numbered point
  within a 0–10 m margin of it.
- `core.candidate_eval MANIFEST --address-db DB` (Route 2): restricts Street View
  readings to the numbers of points within 30 m of the target. Rules: `lookup`;
  `ocr_candidates` (the nearby number read in most frames); `ocr_candidates_2plus`
  (read in 2+ frames); and both OCR rules falling back to the lookup. Uses
  recorded OCR, or `--rerun-ocr --allow-image-files [--reader ...]` on stored
  images (needed for grid manifests, which have no recorded OCR).
- `core.grid_capture SOURCE --output DIR --aim-addresses DB` (Route 3): aims FOV 20
  views at pitch 0 and 10 at the 4 address points nearest the target, from the
  recorded camera and its 2 recorded neighbouring panoramas. FOV 20 is about the
  panorama's native resolution; FOV 10–15 views are upsampled. Headings from one
  camera less than 7° apart are merged. At most 24 images per case; the preview
  prints the cost.

## Steps on 402 (USER; share summary JSON only)

Copy `ine-pt-2023.sqlite` from the dev box (`~/dnd-eval-envs/address/`) to
`C:\dnd\data\address\`, and deploy the source bundle that contains this plan.
The file was built from `ADR_PT.gpkg` with `core.address_points`; SHA-256
`5a01a46c568b779dafb251c0f0c127c6eb31e295e04bb8d030d392a1badc4bbd`.

**One command (preferred):** `scripts\windows\address_plan.bat` runs R1a, finds
the GEO_DB server if `SRC_DB_SERVER` is unset, runs the R1b extract and lookup, and
previews R3, asking before any spend. It tries local SQL Server instances, ODBC
data sources, and SSMS / Azure Data Studio history with the Windows login and one
`SELECT TOP (1)`. It adds the server it finds to `.env`, keeping a backup in
`.env.before-address-plan`. It writes counts only to
`C:\dnd\eval\address-plan-results.json`. On 2026-11-24 `.env` on 402 had no
`SRC_DB_*` settings, so the extract had connected to the local default instance
and failed.

The steps below are the same commands, one at a time.

**R1a — Lookup on the 17 dev rows (no spend):**

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.lookup_eval C:\dnd\eval\dev.xlsx --address-db C:\dnd\data\address\ine-pt-2023.sqlite
```

**R1b — Lookup on the larger dev set (bounded query, no Street View spend).**
Run the N3 extract from `docs/agents/discovery-search-plan.md` (already
authorized; preview first, then `--confirm-query`), then:

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.lookup_eval C:\dnd\eval\n3\dev.xlsx --address-db C:\dnd\data\address\ine-pt-2023.sqlite
```

Do not run it on `holdout.xlsx` until a rule is chosen.

**R2 — Address candidates on the stored captures (no spend).** Dev uses
recorded OCR (seconds); the grid reruns PaddleOCR (about 3 minutes):

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.candidate_eval C:\dnd\data\eval\dev-capture\manifest.json --address-db C:\dnd\data\address\ine-pt-2023.sqlite && %USERPROFILE%\py311\python.exe -m door_number_detector.core.candidate_eval C:\dnd\data\eval\grid-capture\manifest.json --address-db C:\dnd\data\address\ine-pt-2023.sqlite --rerun-ocr --allow-image-files
```

**R3 — Aimed capture of the 17 dev cases (paid; needs approval).** Preview:

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.grid_capture C:\dnd\data\eval\dev-capture\manifest.json --output C:\dnd\data\eval\aimed-capture --aim-addresses C:\dnd\data\address\ine-pt-2023.sqlite --max-images-per-case 24
```

Expect at most 17 × 24 × EUR 0.0064 ≈ EUR 2.61. Only after reviewing the
preview, add `--confirm-spend`. Then evaluate it both ways:

```cmd
cd /d C:\dnd\repo && %USERPROFILE%\py311\python.exe -m door_number_detector.core.ocr_eval C:\dnd\data\eval\aimed-capture\manifest.json --allow-image-files --summary-only && %USERPROFILE%\py311\python.exe -m door_number_detector.core.candidate_eval C:\dnd\data\eval\aimed-capture\manifest.json --address-db C:\dnd\data\address\ine-pt-2023.sqlite --rerun-ocr --allow-image-files
```

## Results on 402 (2026-11-24)

R1a, lookup on the 17 dev rows: an INE point with the label lies within 50 m for
11/17 rows (within 5 m for 7, within 10 m for 10); when present it is a median
4.5 m (p90 9.0 m) from the registry coordinate. The label is the nearest number
for 8/17. Rules: ≤ 5 m, margin 3: 4 correct, 1 wrong; ≤ 10 m, margin 0:
7 correct, 3 wrong; ≤ 15 m, margin 0: 7 correct, 6 wrong. The best Street View
pipeline gave 4 correct, 1 wrong.

R2, address candidates on stored captures (lookup ≤ 15 m, margin 0): dev,
`lookup` 7 correct / 6 wrong, `ocr_then_lookup` 8 / 5; grid, both 4 / 3. The label
is among the candidates within 30 m for 11/17 dev and 6/10 grid cases.

So far the lookup alone matches the best Street View result at no cost, and stored
Street View evidence adds at most one case. Seventeen rows cannot test the 5% gate;
R1b decides.

Diagnostics (v12, same 17 rows): all 3 wrong nearest points are on the same INE
street and postcode as the label point, so street or postcode matching would not
remove them; the wrong answers are adjacent doors. Of the 6 labels without a point
within 50 m, 1 exists with another suffix; INE lacks the other 5 near the point.

R3, aimed capture (2026-11-24, 290 images, EUR 1.856): FOV 20 views aimed at the
4 nearest INE points from the main and 2 neighbouring cameras read the label in
only 2/17 cases (`ocr_eval`), against 7/17 for the dev capture. `candidate_eval`:
`lookup` 7 / 6, `ocr_2plus_then_lookup` 8 / 5 — the same one-case gain as the
stored captures. Route 3 fails its rule; do not extend it to the N3 set.

R1b was not run: `.env` on 402 has no `SRC_DB_*` settings, and the one server
candidate found on 402 (the local instance) refused the login (28000).

R1b, lookup on the N3 dev set (2026-11-24, v15): 144 scored rows (17 base + 127
new; 109 extracted rows dropped because their registry number is not a single door
number); holdout 29 rows, unused. No numbered INE point within 50 m: 29/144. An INE
point with the registry number within 50 m: 69/144 (within 10 m: 58); it is the
nearest number for 62/144. When present it is a median 6.1 m (p90 10.6 m) away.

| Rule (nearest within, margin) | Answered | Correct | Wrong | Wrong share |
|---|---:|---:|---:|---:|
| 5 m, 0 m | 37 | 26 | 11 | 30% |
| 10 m, 0 m | 81 | 54 | 27 | 33% |
| 10 m, 10 m | 31 | 19 | 12 | 39% |
| 15 m, 0 m | 97 | 59 | 38 | 39% |

Diagnostics: the registry number is missing from INE within 50 m for 75/144 rows
(10 of them exist with another suffix). Only 7 rows have the registry number nearby
but a different nearest point (6 on the same street, 7 with the same postcode).
So most wrong answers are not neighbour confusion: INE and the registry disagree
about the number at that location, and margins do not help.

**Route 1 fails its rule** (wrong share ≤ 5% at ≥ 50% answered): every rule is at
30–40% wrong. Which source is right in the disagreements is unknown; the registry
label is the only reference here.

## Decision rules (fixed before the runs)

- **Route 1 is the main method** if, on R1b (at least 100 scored rows), a rule
  answers at least half the rows with wrong answers ≤ 5% of those answered.
  Then pick the rule, confirm it once on `holdout.xlsx`, and plan application
  integration (a new data file under `APP_DATA_DIR`, no new dependency).
- **Route 1 needs help** if the label is within 30 m for most rows but rarely the
  nearest: coordinates are offset from door points. Route 2/3 evidence then
  decides between nearby candidates.
- **Route 2 helps** if an OCR-then-lookup rule has more correct answers than
  `lookup` without more wrong ones, on dev and grid combined.
- **Route 3 helps** if the aimed capture reads the label (`ocr_eval` `label_read`)
  in more of the 17 dev cases than the dev capture (7) and the FOV 15 grid
  together (8), or raises Route 2's correct answers without more wrong ones.
  Only then capture aimed views for the N3 dev set (≤ 200 × 24 × 0.0064 = EUR 30.72,
  separate approval).
- `label_in_candidates` bounds Routes 2 and 3: addresses whose label has no
  point within 30 m cannot be answered by them.

## Out of scope

- Changing the application's detection path before a rule passes.
- Using OpenStreetMap addresses (too patchy) or registry numbers as input.
- Street matching: `SGM_PORTA` rows carry `ID_RUA` but no street name here. If
  Route 1 is close to passing, matching INE `thoroughfare` to the registry street
  is the next refinement.
