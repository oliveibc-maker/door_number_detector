# Plan: the worker-count trial (WP5)

Created: 2026-12-22. Audience: the user, who decides and runs the paid steps, and a coding
agent that later builds the small code in "Build first". Follows WP5 in
`docs/agents/application-plan.md` and the driver `core/street_driver.py`. **Draft: nothing
here is agreed until the user says so.** Decisions that are the user's are marked
**Decision**. No paid or live call is made by whoever writes or builds this; the user runs
the arms, each on their own go.

## The question

How many workers can run side by side before a service slows down or refuses? Today one
worker takes about 45 seconds per record (40 in the confirmation, 49 in the pilot). The
application plan counts 10 days for 1.13 million records with 50 workers, which only holds
if nothing between the workers and the world gives way at 50. Nothing has been measured
above 1.

What one worker asks of the services, from the confirmation (169 records, 1,474 gateway
calls, 25.9 million gross input tokens, 1,240 Street View images, 339 aerial photographs,
169 road maps) at 45 seconds a record:

| Per second | 1 worker | 8 workers | 16 workers | 50 workers |
|---|---|---|---|---|
| Gateway calls | 0.19 | 1.5 | 3.1 | 9.7 |
| Gross input tokens (cached ones included) | 3.4 thousand | 27 thousand | 54 thousand | 170 thousand |
| Street View images | 0.16 | 1.3 | 2.6 | 8.1 |
| Aerial photographs (DGT) | 0.044 | 0.36 | 0.71 | 2.2 |
| Road maps (Google) | 0.022 | 0.18 | 0.36 | 1.1 |
| Memory, if a worker holds 120 to 250 MB (116 MB measured after import, none under load yet) | 0.1 to 0.25 GB | 1 to 2 GB | 2 to 4 GB | 6 to 12 GB |

Four things can be the limit, and each has a different remedy:

1. **The gateway**: a requests-per-minute or tokens-per-minute limit on the key, or a cap
   on parallel connections. It is shared company infrastructure, so a burst may also
   disturb other people.
2. **Google**: per-minute quotas of the Street View and Maps APIs on the project's key.
3. **The DGT aerial service**: a public service with no stated limits; D5 of the
   application plan already asks whether 4 million requests are acceptable.
4. **The machine**: this PC has 7.7 GB of memory, about 3.6 GB free while two other jobs
   run, and 14 cores. 50 workers would need 6 to 12 GB, more than it has free.

## Before the trial (free, nothing sent)

- **P0a, the gateway's owners**: the key's limits (requests and tokens per minute, whether
  cached tokens count toward them, parallel connections), the largest number of workers
  they accept, and a good time of day. This is also where D1, the price, comes from.
- **P0b, Google**: the per-minute quotas of the project in the Cloud console (Street View
  Static, Maps Static).
- **P0c, DGT**: nothing to ask for a trial of a few hundred requests; D5 stays open for
  the full job.

**Decision:** who asks the gateway's owners, and whether the trial waits for the answer.
A wrong guess about a shared gateway is the costliest failure here, so the plan waits.

## Built first (2026-12-22; small code, no change to what the model sees)

Without it the trial shows that something is slow, not what. Two additions, with tests and
no paid call. Both are in place; **T1 is decided: yes.**

1. **Waiting time per service in the ledger.** The agent adds the time spent waiting, in
   milliseconds, next to the counts it already keeps: `gateway_wait_ms` around each
   successful `reader.chat`, and `street_view_images_wait_ms`, `google_road_maps_wait_ms`,
   `aerial_maps_wait_ms` around each fetch in `Store.image` that is not served from the
   folder (a fetch that fails is timed too, which is the signal of a service that refuses).
   A retry's backoff is inside the wait, so a throttled service shows as a longer mean
   wait. `run_summary`, and so `street_driver merge` and `status`, print the mean wait per
   request of each service as `mean_wait_ms_per_request`. A resumed folder of an earlier
   run would understate it, which is why every arm has a new folder.
2. **`--limit N` on the driver**, as the agent has, so that an arm takes the first rows of
   the sheet.

## The trial

**Rows.** The 169-row confirmation sheet, `blind-sheet-confirm.xlsx` in the Windows
Downloads folder. Those rows are used up for any scoring, nothing is scored here, and no
reserve (`n4` and `n6` holdouts) is touched. Arm A takes its first `8 x N` rows, so the
arms share their first rows and each worker has the same kind of work. The flags are the
confirmation's: `Core: Claude Sonnet 5.5`, medium reasoning, 25 views,
`--address-db`, no `--geocode`, so the load on each service is the real one.

**Arms**, one after another, each in its own folder, each on the user's go after reading
the one before:

| Arm | Workers | Rows | About | Street View | Gross input tokens | Gateway calls |
|---|---|---|---|---|---|---|
| A1 | 1 | 12 | 9 min | EUR 0.56 | 1.8 million | 104 |
| A2 | 2 | 16 | 6 min | EUR 0.75 | 2.5 million | 139 |
| A3 | 4 | 32 | 6 min | EUR 1.50 | 4.9 million | 278 |
| A4 | 8 | 64 | 6 min | EUR 3.00 | 9.8 million | 557 |
| A5 | 16 | 96 | 5 min | EUR 4.50 | 14.7 million | 835 |
| A6 | 1, the rows of A1 again | 12 | 9 min | EUR 0.56 | 1.8 million | 104 |

A6 brackets the trial: if A1 and A6 differ, the services drifted during the hour and the
ratios below are not read. Without A5, 136 records: about EUR 6.4 Street View, 21 million
gross tokens, about 40 minutes. With A5, 232 records: about EUR 10.8, 36 million, about 45
minutes. That is the size of the pilot (200 records, 29.7 million tokens, EUR 9.11). The
gateway's price is not known (D1), and cached tokens cost less than the gross count.
Worst case, every record taking all 25 views: 5,800 images, EUR 37; the confirmation's
real figure was EUR 0.047 a record.

**A5 is not part of the first go.** 16 workers may need 2 to 4 GB beside two other jobs; it
runs only after A4 passes, with the memory of A4 read first, and on its own go.

**Commands** (the user runs them; the first line of each arm without `--confirm-spend`
prints the plan and sends nothing):

```sh
export PYTHONPATH=src
SHEET=$(ls /mnt/c/Users/*/Downloads/blind-sheet-confirm.xlsx | head -1)
DB=$HOME/dnd-eval-envs/address/ine-pt-2023.sqlite
WT=$HOME/dnd-eval-envs/h2
drive() { nice -n 10 uv run --locked --no-sync python -m door_number_detector.core.street_driver "$@"; }

# A1 (workers 1, rows 12); A2 (2, 16); A3 (4, 32); A4 (8, 64); A5 (16, 96); A6 as A1
drive run "$SHEET" --output $WT/wt-a1 --workers 1 --limit 12 --address-db $DB \
  --model "Core: Claude Sonnet 5.5" --max-input-tokens 4000000 --confirm-spend
drive status $WT/wt-a1
```

`nice` makes the workers yield to the other jobs on this PC. `--max-input-tokens` is per
worker and counts gross tokens: a worker expects 0.9 to 1.8 million (6 to 12 records), so
4 million is two to three times that. A normal run never meets it, because a worker that
stops on the cap counts as an error and fails the arm; a runaway stops, and no arm can
use more than `N x 4 million`.

**Watch while it runs**, from a second terminal, nothing that touches the other jobs:
`free -m` and `uptime` before and during A3 and A4, and the workers' memory
(`ps -eo rss,args | grep '[c]ore.street_agent run'`; the first number is kilobytes). Press Ctrl-C in the
driver's terminal to stop: each worker finishes its record and ends.

## What is read after each arm

From `street_driver status` and `merge` of the arm's folder (counts only): records done,
the wall time the driver printed, and the mean wait per request of the gateway, Street
View, road map and aerial photograph; from the logs, how any worker ended (`shard-*/run.log`
holds the plain reason: a gateway error with its HTTP status, or a Google error such as a
refused key or quota); from the process list, the memory of one worker. Per arm also the
records per hour, and whether the counted share is in the confirmation's range (a loose
check for gross breakage only: 12 to 96 rows say nothing about accuracy).

## Rules, fixed before any arm runs (the user may change them before A1)

An arm **passes** when all hold:

1. No worker ended with an error: no gateway status after the retries (429, 5xx), no
   Google quota or key error, no `AgentError` from a map service.
2. For each of the four services, the mean wait per request is at most **1.25 times** the
   baseline, the mean of A1 and A6. The baseline is valid only if A1 and A6 agree within
   15% for every service; otherwise the services drifted, the ratios are not read, and a
   second N=1 arm is run.
3. Records per hour are at least **0.7 times** `N x` the baseline's. The shortfall that
   ramp-up and the last worker's tail alone cause is about 10% to 20%, so this is a net,
   not the main gate.

Then: go to the next arm only if the arm passes and the user says go. **N\*** is the largest
N that passed. A failed arm is reported as it is, the next arm does not run, and nothing is
tuned on these rows. The result is "measured up to N\*"; it is not extrapolated: a limit
that bites at 40 workers is invisible at 16, so the 50-worker figure of the application
plan stays unproven until an arm at that size has passed.

## What the result decides

- **N\* is reached by the first service that gives**, which names the remedy: a gateway
  limit asks for a higher quota or a rate-limited queue; Google asks for a quota raise; the
  DGT service asks for D5 or a local copy of the photographs; memory asks for a bigger
  machine.
- **The time of the job** is `records x 45 s / N*`: with N\* = 8 that is about 74 days for
  1.13 million records, with 16 about 37, with 50 about 12. The business can then judge
  whether it is worth running, or for how many records.
- **A second trial, T2**, at 32 and 50 workers, only if N\* = 16, on a machine with the
  memory, on rows from a second sheet (the pilot's `n6` dev rows are an option, 200 rows),
  and after the gateway's owners agreed to that size.

## Decisions for the user

| # | Decision | Recommendation |
|---|---|---|
| T1 | Build the two additions before the trial | Done, 2026-12-22. |
| T2 | Ask the gateway's owners first | Yes, and wait for their reply. |
| T3 | Rows: the confirmation sheet, reused, with nothing scored | Yes. It spares the reserves. |
| T4 | The rules above (1.25 times, 15%, 0.7, A1 and A6 brackets) | Change them now or accept them. |
| T5 | Arms up to A4 (8 workers) first, A5 on its own go | Yes, given the memory of this PC. |
| T6 | Run here, under `nice` | Yes for A1 to A4. A5 and T2 need a closer look at memory. |

## After the trial

Record the arms' counts, N\*, and which service gave, in `docs/agents/application-plan.md`
under WP5, and update its "Time" row. Delete the arm folders and any copied sheet from
`~/dnd-eval-envs/h2` (they hold real coordinates and images) once the counts are recorded.
