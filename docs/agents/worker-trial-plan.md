# Plan: the worker-count trial (WP5)

Created: 2026-12-22. Audience: the user, who decides and runs the paid steps, and a coding
agent that later builds the small code in "Built first". Follows WP5 in
`docs/agents/application-plan.md` and the driver `core/street_driver.py`. **Status: the trial ran
on 2026-12-22 (arms A1 to A6, results below). T2, the gateway owners' questions, and D5, the DGT
service, stay open.** Decisions that are the user's are
marked **Decision**. No paid or live call is made by whoever writes or builds this; the
user runs the arms, each on their own go, and A5 on its own go after A4.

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

1. **The gateway.** The user was told its only limit is a $200 token budget. The probes of
   2026-12-22 (below) show token limits as well: 500,000 tokens and 500 requests per 60
   seconds on the model, and a team-member limit of 1,000,000 tokens whose period is not
   given. The team-member counter counts tokens read from the cache in full. A worker sends
   about 205 thousand gross tokens a minute, so if that period is a minute the limit allows
   about 5 workers. The gateway is shared company infrastructure, so a burst may also
   disturb other people.
2. **Google**: per-minute quotas of the Street View and Maps APIs on the project's key.
3. **The DGT aerial service**: a public service with no stated limits; D5 of the
   application plan already asks whether 4 million requests are acceptable.
4. **The machine**: this PC has 7.7 GB of memory, about 3.6 GB free while two other jobs
   run, and 14 cores. 50 workers would need 6 to 12 GB, more than it has free.

## Before the trial (free, nothing sent)

- **P0a, the gateway: probed 2026-12-22** (T8 and a two-call cache probe, about $0.053 in
  all; the counts are in `cost-header-probe-2026-12-22.json` and
  `cache-limits-probe-2026-12-22.json` in `~/dnd-eval-envs/h2`).
  - **It prices the model at the list price.** The cost it reports for a call equals the
    list-price estimate to the digit, cache reads at $0.10 and writes at $2.50 per million.
    D1 is answered.
  - **The key's spend reads about $40** (39.96 and 40.01 in two answers; its servers lag
    each other). The key's maximum budget is not in the headers, so the $200 is the user's
    word, not confirmed here. The five Sonnet runs (513 records) therefore cost at most
    about $0.08 a record, and the uncached $0.33 is excluded.
  - **Token limits.** The 500,000 per 60 seconds counter read 499,900 after calls of 218
    and of 20,000 tokens alike, so it does not follow our tokens as far as the header shows;
    whether it is enforced is unknown. The team-member counter (1,000,000) dropped by
    20,079 on a call of 20,088 tokens, 20,042 of them read from the cache: cached tokens
    count in full. The pilot's 30 million tokens in 2.7 hours drew no refusal, so the team
    limit is not 1 million an hour.
- **P0b, Google**: the per-minute quotas of the project in the Cloud console (Street View
  Static, Maps Static).
- **P0c, DGT**: nothing to ask for a trial of a few hundred requests; D5 stays open for
  the full job.

**Decision (T2), reopened:** ask the gateway's owners the period of the team-member limit,
whether it and the 500,000 limit are enforced, and whether they can be raised. The trial need
not wait: A1 to A3 stay under the team-member limit even if its period is a minute (see
"Load on the token limits"), and A4 is where it would show, which is what the arm is for.
A refusal that outlasts the retries ends a worker and fails the arm under rule 1.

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

| Arm | Workers | Rows | About | Street View | Gross input tokens | Gateway calls | Gateway, at list price, with the cache to without |
|---|---|---|---|---|---|---|---|
| A1 | 1 | 12 | 9 min | EUR 0.56 | 1.8 million | 104 | $1.2 to $3.9 |
| A2 | 2 | 16 | 6 min | EUR 0.75 | 2.5 million | 139 | $1.7 to $5.2 |
| A3 | 4 | 32 | 6 min | EUR 1.50 | 4.9 million | 278 | $3.3 to $10.4 |
| A4 | 8 | 64 | 6 min | EUR 3.00 | 9.8 million | 557 | $6.7 to $20.9 |
| A5 | 16 | 96 | 5 min | EUR 4.50 | 14.7 million | 835 | $10.0 to $31.3 |
| A6 | 1, the rows of A1 again | 12 | 9 min | EUR 0.56 | 1.8 million | 104 | $1.2 to $3.9 |

A6 brackets the trial: if A1 and A6 differ, the services drifted during the hour and the
ratios below are not read. Without A5, 136 records: about EUR 6.4 Street View, 21 million
gross tokens, about 40 minutes. With A5, 232 records: about EUR 10.8, 36 million, about 45
minutes. That is the size of the pilot (200 records, 29.7 million tokens, EUR 9.11).
Worst case on Street View, every record taking all 25 views: 5,800 images, EUR 37; the
confirmation's real figure was EUR 0.047 a record. Street View is Google's bill and is
not part of the $200. Costs of the gateway's tokens are in "Cost at the list price" below.

**A5 is not part of the first go.** 16 workers may need 2 to 4 GB beside two other jobs; it
runs only after A4 passes, with the memory of A4 read first, and on its own go.

**Load on the token limits**, at about 205 thousand gross tokens a minute per worker
(cached tokens counted in full), against a team-member limit of 1.0 million and, if it
were enforced, a model limit of 0.5 million: A1 0.2 million, A2 0.4, A3 0.8, A4 1.6, A5 3.3.
If the team limit is per minute and enforced, A4 is the first arm to exceed it, so N\*
would be about 4. Requests are not near their limit: 12 a minute a worker, so 186 at 16
workers against 500.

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

## Cost at the list price

The gateway prices the model at Anthropic's list price for Claude Sonnet 5.5, as its own
cost header showed on 2026-12-22: $2 per million input tokens, $10 per million output
tokens, $0.10 per million read from the cache, and $2.50 per million written to it (5-minute
writes; the gateway billed both as listed). Per record: 153 thousand gross input tokens and about 2 thousand output
tokens (the pilot: 0.39 million over 200 records, reasoning included).

- **With the cache, as the probe showed it works** (each call reads the call before and
  writes only what is new): about 125 thousand read and 29 thousand written, which is
  $0.012 + $0.072, plus $0.020 of output, **about $0.10 a record**. The split comes from a
  model of the growing conversation (6.5 thousand tokens to open, about 2.9 thousand more
  per view), not from a measurement; the first arm measures it (`merge` prints
  `input_tokens_by_cache`).
- **Without any caching:** 153 thousand at $2 plus the output, **about $0.33 a record**.

At those figures: the trial without A5 (136 records) costs about **$14**, or $44 without
the cache; with A5 (232 records) about **$24**, or $76. The key's spend, about $40, bounds
the five Sonnet runs so far (513 records) at about $0.08 a record, below the model's $0.10.
$200 buys about 1,900 records with the cache and about 610 without. The 1.13 million records of the application
plan would cost on the order of $117,000 with the cache: the budget decides how many
records can be afforded, the number of workers only how fast they run.

## What is read after each arm

From `street_driver status` and `merge` of the arm's folder (counts only): records done,
the wall time the driver printed, and the mean wait per request of the gateway, Street
View, road map and aerial photograph; from the logs, how any worker ended (`shard-*/run.log`
holds the plain reason: a gateway error with its HTTP status, or a Google error such as a
refused key or quota); from the process list, the memory of one worker. Per arm also the
records per hour, and whether the counted share is in the confirmation's range (a loose
check for gross breakage only: 12 to 96 rows say nothing about accuracy).

## Rules, fixed before any arm runs (accepted by the user, 2026-12-22; they may still change before A1)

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

**Spend ceiling (accepted by the user, 2026-12-22):** the trial stops when its tokens,
costed at the list price, reach **$30**. The key's spend header lags between the
gateway's servers, so after each arm the dollars are worked out from `merge` of every arm run so far: tokens read from the cache
x $0.10, written x $2.50, uncached x $2.00, output (`gateway_output_tokens` in
`paid_requests`) x $10, per million. The next arm starts only if its records, at the
dollars per record measured so far, keep the total under the ceiling. If the cache does
not work as the probe showed, the first arm shows it (about $0.33 a record, not $0.10),
and this rule stops the ramp before A4. A small addition could print the estimate in
`merge` and `status`; until then it is arithmetic on counts.

## What the result decides

- **N\* is reached by the first service that gives**, which names the remedy: a gateway
  limit asks for a higher quota or a rate-limited queue; Google asks for a quota raise; the
  DGT service asks for D5 or a local copy of the photographs; memory asks for a bigger
  machine.
- **The time of the job** is `records x 45 s / N*`: with N\* = 4 that is about 147 days for
  1.13 million records, with 8 about 74, with 16 about 37, with 50 about 12. The business can then judge
  whether it is worth running, or for how many records.
- **A second trial**, at 32 and 50 workers, only if N\* = 16, on a machine with the
  memory, on rows from a second sheet (the pilot's `n6` dev rows are an option, 200 rows),
  and after the gateway's owners raised the limits to that size.

## Decisions for the user

| # | Decision | Recommendation |
|---|---|---|
| T1 | Build the two additions before the trial | Done, 2026-12-22. |
| T2 | Ask the gateway's owners about the token limits | **Reopened 2026-12-22.** The probes show a team-member limit of 1,000,000 tokens and a model limit of 500,000 per 60 seconds: ask the period, whether they are enforced, and whether they can be raised. The trial need not wait. |
| T3 | Rows: the confirmation sheet, reused, with nothing scored | **Accepted 2026-12-22.** It spares the reserves. |
| T4 | The rules above (1.25 times, 15%, 0.7, A1 and A6 brackets) | **Accepted 2026-12-22.** |
| T5 | Arms up to A4 (8 workers) first, A5 on its own go | **Accepted 2026-12-22**, given the memory of this PC. |
| T6 | Run here, under `nice` | **Accepted 2026-12-22** for A1 to A4. A5 and a second trial need a closer look at memory. |
| T7 | The spend ceiling, $30 at list price, worked out from `merge` | **Accepted 2026-12-22.** Expected $14 to $24, so it leaves room and stops a cache that does not work. |
| T8 | One call to read the gateway's cost header, to see whether it prices the model | **Done 2026-12-22**, with a two-call cache probe: it prices at list ($2 and $10, cache $0.10 and $2.50), and D1 is answered. |
| T9 | After the trial: time a few aerial requests now and later, and re-run A5 | **Timing done 2026-12-22, 15:14 to 15:18**: the aerial service was fast again (see "Results"). The A5 re-run is open: it needs a higher ceiling (about $9.3 against $9.30 left) and a fast service, and it would not by itself tell whether our burst caused the slow spell. |

## Results (2026-12-22)

Six arms ran between 11:34 and 12:48, each in its own folder, on the first rows of the
confirmation sheet, with the confirmation's flags and 4 million gross tokens as the cap per
worker. All six ended with exit 0 and no worker error. Counts only; the arms' folders and
summaries are in `~/dnd-eval-envs/h2` (`wt-a1` to `wt-a6`).

| Arm | Workers | Rows | Seconds | Records an hour | Gross tokens a minute | Gateway at list price | Street View |
|---|---|---|---|---|---|---|---|
| A1 | 1 | 12 | 570 | 75.8 | 162 thousand | $0.89 | EUR 0.49 |
| A2 | 2 | 16 | 520 | 110.8 | 332 thousand | $1.46 | EUR 0.84 |
| A3 | 4 | 32 | 530 | 217.4 | 567 thousand | $2.64 | EUR 1.50 |
| A4 | 8 | 64 | 480 | 480.0 | 1,299 thousand | $5.35 | EUR 3.10 |
| A5 | 16 | 96 | 720 | 480.0 | 1,222 thousand | $9.32 | EUR 4.52 |
| A6 | 1, the rows of A1 again | 12 | 770 | 56.1 | 155 thousand | $1.04 | EUR 0.58 |

Mean wait per request, in milliseconds, and its ratio to A1's:

| Arm | Gateway call | Street View image | Road map | Aerial photo (DGT) |
|---|---|---|---|---|
| A1 | 4,511 | 537 | 278 | 763 |
| A2 | 4,439 (0.98) | 468 (0.87) | 278 (1.00) | 684 (0.90) |
| A3 | 4,455 (0.99) | 553 (1.03) | 276 (0.99) | 730 (0.96) |
| A4 | 4,111 (0.91) | 428 (0.80) | 262 (0.94) | 805 (1.06) |
| A5 | 4,312 (0.96) | 427 (0.80) | 249 (0.90) | 28,443 (37.3) |
| A6 | 4,527 (1.00) | 411 (0.77) | 224 (0.81) | 6,530 (8.56) |

**Verdicts under the accepted rules.**

- **A2, A3 and A4 pass against A1.** No worker ended with an error, every wait is at most
  1.06 of A1's, and records an hour are 0.73, 0.72 and 0.79 of `N x` A1's (floor 0.70).
  The first two sit close to the floor because each worker has only 8 records and the last
  one runs alone for a while; the waits show no throttling.
- **A5 fails rules 2 and 3**, with the aerial wait at 37.3 times and records an hour at 0.40
  of `N x` A1's. The gateway (0.96), Street View (0.80) and the road map (0.90) were normal,
  and no worker ended with an error.
- **A6 fails the check on the baseline.** The rule needs A1 and A6 to agree within 15% for
  every service. The gateway agrees (1.00). Street View (0.77) and the road map (0.81) were
  faster in A6, which only favours the earlier arms. The aerial photos were 8.56 times
  slower with one worker, 24 requests at about 0.03 a second, 6.5 seconds each. So the
  services drifted, the aerial ratios are not read, and A5's failure cannot be put down to
  the number of workers: the aerial service was slow from about 12:20, during A5, to 12:48
  with one worker, and fast in A1 to A4.

**What the trial establishes.**

- From 1 to 8 workers the work scales with flat waits while the aerial service is fast:
  8 workers gave 480 records an hour against 76 for one, and no service refused or slowed.
- The gateway did not refuse or slow at 1.3 million gross tokens a minute, sustained for 8
  minutes in A4. The 500,000 per 60 seconds and 1,000,000 team-member figures of the
  headers did not act as per-minute caps on gross tokens at that load. The period of the
  team-member limit is still unknown (T2).
- A worker holds 141 to 158 MB; 16 workers peaked at 2.36 GB, with at least 2.77 GB
  available on this PC, and its load average stayed under 4 (the other jobs themselves
  were not examined).
- Cost at list price: $0.075 to $0.097 a record, 83% to 88% of the input tokens read from
  the cache, 47 seconds a record for a worker. The six arms cost $20.70 of the $30 ceiling
  and EUR 11.03 of Street View, for 232 records.
- One Street View camera lookup answered `UNKNOWN_ERROR` in A4; the worker used the
  requested coordinate and went on. It did not recur.

**The aerial service timed afterwards (2026-12-22, 15:14 to 15:18).** It was timed with
one throwaway script, not kept in the repository: 33 requests in three runs, one at a time
with 5 seconds between them, using the agent's own aerial request at zooms 19 and 20, on
public squares in five cities and not on any record's coordinates. No spend.

- The service was fast again: a mean of 0.92 to 0.96 seconds a request in each run, from
  0.77 to 1.46 seconds. A1's mean was 0.76 seconds, A6's 6.5 and A5's 28. This is about 1.2
  times A1's, with a different request mix, so it is not a check against the rules.
- Repeating an identical request was no faster, so the server does not seem to cache.
- On a plain session with no retry, 3 of 22 requests failed within 4 to 10 milliseconds
  with a `ConnectionError`. The text was recorded for only one of them (the second run):
  `RemoteDisconnected`, the server closing a connection the client then reused; the other
  two look the same but were not recorded. The run through the agent's own session, with
  its retry, had 11 of 11 answered. That suggests the retry absorbs this, but the run does
  not show whether it retried, so it is not proved.
- The service had recovered about 2.5 hours after A6. Whether our burst left a lingering
  penalty or the slow spell was independent of us is still unknown, and 33 single requests
  say nothing about 16 workers.

**What it does not establish.**

- **16 workers.** A5 is inconclusive: the aerial service was slow for reasons that may or
  may not have been our burst, and nothing separates the two. The timing at 15:14 found
  the service fast again, which does not tell the causes apart. An A5 re-run when the
  service is fast would show whether 16 workers hold; it would cost about $9.3 and does not
  fit the ceiling with $9.30 left unless the user raises it.
- **Anything above 1.3 million gross tokens a minute** on the gateway.
- **N\*** is therefore "at least 8, measured while the aerial service was fast". A4's pass
  is provisional, because the baseline did not hold for every service; the gateway's did.

**What follows.**

- The weak link is the aerial service, not the gateway, Google or this PC up to 8 workers.
  Its remedy is D5 of the application plan: ask DGT, or hold a local copy of the
  photographs for the areas worked.
- At 8 workers the 1.13 million records take about 80 to 100 days (480 records an hour in
  A4, which includes the short arm's tail, is the slower figure) and cost about $95,000 in
  gateway tokens at list price, if the aerial service stays fast.
- Before the tool runs for days, the aerial service needs either a local copy or a
  retry-and-wait policy that survives a slow spell; today one failed request after five
  tries stops a worker.

## After the trial

Record the arms' counts, N\*, which service gave, and the dollars at list price against what
the key's spend header shows, in `docs/agents/application-plan.md` under WP5,
and update its "Time" row and the cost per record (done, 2026-12-22). Delete the arm folders
`wt-a1` to `wt-a6`, their `wt-a*-summary.json` files and the two probe files
(`cost-header-probe-2026-12-22.json`, `cache-limits-probe-2026-12-22.json`) from
`~/dnd-eval-envs/h2` (the folders hold real coordinates and images), once the user agrees;
the counts are in this document.
