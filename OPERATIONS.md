# Standing operational lessons for long-running scripts

Not data-correctness bugs (see `BUGS.md`) -- engineering-practice lessons
about how this project's own tooling gets built, recorded because they
recur.

## Buffered stdout creates a stuck-vs-slow ambiguity (third occurrence)

Found live during the Phase B annual-XBRL extraction (12,308 documents,
multi-hour run): the log file sat at 0 bytes for the first several minutes
of real, correct progress, because (a) the initial status line lacked
`flush=True` and (b) the periodic progress line only fired every 500
documents -- an 8-10 minute blind window on a run this size. A person
watching the log at minute 4 cannot tell "working normally" from "hung"
without querying the database directly, which defeats the point of having
a log.

**This is the third time this exact ambiguity has shown up across these
projects.** Standing rule from here on, for every long-running script:

- Write progress to a log **file** with `flush=True` on **every** printed
  line, including the very first one -- not just periodic checkpoints.
  Python fully buffers stdout by default when it's redirected to a file
  (not a TTY); nothing appears until an explicit flush, a filled buffer, or
  process exit, regardless of how much real work has happened.
- Periodic checkpoints (e.g. "500 of 12,308 done") are still useful for a
  progress estimate, but are not a substitute for line-level flushing --
  they're too coarse to distinguish stuck from slow within their own
  window.
- Prefer a time-based heartbeat (one line every 30-60 seconds, regardless
  of how many items that represents) over a count-based checkpoint for
  anything expected to run more than a few minutes -- a heartbeat answers
  "is this alive" on a fixed cadence; a count-based checkpoint's answer
  time scales with however slow the run turns out to be, which is exactly
  the thing being diagnosed.

## Resume gap: permanently-failing items are retried forever, not just recovered

The annual-XBRL extraction's resumability (skip any `seq_number` already
present in `fundamentals_xbrl_facts`) is sound for the crash-recovery case
it was built for -- a crash loses at most one in-flight document, confirmed
by design (each document's facts are written and committed before moving
to the next). But it has no memory of a document that errored or came back
empty: those are recorded nowhere, so every future resume of the same job
retries them from scratch.

Safe (no data loss, no incorrect data), but inefficient against a document
that fails for a reason that will never change (permanently malformed
XBRL, a dead link, a genuinely empty filing) -- every resume pays the same
network round-trip for the same permanent failure. Noted, not fixed now;
the fix would be a small "known-bad" log (document id, reason, timestamp)
consulted before each fetch, separate from the fetch_log pattern used for
the price/corporate-actions backfills since this job's resumability
substrate is the fact table itself, not fetch_log (see the exchange that
prompted this note for why that distinction matters).

## A fix applied only where the bug was noticed, not everywhere the same pattern occurs (recurrence count maintained in BUGS.md; see Bugs #2, #7, #9, #12, #18)

*(This parenthetical previously read "(fourth occurrence)" -- correct when
written, immediately after Bug #7, and went stale as Bugs #9, #12, and #18
were later found to be further instances of the same shape. A count written
into a standing rule goes stale by construction; pointing at BUGS.md's own
entries instead of hardcoding a number here is the fix, per
`PROJECT_CONTEXT.md`'s own cross-validated count of 7 as of 2026-11-07.)*

`corporate_actions.py` established, and tested, that NSE's corporate-
actions feed's `isin` field cannot be trusted for company identification
(`resolve_isin_for_actions`, matching by symbol against this project's own
price observations instead). That fix was never checked against the OTHER
NSE feed built around the same `isin` field -- `corporates-financial-
results`, i.e. every fundamentals fact in this warehouse -- which had the
identical defect. It did: 166 of 2,487 companies' fundamentals were
silently orphaned from every join through `isin_lineage`, and every Phase
E factor had been measured on a universe missing them, for months, before
anyone thought to check (BUGS.md Bug #7).

**This meta-pattern recurs across this project and its predecessor
(recurrence count maintained in BUGS.md; see Bugs #2, #7, #9, #12, #18) --
*updated 2026-11-07; previously hardcoded "fourth occurrence" here too,
the same staleness this entry's own title parenthetical just had.*** It is
not carelessness -- each individual
fix was careful, tested, and correct for the case that motivated it. The
failure is that nobody thinks to ask, at the moment a fix is found and
verified, "where else does this exact shape of bug live?" A fix's own
correctness gives no signal that a sibling instance exists elsewhere;
finding one requires a deliberate, separate step that the relief of having
just fixed something makes easy to skip.

**Standing rule from here on: when a bug is fixed, grep the codebase for
the same shape before closing it out.** Concretely, before considering any
bug resolved:
- Name the general shape of the defect in one sentence (here: "a feed's
  own identifier field cannot be trusted and must be re-resolved against
  this project's own observations"), not just the specific instance fixed.
- Grep/search for every other place that shape could plausibly recur --
  every other ingestion path touching a similar external identifier, every
  other module with a structurally similar assumption -- before marking
  the bug closed, not after something else breaks and reveals a sibling.
- If a sibling is found, it is the SAME bug for logging purposes (same
  BUGS.md entry, or an explicit cross-reference), not a coincidentally
  similar new one -- treating it as new hides the fact that the first fix
  should have been searched for siblings and wasn't.

## Angel One rate limiting: the documented limits are not the real constraint

Every module that calls Angel One SmartAPI has independently rediscovered
throttling settings. This section is the one place to check or update them,
so the next module doesn't re-derive this from scratch.

**Published limits** (confirmed live against
`https://smartapi.angelone.in/docs/RateLimit` and `.../docs/Historical`):
`getCandleData` = 3 req/sec, 150 req/min, 5000 req/hour. No documented daily
cap exists for this or any other endpoint used here.

**What we have actually hit is tighter than the documented caps, twice:**
- **2026-10-09**: a rate-limit-shaped error after only ~6 requests in a few
  seconds -- nowhere near 3/sec, 150/min, or 5000/hour.
- **2026-09-30** (`scripts/fibo_download_intraday_top200.py`): the download
  stopped on a rate-limit-shaped error after 502 successful requests in
  roughly 10 minutes -- again well inside every published ceiling.

Neither incident is explained by the documented per-second/minute/hour
numbers. Two readings are both consistent with the evidence and neither is
ruled out: either Angel enforces an undocumented burst limit (tripped by a
short run of requests closer together than the published per-second cap
would suggest), or there is an undocumented cumulative/daily quota that
2026-09-30's ~502-request stop and 2026-10-09's ~6-request stop both sit
under. **Treat the published numbers as an upper bound on what Angel allows,
never as a floor on what will actually succeed.**

**The rule, regardless of which reading is correct:** on a rate-limit error,
back off and retry the *same* request. Never record a failed fetch as a
result -- a chunk/candle/quote that was never actually fetched must come
back as a distinct non-terminal failure (e.g. `FETCH_FAILED`), not as "no
data" or "off," so a later run retries it instead of silently treating a
gap as a checked-and-empty result.

**Current settings** (the reference values -- update here first, then
propagate):
- 0.4s between requests (flat throttle, independent of any rolling-window
  check).
- On a rate-limit-shaped error specifically (`fibo.download.looks_rate_limited`
  -- not on any other error, and not on a token-expiry-shaped error, which
  needs a re-login instead, not a wait): exponential backoff starting at 2s,
  doubling, capped at 30s, up to 5 retries before giving up on that request
  for this run.
- The Angel One instrument/scrip master (`OpenAPIScripMaster.json`, tens of
  MB, does not change intraday) is downloaded at most once per IST calendar
  date and cached to disk; every call that date reuses the cached copy.

**Audit of every module that calls Angel One, against these settings:**

| module | throttle | rate-limit handling | scrip master |
|---|---|---|---|
| `scripts/fibo_morning.py` (`fetch_candle_with_retry`) | 0.4s | matches: exponential backoff 2s->30s, 5 retries, `FETCH_FAILED` on exhaustion, never `SETUP_OFF`/checked | does **not** cache -- calls `fibo.download.resolve_entity_tokens`, which re-downloads the full master on every call (up to 3x in one run: once each from `phase1_setups`, `watch_for_triggers`, `resolve_outcomes`, whenever any setup is active) |
| `scripts/fibo_evening.py` | n/a | n/a | n/a -- never imports or calls Angel One; the daily bar comes from NSE bhavcopy |
| `scripts/snapshot_spreads.py` (spread monitor) | n/a -- one `getMarketData` call per invocation | **does not retry** on a rate-limit error; fails the run and returns a non-zero exit without writing any row, so it does not violate "never record a failed fetch as a result," but it also doesn't back off and retry within the same run the way the stated rule intends | matches: uses `spread_monitor.tokens.resolve_tokens`, cached per IST date |
| `scripts/fibo_download_intraday.py`, `scripts/fibo_download_intraday_top200.py` (bulk historical backfill) | 0.4s, plus a rolling-window self-throttle (140/min, 4500/hour) | **deliberately different, not a bug**: STOPS IMMEDIATELY on the first rate-limit-shaped error rather than backing off and retrying -- a one-shot resumable backfill where stopping costs nothing (the next run picks up every chunk not already logged `ok`), so the chosen tradeoff is "never risk hammering a limited key further" over "retry in place." Still correctly never logs a stopped chunk as done. | does **not** cache -- same `resolve_entity_tokens` call as the morning job, once per run |

**Two things to fix to bring every module into line with the stated
settings:** (1) `fibo.download.resolve_entity_tokens` should cache the
scrip master to disk per IST date, the same way `spread_monitor.tokens`
already does, instead of re-downloading the full master file on every call;
(2) `snapshot_spreads.py`'s single `getMarketData` call has no backoff/retry
at all on a rate-limit error -- it simply fails the run. Neither has been
changed yet; recorded here so the fix is deliberate rather than
rediscovered mid-incident.

## `getMarketData` hard-limits at 50 tokens per call -- undocumented anywhere in this project before now

Confirmed LIVE, 2026-10-12, binary search against the real API while
building `src/options_depth/`: `getMarketData` returns error **`AB4029`
"Tokens max limit exceeded"** for 51 tokens in one call (any mix of
exchanges in the request dict), and succeeds at exactly 50. Not a rate
limit (no backoff fixes it, no `looks_rate_limited`-shaped error) -- a
hard per-call cap, distinct from every throttle/backoff setting in the
section above. `scripts/snapshot_options_depth.py` is the one caller that
chunks for this (`CHUNK_SIZE = 50`, confirmed against the live boundary,
not guessed).

**Audit of every other `getMarketData` call site in this project** (found
by grepping for the literal call, not inferred):

| call site | tokens in that call | margin to 50 |
|---|---|---|
| `scripts/fibo_morning.py` (`confirm_trading_day`) | 1 (Nifty 50 index only) | **48/50 free -- no exposure.** Nothing about this call ever grows with the watchlist; it only ever checks the index. |
| `scripts/snapshot_spreads.py` | `len(token_map) + 1` -- currently 20 symbols (`config/spread_monitor_symbols.txt`) + the Nifty index = **21** | **29 tokens of headroom, UNGUARDED.** Nothing in `snapshot_spreads.py` or `spread_monitor.tokens.resolve_tokens` chunks, checks, or even warns if the config file's symbol count grows past 29 more entries (50 total). At 50+ tokens the ENTIRE call fails with `AB4029` and the run records zero rows, silently, for every symbol -- not a partial failure, a total one, and nothing currently watches for it. Not fixed here (not asked for, and the current 20-symbol research list is a deliberately curated, individually-commented sample, not something likely to silently grow past 29 more entries by accident) -- but flagged with its exact margin so whoever next edits that config file does so knowing the ceiling exists. |
| `scripts/snapshot_options_depth.py` | chunked at 50, by design | n/a -- the one caller built with this limit already in mind. |

## `data/fibo_live/v1/events.jsonl` is tracked in git -- the one deliberate exception to the data/ ignore rule

Every other file under `data/` is gitignored, for a licensing reason: most
of it is NSE market data (bhavcopy, index closes, fundamentals), and this
project does not redistribute that. `events.jsonl` is different in kind,
not just in size -- it is the Fibo live paper-trading system's entire
evidence trail (every evening watchlist, every morning setup/trigger/
outcome, `src/fibo_live/eventlog.py`), which is:

- **this laptop's own paper-trading decisions**, plus a small number of
  prices derived from them for display -- not a redistribution of NSE's
  datasets. The licensing rationale for ignoring the rest of `data/` does
  not apply to it.
- **the forward test itself**, with exactly one copy, on one laptop that
  has already crashed twice in a single week. Losing this file does not
  just lose data -- a forward test that has to be re-logged from scratch
  after a crash is not the same test anymore; a re-logged signal after the
  fact proves nothing about whether it was known before its outcome.
- **made credible by git's own commit timestamps**: a forward test's whole
  claim to being forward (not hindsight re-labeled as foresight) rests on
  the signal having been recorded before the outcome existed. A git commit
  is independent, third-party-timestamped evidence of exactly that, the
  same way the event log's own `ts` field is (`eventlog.py`'s docstring),
  but backed by something other than this one laptop's clock.

**Mechanics**: `.gitignore` un-ignores this one path with a chain of
negation patterns walking back down through every parent directory
(`/data/*` -> `!/data/fibo_live` -> `/data/fibo_live/*` -> `!/data/fibo_live/v1`
-> `/data/fibo_live/v1/*` -> `!/data/fibo_live/v1/events.jsonl`) -- per
gitignore(5), a single negated pattern on a file inside an otherwise-
ignored directory does not work; every ancestor directory has to be
un-ignored and re-ignored in turn. Nothing else under `data/` is affected;
confirmed with `git status` after staging only this one path.

**Both jobs publish the event log.** The morning runner makes a best-effort
push after its run. The evening job validates and reconciles pending appends
before screening, then publishes its new events after processing. If evening
processing fails, the next sync can preserve valid pending events.

Syncing only from the evening job would defeat the whole timestamp
argument above for anything the MORNING job writes -- setup, trigger, and
outcome events. The evening job runs once, after close; the morning job is
what logs a stock going SETUP ON around 09:30 and a trigger firing some
minutes after that, all DURING market hours, with that trade's own outcome
not yet known. If the only sync point were 18:30 that evening, the first
git commit touching that setup event would already postdate its outcome
(resolved by 15:15 the same day) -- at that point git's timestamp proves
nothing a human claiming to have logged it after the fact couldn't also
claim. Committing right after each morning run, instead, gives that setup
a commit timestamp from while the trade was still live -- independent
evidence it really was recorded before the outcome existed, which is the
specific thing a forward test needs and the only reason this sync exists.

Each call stages the file, commits only if something actually changed,
and pushes. Every step is best-effort: a failed `git add`/`commit`/`push`
(no network, no upstream, a hook rejecting the commit, git itself
missing) is logged and the job still exits normally -- this sync must
never be the reason a scheduled run is reported as failed, and a missed
push just means the laptop is carrying one more unpushed commit for next
time, not lost data (the file itself is still safe on
disk; only the off-laptop backup is delayed).

## An ETA built from the throttle sleep alone, not a measured per-item cost -- BUGS.md Bug #4's exact mistake, recurring

**The estimate**: the NIFTY-options backfill (`scripts/backfill_nifty_options.py`)
was projected at ~73 minutes for ~2,676 trading days, built from 12
isolated sample fetches (OPTIONS_HISTORICAL_FEASIBILITY.md) averaging
~0.84s/request, plus the standard 0.8s politeness sleep -- call it
~1.6s/file.

**What actually happened, measured from the real run's own heartbeat
log** (`data/options_history/backfill.log`): a sustained ~9-10s/day
across several consecutive 50-day intervals, no errors, nothing
anomalous -- just slower, by roughly 6x, for the whole run. Projected
total: **~6.5 hours, not 73 minutes.**

**Same mechanism BUGS.md's Bug #4 already named**: "the original ETA had
implicitly assumed the throttle sleep WAS the per-document cost, with no
allowance for real request latency at all." The 12 samples here were
each a single, isolated, spaced-out request (with this assistant's own
processing time as an unplanned extra gap between them) -- not a
measurement of what the SAME archive does to a few thousand back-to-back
requests from the same IP in one sustained run. An isolated-request
timing is not evidence about sustained-throughput timing; Bug #4 already
established this and it recurred anyway because the ETA was built before
re-reading that entry.

**Unconfirmed but worth testing before the next similar job**: Bug #4's
own fix had two parts, and only the throttle-vs-real-cost half of the
lesson was applied here. The other half -- `src/data_layer/prices_nse.py`'s
own equity fetcher (and this new F&O fetcher, `src/options_history/
fetch.py`, which copies its shape) both call bare `requests.get()` per
request, never a reused `requests.Session()`. Bug #4 measured a 6.4x
speedup from exactly that swap, on a different host. This was NOT
re-measured here -- deliberately, to avoid adding a second burst of
parallel load against NSE while the real backfill was already mid-run
against it -- so it is a plausible contributing cause, not a confirmed
one. Worth an isolated measurement (same-host, back-to-back, with vs.
without a shared Session) before the next bhavcopy-scale backfill's ETA
is quoted, rather than assumed fixed or assumed irrelevant.

**The fix for THIS kind of estimate, going forward**: time a real
SUSTAINED sample first -- several dozen consecutive requests against the
actual target, back to back, at the actual intended throttle -- before
quoting an ETA for anything in the hundreds-to-thousands of requests.
A handful of isolated single-shot timings is what produced both this
miss and Bug #4's.

## The Fibo evening job missed its 18:30 run -- NOT a lock conflict with the options backfill, there is no scheduled trigger for it at all

**Hypothesis going in** (the user's own, reasonable given the backfill was
running the entire evening): the options backfill holds a write lock on
the same DuckDB file the evening job needs, so the 18:30 run either
failed or was blocked. **Checked, ruled out**: the backfill writes only
to `data/options_history/options_history.duckdb`
(`src/options_history/db.py::DB_PATH`) -- confirmed live, twice, by
successfully opening `data/warehouse.duckdb` in a separate connection
while the backfill was actively running. No lock contention is possible
between these two files; DuckDB locks per-file, not per-process.

**What actually happened**: `data/fibo_live/scheduler.log` has no entry
at all between the 09:32:34 morning-job run and this incident -- not a
refusal, not an error, nothing. `Get-ScheduledTask` confirms why: **no
Task Scheduler entry exists for `fibo_evening.py` or `fibo_morning.py`,
and never has.** Every run of either script, this entire project, has
been triggered manually. 18:30 did not fail -- nothing was listening
for 18:30 in the first place, and nobody happened to run it by hand that
evening because attention was on the backfill.

**This is BUGS.md Bug #13's exact meta-pattern recurring one layer up**:
Bug #13 found this project has no scheduled ingestion runner of any kind
and that a silent 13-day gap went unnoticed for exactly that reason. The
evening/morning jobs have the identical gap -- they only run when a
human remembers to run them -- and it took exactly one evening of
divided attention to prove it. `fibo_evening.py`/`fibo_morning.py` had no
Task Scheduler entry of any kind at the time this section was written,
despite both having the unattended-logging/never-crash machinery
(`scheduler_support.py`) that ASSUMES something external is triggering
them on a schedule -- fixed below (`FiboEvening`, 2026-10-13) and further
below (morning job moved to GitHub Actions).

**Correction, 2026-10-16**: this section previously claimed `scripts/
snapshot_options_depth.py` already had a real Task Scheduler entry at
the time it was written. Checked against a live `schtasks /query`: that
was false. The only entry that existed for it before today was
`TradeNew_OptionsDepthTest`, a ONE-TIME task (2026-10-12, already fired,
`Next Run Time: N/A`) -- never a recurring schedule. `nifty_depth_log.csv`
confirms this independently: exactly 2 distinct snapshot timestamps, both
on 2026-10-12, nothing before and nothing after until today. A real
recurring task, `TradeNew_OptionsDepth` (weekdays 10:30/12:30/14:30,
runs on battery, does not wake the machine), was created 2026-10-16
evening -- same `schtasks /create /xml` method as `FiboEvening`
(`scripts/_options_depth_task.xml`), verified the same way
(`schtasks /query /tn TradeNew_OptionsDepth /v`).

**Compounding effect, found while fixing it**: by the time this was run
(just after midnight, now the next calendar day), the gap between real
wall-clock "today" and the warehouse's last-ingested date had grown past
`assert_data_current`'s 3-day tolerance, so Bug #13's own staleness
guard correctly refused to run at all -- a second, independent
consequence of the same missed run, not a new bug. Unblocking it needed
a manual bhavcopy ingestion for the missed day before the evening job
would proceed. A scheduled 18:30 trigger would never have let this gap
open far enough to hit that guard in the first place.

**UPDATE, 2026-10-13: fixed for the evening job.** `FiboEvening` now
exists (weekdays 18:30, runs on battery, does not wake the machine, runs
only when logged on, starts in `C:\projects\trade-new`) -- created with
`schtasks /create /tn FiboEvening /xml scripts/_fibo_evening_task.xml`
and verified against its own registered settings with
`schtasks /query /tn FiboEvening /xml`, not just the creation command's
exit status. Full detail: BUGS.md Bug #17 (this gap) and Bug #16 (the
staleness-guard-ordering bug it exposed as a second, independent
consequence). **The morning job still has no scheduled task** -- not
asked for yet, flagged in Bug #17.

## The morning job is moving to GitHub Actions -- ONE owner only, never both

**In progress, 2026-10-13/14.** `scripts/fibo_morning.py` is moving to a
scheduled GitHub Actions workflow (`.github/workflows/`) instead of a
local Task Scheduler entry, so it runs even when the laptop is closed.
This required three prerequisite fixes, all landed:

1. **Explicit IST everywhere on the morning path.** `detect_run_mode`,
   the morning job's own trigger/outcome time-window checks, and
   `append_event`'s `ts` stamp all used to default to the HOST machine's
   local clock (`dt.datetime.now()`/`dt.date.today()`), correct only by
   coincidence because the laptop's OS clock happens to be IST. A GitHub
   Actions runner's clock is UTC. Fixed to compute IST explicitly
   everywhere on this path, verified by a test that fakes a UTC-clock
   host and checks the decisions are still IST-correct (see
   `tests/test_fibo_live_clock.py`, `tests/test_staleness.py`).
2. **No warehouse dependency.** The morning job used to open
   `data/warehouse.duckdb` for two things: a staleness check, and
   resolving each stock's Angel token via `isin_lineage`/`prices_eod`.
   Both are gone -- replaced by `assert_watchlist_current` (did the
   evening job log a `watchlist_run` targeting today, in `events.jsonl`,
   recently enough to trust) and `spread_monitor.tokens.resolve_tokens`
   (resolves straight from the `symbol` already on the watchlist event,
   against Angel's own instrument master -- no DB connection at all).
   NSE price data and the warehouse file itself never need to reach any
   machine running this job that isn't the laptop.
3. **`git pull --ff-only` as the first thing the evening job's `main()`
   does**, before any `append_event` call (`fibo_live/git_sync.py`'s
   `pull_before_appending`) -- so a day the GitHub-Actions-run morning
   job has already pushed commits, the laptop's evening run starts from
   that state before appending its own lines, keeping every push a
   clean fast-forward. Unlike the existing push (best-effort, swallowed
   on failure), this one raises and aborts the run on failure.

Probe workflow (`.github/workflows/probe_github_actions.yml`,
workflow_dispatch only) confirmed, 2026-10-13: Angel One login OK from a
GitHub Actions runner, the IST clock computation correct, outbound email
OK, scrip-master download ~5.5s (no caching needed).

**ONE OWNER RULE, once the real schedule is enabled: `fibo_morning.py`
must never be run on the laptop again.** Both the morning job's own
idempotency (skips anything already logged for today) and the evening
job's pre-run pull assume there is exactly one place committing
`setup`/`trigger`/`outcome`/`notification` events during market hours.
Running it from both the laptop and GitHub Actions on the same morning
does not corrupt anything outright (idempotent skips still apply by
entity+trade_date), but it reintroduces the exact non-fast-forward-push
risk item 3 above exists to eliminate, for no benefit. If the morning
job is ever run manually for debugging, do it with `--date` against a
past date and do NOT let its git_sync push run (or push manually and
reconcile) -- never as a stand-in for a day the schedule already covers.

## The morning job schedule went LIVE 2026-10-16

The manual `workflow_dispatch` run on 2026-10-14 confirmed the job
behaves correctly on a GitHub Actions runner (LIVE mode, watchlist
freshness check OK, 16 stocks fetched, git sync pushed, zero setups).
The `schedule:` trigger itself, though, was never uncommented until
2026-10-16 -- so **2026-10-15 and 2026-10-16 are known gaps**: nothing
ran the morning check on either day. Recorded honestly as two
`session_status`/`MISSED` events in `events.jsonl` (appended, not
backfilled as `SETUP_OFF` for any stock -- a stock whose ORB was never
checked must never be recorded as if it had been). If either morning is
ever replayed from stored 1-minute data, that is a separate run with
`run_mode=REPLAY`, reported as replay evidence, never live evidence.

Three fixes landed before the schedule was uncommented:

1. **Skip-resolved idempotency confirmed, and tested.** `phase1_setups`
   already split resolved rows (a terminal `SETUP_ON`/`SETUP_OFF` already
   logged today) from rows needing a fetch *before* calling
   `resolve_tokens_for_rows` -- a fully-resolved run now makes no Angel
   One call of any kind in that function, not just skips the candle
   fetch. `watch_for_triggers`/`resolve_outcomes` already restricted
   themselves to `setup_on == True` rows and skipped anything with an
   existing trigger/outcome event. `tests/test_fibo_morning_idempotency.py`
   covers all of this, including the actual 16-stock-all-`SETUP_OFF`
   shape of the 2026-10-14 run, with a client stub that raises if
   `getCandleData` is ever called.
2. **ORB fetch throttle raised to 0.8s** (`ORB_THROTTLE_SECONDS`,
   `scripts/fibo_morning.py`) -- the 2026-10-14 run hit rate limits on
   most of 16 stocks (LAURUSLABS exhausted all 5 retries), because every
   ORB fetch happens back-to-back in one burst at the start of the run.
   The trigger-watch and outcome-resolution passes keep the original
   0.4s (`THROTTLE_SECONDS`) -- they are naturally spread across re-runs,
   not one burst. 16 stocks at 0.8s throttle alone is ~12.8s; this is a
   calculated lower bound on the ORB pass's duration, not a measured one
   (no live market session was available to re-run this against) -- see
   this file's own "ETA built from the throttle sleep alone" entry for
   why a throttle-only number is a floor, not an estimate, of real
   per-request latency. Confirm the real figure the next time this job
   actually runs against a live market with several stocks queued.
3. **Git sync commit message now names the job.** `sync_events_log_to_git`
   took a hardcoded "Fibo evening events" message regardless of which job
   called it; it now takes a `job_label` parameter, and the morning job
   passes `"Fibo morning events"` so its own commits are distinguishable
   from the evening job's in `git log`.

## Watchlist freshness was judged by elapsed hours, not by what actually matters

Found before it ever caused a real incident, checking the schedule
ahead of 2026-10-19: `assert_watchlist_current` refused to run unless a
`watchlist_run` targeting today had been logged within the last **36
hours**. A Friday-evening run targeting the following Monday is,
correctly, about **63 hours old** by 09:30 Monday -- the evening job
runs once per trading night by design, so this check would have
refused **every single Monday**, including the real one already queued
up in `events.jsonl` for 2026-10-19.

Fixed by judging the relationship that actually matters instead of
elapsed time: a `watchlist_run` exists whose `target_trade_date` is
today AND whose `as_of_date` is today's own previous trading day
(`previous_trading_day`, `scripts/fibo_morning.py`) -- weekend- and
NSE-holiday-aware, via `data_layer.nse_holidays.is_nse_holiday`. This
still catches the real failure mode the 36-hour check was built for
(BUGS.md Bug #13's meta-pattern -- a multi-day gap in the evening job,
where the logged `as_of_date` is genuinely stale data, not just an
old-looking timestamp), without being fooled by an ordinary weekend.
Verified against the real `events.jsonl`: the already-logged Friday run
for 2026-10-19 (`as_of_date=2026-10-16`) now passes; the old rule would
have refused it. 10 tests, `tests/test_fibo_morning_watchlist_freshness.py`.

**One residual, explicitly flagged gap, not fixed by this change
alone** (closed separately below): `previous_trading_day` falls back to
weekend-only skipping when the NSE holiday calendar can't be confirmed
(`HolidayCalendarMissing`). On a GitHub Actions runner that never had
any holiday calendar at all, a weekday holiday the Friday before a
Monday would have been mistaken for an ordinary trading day, and the
Monday run would have wrongly refused a genuinely fresh watchlist built
from Thursday's data instead. See "Holiday calendar now reaches the
runner" immediately below.

## Durable refusal logging: a refusal is now recorded in events.jsonl, not just printed

**The gap**: every refusal (`assert_watchlist_current` raising, a login
failure, `confirm_trading_day` finding today unconfirmed as a trading
day) was logged only via `log()` -- stdout, plus
`data/fibo_live/scheduler.log`. On a laptop that file persists; on a
GitHub Actions runner it lives only on that ephemeral runner and is
never committed, so the only durable trace of a refusal was that one
run's own entry in GitHub's Actions log (retained for a limited window,
not pushed anywhere, not visible from `git log` or `events.jsonl`). This
is the exact ambiguity that made the 2026-10-15/2026-10-16 gap (above)
need a manual, after-the-fact backfill: nothing in the committed
evidence trail distinguished "the evening job never ran" from "the
morning job ran and refused" from "the morning job ran and found a
quiet, zero-setup morning."

**The fix**: every refusal path in `main()` now funnels through
`log_refusal` (`scripts/fibo_morning.py`), which still logs to
scheduler.log/stdout as before AND appends a `session_status` event
(`src/fibo_live/session_status.py`) to `events.jsonl` -- committed and
pushed by the same `sync_events_log_to_git` call that already runs
after every run, refusal or not. Fields: `trade_date`, `session`
(`"morning"`), `status`, `reason`, `run_mode`.

`status` is `NON_TRADING_DAY` when `trade_date` is confirmed not a
trading day (a weekend, or an NSE holiday confirmed by
`is_nse_holiday`) and `REFUSED` otherwise -- so a holiday reads
differently, at a glance, from a genuinely missed or broken evening
job. An unverifiable day (`HolidayCalendarMissing`) is never assumed to
be a holiday, so it logs `REFUSED`, not `NON_TRADING_DAY` -- consistent
with `nse_holidays.py`'s own fail-safe stance.

Deduplicated on `(trade_date, session, reason)`: the `*/15` cron fires
every 15 minutes all morning, and a schedule re-hitting the identical
refusal must log it once, not nine times. 16 tests across
`tests/test_fibo_live_session_status.py` (the dedup/record logic in
isolation) and `tests/test_fibo_morning_refusal_logging.py` (including
`main()` itself refusing on an ordinary weekday with no watchlist at
all -- the actual Monday-with-no-watchlist shape -- and on a weekend,
and twice in a row to prove the dedup holds end-to-end).

## Holiday calendar now reaches the runner

**The gap**: `data_layer.nse_holidays.is_nse_holiday`'s only data
source, `data/raw/nse_cm_holidays.pkl`, is deliberately not committed
to git -- each environment keeps its own copy. A GitHub Actions
runner's fresh checkout never has one, so every call raised
`HolidayCalendarMissing` there, and every caller that degrades
gracefully on that (`previous_trading_day`, `is_non_trading_day`) was
silently running in weekend-only mode in production, the whole time.

**The fix**: `data/raw/nse_cm_holidays_fallback.json` -- a trimmed copy
of the same source, dates only (the pkl carries no holiday names
either, so none were lost by trimming) -- is now committed (`.gitignore`
carves out this one path the same way it already does for
`data/fibo_live/v1/events.jsonl`). `nse_holidays.py`'s `_load` prefers
the full pkl when present (more years, the laptop's own source of
truth) and falls back to this JSON otherwise.

**Known limitation, stated plainly**: the source pkl only covers
2016-2026 -- there is no 2027 data anywhere in this project to trim
from, so the committed fallback covers **2026 only**. A holiday check
for any 2027 date will raise `HolidayCalendarMissing` on a runner
without the pkl (degrading to weekend-only, same as before) until
someone extends the fallback file with real 2027 NSE holiday dates
before 2027 starts mattering to this schedule. Flagged here rather than
quietly left for next December to discover. **Update, 2026-10-16**: the
2027 NSE holiday calendar is not yet in the fallback file -- `next_trading_day`
logs a warning and falls back to reactive detection for 2027 dates; to be
added from NSE's own holiday circular before January 2027. 6 tests,
`tests/test_nse_holidays.py`, including the fallback resolving
2026-10-20 (a real, confirmed-live NSE holiday) correctly with no pkl
present at all -- the actual runner path.

## What to check on the first fully automatic Monday (2026-10-19)

1. **The cron actually fired.** Check the Actions tab for "Fibo morning
   job" runs between 04:00-06:00 UTC and again at 09:45/10:00 UTC on
   2026-10-19 -- a schedule that silently never fires (GitHub disables
   scheduled workflows on a repo with no activity for 60 days, not a risk
   here, but worth the first-time check) would recreate exactly the gap
   this section just closed.
2. **The runner image is actually `ubuntu-24.04`**, not whatever
   `ubuntu-latest` would have become on this exact date (GitHub's Ubuntu
   26 migration lands 2026-10-19) -- check the run log's "Set up job"
   step reports `24.04`.
3. **Watchlist freshness check passes** against Friday night's evening
   run (confirm the evening job's `watchlist_run` event for 2026-10-19
   has `as_of_date=2026-10-16` -- see "Watchlist freshness was judged by
   elapsed hours, not by what actually matters" below for why this is no
   longer an hours-based check).
4. **At least one `setup` event gets logged** for 2026-10-19, and its
   `status` is `SETUP_ON`, `SETUP_OFF`, or `FETCH_FAILED` -- never a
   missing row for a watchlist stock (that would mean the run refused
   early or crashed silently).
5. **No `FETCH_FAILED` survives past the last scheduled run of the
   morning** -- the 0.8s ORB throttle should mean most stocks succeed on
   the first attempt now; if several still exhaust all 5 retries, the
   rate limit is tighter than 0.8s/request handles and needs another
   look (see this file's "Angel One rate limiting" section).
6. **`git log` shows a "Fibo morning events" commit** (not "Fibo evening
   events") pushed during market hours, and the evening job's own commit
   that night still fast-forwards cleanly on top of it.
7. **No duplicate/overlapping run**: confirm nobody also ran
   `scripts/fibo_morning.py` on the laptop that morning -- the ONE OWNER
   RULE above.
8. **Tuesday 2026-10-20 should refuse with `NON_TRADING_DAY`, not
   `SETUP_OFF`/`SETUP_ON`.** Confirmed live against the holiday
   calendar while building this: 2026-10-20 is an NSE holiday. The
   schedule still fires that morning (cron doesn't know about holidays,
   only weekday-vs-weekend); the job should log a `session_status`
   event with `status=NON_TRADING_DAY` and exit without any per-stock
   events, not a stale-watchlist `REFUSED` and not a quiet `SETUP_OFF`
   morning. If it instead shows `REFUSED`, the holiday calendar isn't
   being consulted correctly on that runner -- check whether
   `data/raw/nse_cm_holidays_fallback.json` was actually in the checkout
   for that run.
9. **Every `session_status` event that does appear in `events.jsonl`
   this week should have `session=morning` and a `reason` that matches
   what the run log says** -- durable refusal logging (below) means a
   refusal is no longer only visible in a GitHub Actions run log that
   expires; spot-check that the git-committed copy and the Actions run's
   own stdout agree.

## Evening job and options collector: logon-mode fix attempted, blocked on elevation; wake-to-run stays off

Both `FiboEvening` and `TradeNew_OptionsDepth` are `Logon Mode: Interactive
only` (confirmed via `schtasks /query /v`) -- they only run while someone
is logged on, which is one plausible contributor to the gaps recorded
below (the options collector logged nothing at all for any of its three
slots on 2026-10-19 and 2026-10-22). `schtasks /change /tn ... /RU SYSTEM`
(no stored password needed -- credentials for both jobs load from
`.env` via `fibo.auth.login`'s `load_dotenv(ENV_PATH)`, a file SYSTEM can
read fine, not from the user's session environment) was attempted
2026-10-23 and failed with `ERROR: Access is denied` -- this requires an
elevated (Run as Administrator) shell, which this session does not have.
**Not yet applied.** Needs to be run manually from an elevated prompt:

```
schtasks /change /tn "FiboEvening" /RU "SYSTEM"
schtasks /change /tn "TradeNew_OptionsDepth" /RU "SYSTEM"
```

**Known risk once applied, not yet tested**: `fibo_evening.py`'s git
push goes through `credential.helper = manager` (Git Credential Manager
for Windows), which stores the GitHub credential in the CURRENT USER's
Credential Manager vault, not SYSTEM's. SYSTEM has its own, separate,
almost certainly empty credential store, so the push leg of the evening
job may start failing silently once this change lands -- caught by the
job's own best-effort/logged-not-fatal push handling (`git_sync.py`),
so it won't crash the run, but it would mean no off-laptop backup of
`events.jsonl` until someone provisions a credential SYSTEM can use
(e.g. a PAT embedded in the remote URL, or a credential stored via
`git credential-manager` run once as SYSTEM). Watch the next real
evening run's log for `git sync: push failed` after this change is
applied.

**Wake-to-run: confirmed OFF for both tasks** (no `<WakeToRun>` element
in either task's XML export) -- staying off deliberately, for now. The
options collector's and evening job's missed runs during this
investigation look more consistent with the laptop being asleep or
offline than with the logon-mode setting alone (the 2026-10-19 10:30
options-collector attempt failed with a DNS resolution error, "offline,
Angel down, or bad credentials"; 2026-10-22 logged nothing for any of
its three slots) -- waking the machine would address that failure mode
but costs battery life on every scheduled slot whether or not a run was
actually needed, a tradeoff not revisited here.

## The morning job's GitHub Actions schedule fires hours late -- ZERO live trigger events collected, 2026-10-19 through 2026-10-23

**Bottom line, stated first, per this project's own discipline**: between
the schedule going fully live (2026-10-19) and 2026-10-23, the Fibo
morning job logged **zero** `trigger`-kind events in `events.jsonl`. The
live-monitoring half of this job -- watching price move during the
09:30-11:30 IST entry window and catching a breakout as it happens -- has
not run even once since the schedule was enabled. **The forward test was
not collecting live evidence during this period.**

**What happened**: `.github/workflows/fibo_morning.yml`'s cron math is
correct (04:00-06:00 UTC = 09:30-11:30 IST, verified against the file's
own comments) -- not our bug. GitHub's own scheduler fired hours late
anyway: real runs landed at 14:31-14:59 IST and 16:59-17:00 IST across
2026-10-19/21/22, confirmed by the job's own explicitly-computed IST
timestamps in `events.jsonl` (not a display/timezone artifact -- the
Actions tab and the job's own clock agree). This matches a widely
reported, current GitHub Actions limitation: scheduled (`cron`) triggers
are documented as best-effort, and multi-hour delays are commonly
reported across many repositories in 2026, independent of anything in
this project.

**The one real signal this produced, and why it doesn't count as live
evidence**: AXISBANK's ORB broke out and the job logged `SETUP_ON` at
**14:59:12 IST on 2026-10-19 -- 3.5 hours after the 11:30 IST entry
window had already closed**. Its outcome (`triggered: false`) was
resolved in the SAME late run, two hours after that, under
`run_mode=REPLAY` -- the code's own LIVE/REPLAY self-detection correctly
flagged this as not-live (a safety net working exactly as designed), but
a safety net catching the problem after the fact is a symptom, not a
fix. No real order could ever have been placed against a signal detected
3.5 hours after its own window closed.

**Two trading days (2026-10-21, 2026-10-22) did complete a
`run_mode=LIVE` setup pass for every qualifying watchlist stock** (13/13
and 6/6 respectively) -- but only because nothing qualified `SETUP_ON` on
either day. Neither is evidence the live half of this job actually
works; both would have hit the exact same AXISBANK-shaped failure had
anything actually triggered that morning.

**Status, 2026-10-23: decided -- external pinger + `workflow_dispatch`,
replacing the `schedule:` trigger.** See the next section for the full
design, build order, and failure modes of each piece. This is the same
job `OPERATIONS.md`'s "The morning job is moving to GitHub Actions"
section above migrated off the laptop; that decision stands -- this is a
fix to how the schedule gets triggered, not a reversal of running on
GitHub Actions at all.

## External pinger replacing `schedule:` -- design, build order, and per-piece failure modes

**Why this shape, not a bigger rebuild**: `.github/workflows/
fibo_morning.yml`'s cron math was already correct (previous section);
only GitHub's own `schedule:` evaluator is unreliable, which matches
widely reported 2026 community experience, not something specific to
this repo. `workflow_dispatch` is a different, API-triggered code path
GitHub itself recommends as the workaround -- so the fix is to replace
only the thing that's broken (what triggers the job) and change nothing
about where it runs, what secrets it reads, or how it pushes.

**Three independent pieces, built and verified in this order (each
stopped on deliberately, so a real test confirms it before the next
piece depends on it):**

1. **Heartbeat ping (healthchecks.io), first step of the job.** Answers
   "did a run happen at all today" -- a different question from "did the
   trading logic succeed," and the only one with no other durable signal
   once `schedule:` is gone (if nothing triggers the workflow, nothing
   gets committed to `events.jsonl` either, so the eventlog itself can't
   tell you the pinger went quiet). Implemented as the literal first step
   in `fibo_morning.yml`, before even `actions/checkout` -- fires even if
   every later step fails. Reads the check URL from a new repository
   secret, `HEALTHCHECKS_PING_URL` (created by the user, not committed).
   **What its failure looks like**: healthchecks.io alerts (email/Slack,
   per however it's configured there) when an EXPECTED ping doesn't
   arrive within its grace window -- i.e. this piece's failure mode is
   silence from a third-party inbox, not anything visible in this repo's
   own logs. If that alert never arrives and the job also isn't running,
   check healthchecks.io's own dashboard for the check's last-ping time
   first, before assuming anything in this repo is wrong.
2. **cron-job.org, calling `POST /repos/ArjunKante/trade_v2/actions/
   workflows/fibo_morning.yml/dispatches`** with a fine-grained PAT
   (scoped to `trade_v2` only, `Actions: Read and write`, no other
   permission) in the `Authorization: Bearer` header and body `{"ref":
   "main"}`. **4 pings/trading day, not the original cron's 11**:
   09:35, 10:00, 11:00 IST for setup/trigger passes, 15:20 IST for
   outcome resolution. Deliberately fewer moving parts than a 1:1 mirror
   of the old cadence -- the live-monitoring half of this job has never
   once run successfully (previous section), so the priority right now
   is proving it works at all, not preserving 15-minute trigger-timing
   precision for a capability not yet demonstrated. If a real `SETUP_ON`
   appears and the gap between pings demonstrably costs a missed trigger
   (price crosses the ORB and reverses between two pings), add more
   pings then, on that evidence -- not pre-emptively now.
   **What its failure looks like**: cron-job.org has no SLA (donation-
   funded hobby service) -- a silently-stopped schedule here is exactly
   what piece 1 exists to catch independently. A reachable-but-erroring
   call (bad token, repo renamed, workflow file renamed) shows up in
   cron-job.org's own execution history with a non-2xx response; piece 1
   still alerts regardless, since no run means no ping either way.
3. **`schedule:` block deleted from `fibo_morning.yml` (not commented
   out)** only once a cron-job.org-triggered run is confirmed landing
   inside the 09:30-11:30 IST window. A commented-out trigger is a future
   accidental double-fire waiting to happen -- the exact failure mode the
   ONE OWNER rule (see "The morning job is moving to GitHub Actions"
   section) exists to prevent. **What getting this step wrong looks
   like**: if `schedule:` is left in (commented or not) alongside the
   external pinger, the morning job could fire twice for the same trade
   date from two different triggers -- safe for data correctness (every
   setup/trigger/outcome write is idempotent, already-logged events are
   skipped) but wastes an Angel API quota window and muddies which run
   produced which event's timing.

**Confirmed, not assumed, before this was approved**:
`src/fibo_live/clock.py::detect_run_mode` computes `run_mode` purely
from the wall-clock instant the script executes (`dt.datetime.now(IST)`
vs. `trade_date` and 15:15 IST) -- grepped `fibo_morning.py` for any
reference to `GITHUB_EVENT_NAME`/`workflow_dispatch`/`GITHUB_ACTIONS`:
zero hits. A `workflow_dispatch`-triggered run detects `LIVE` exactly
the same way a `schedule`-triggered run at the same real moment would;
the trigger mechanism was already irrelevant to this logic, which is
what makes swapping it safe.

**Build status, 2026-10-23: piece 1 built, not yet verified.** The
heartbeat step is in `fibo_morning.yml`; `HEALTHCHECKS_PING_URL` and the
check itself are not yet created (user's step, in progress). Pieces 2
and 3 not started. (Superseded -- see "External pinger: LIVE" below,
same date, once all three pieces were confirmed working.)

**First real test already caught a second silent-failure shape, inside
the heartbeat step itself.** The first version of the step was
`curl ... || true` -- after a manual `workflow_dispatch` run, healthchecks.io
showed "Last Ping: Never," and `|| true` means the run log gave zero clue
why: an empty `HEALTHCHECKS_PING_URL` secret, a bad URL, and a working
ping all look IDENTICAL in that log (success, no output). No `gh` CLI or
API token was available in the environment used to investigate this, so
the actual run's log could not be pulled to confirm which case it was --
flagged rather than guessed at. Rewritten to use `set +e` around the
curl call instead of a trailing `|| true`, so the step's own script
keeps running past a failed curl and can report what happened, while
`continue-on-error: true` (kept) still guarantees this step can never
block the real job:

- prints whether `HEALTHCHECKS_PING_URL` resolved EMPTY (never prints
  the secret's VALUE, only its length) -- this was the leading suspect
  for "Last Ping: Never," and is now unambiguous in the log instead of
  indistinguishable from success.
- if present, prints curl's own exit code and the HTTP status code
  curl got back (`000` means curl never got a response at all --
  DNS/connect/timeout failure, distinct from a non-2xx from
  healthchecks.io itself).

**The meta-point, worth remembering for every future `|| true` in this
project**: "a step that can't block the job" and "a step whose failure
is invisible" are NOT the same requirement, and writing them with the
same idiom conflates them. `continue-on-error` at the step level gives
the first property for free; `|| true` (or any swallowed exit code)
buys silence along with it, which is exactly the thing a dead-man's-
switch exists to detect in the OUTER system -- it shouldn't also exist,
unexamined, in the monitoring step's own implementation.

## External pinger: LIVE, 2026-10-23 -- schedule: deleted, workflow_dispatch is now the only trigger

**All three pieces confirmed working, in build order, same day.** Piece
1 (heartbeat) confirmed first -- run #22 showed the step, healthchecks.io
went green with a received ping. Piece 2 (cron-job.org) confirmed next --
its first scheduled call returned 204 No Content and GitHub accepted the
dispatch. Piece 3 (delete `schedule:`) applied only after both of those
held.

**Why `schedule:` was removed, with the evidence, not just the
decision**: GitHub's own cron evaluator fired this job 3-7+ hours late,
every single day it was live under that trigger (2026-10-19 through
2026-10-22) -- see "The morning job's GitHub Actions schedule fires hours
late" above for the full timestamp evidence (`events.jsonl`'s own
explicitly-computed IST clock, not a display artifact) and the AXISBANK
`SETUP_ON` detected 3.5 hours after its entry window closed as the one
real consequence. The cron math in that trigger was correct; GitHub's
scheduler running it was not reliable at any timescale this job needs.
Deleted outright on 2026-10-23, not commented out, per the ONE OWNER
rule -- a disabled-but-present trigger is a future accidental double-fire
waiting to happen the moment someone "just testing" uncomments it.
`workflow_dispatch:` stays as the only trigger, so both cron-job.org and
a human can still fire this job manually.

**The four cron-job.org schedules, all calling this workflow's dispatch
endpoint (`POST .../actions/workflows/fibo_morning.yml/dispatches`,
`{"ref": "main"}`), weekdays only**:

| Time (IST) | Purpose |
|---|---|
| 09:35 | setup/trigger pass |
| 10:00 | setup/trigger pass |
| 11:00 | setup/trigger pass |
| 15:20 | outcome resolution |

Deliberately 4/day, not a 1:1 mirror of the deleted cron's 11/day --
recorded reasoning (the user's own, verbatim intent): the live-monitoring
half of this job had never once run successfully before this fix, so
fewer moving parts matters more right now than trigger-timing precision.
If a real `SETUP_ON` appears and the gap between pings demonstrably costs
a missed trigger (price crosses the ORB and reverses between two pings),
add more pings then, on that evidence -- not pre-emptively now.

**The fine-grained GitHub PAT cron-job.org holds, and what happens when
it lapses**: scoped to `trade_v2` only, `Actions: Read and write`, no
other permission -- **expires 2027-01-21.** When it expires,
every cron-job.org dispatch call starts returning 401 -- no run happens
on GitHub's side at all. That failure is NOT invisible: it resolves to
exactly the same failure chain as every other silent-stop scenario this
design was built around (next paragraph). Put a renewal reminder
somewhere outside this repo too (a calendar, not just this file) --
`OPERATIONS.md` being correct about the expiry date doesn't itself
prevent the lapse.

**The failure chain this whole design exists to make visible, stated
end to end**: cron-job.org's scheduler goes silent (no SLA, a donation-
funded hobby service -- always the most likely single point of failure
in this chain) -> no `workflow_dispatch` call reaches GitHub -> no
workflow run starts -> the heartbeat step (which is the run's own first
line) never executes -> no ping reaches healthchecks.io -> healthchecks.io's
own expected-check-in window elapses -> healthchecks.io alerts
independently of cron-job.org's own health, because the two services
share no infrastructure and one isn't asking the other "are you OK" --
it's independently confirming a ping arrived. The same chain also
catches a lapsed PAT, GitHub Actions itself being down, or this repo's
Actions being disabled for any reason -- anything that results in zero
runs looks identical from healthchecks.io's point of view: an overdue
check. What it does NOT catch: a run that starts (heartbeat fires fine)
but the actual trading logic fails later -- that failure path is
`fibo_morning.py`'s own `log_refusal`/`session_status` durable-refusal
logging (see "Durable refusal logging" above), a different, already-
existing mechanism for a different failure shape.

## FiboEvening's SYSTEM switch cost two forward-test days -- reverted 2026-10-27

**2026-10-23: `FiboEvening` and `TradeNew_OptionsDepth` were changed to
run as `NT AUTHORITY\SYSTEM`** (`/RU SYSTEM`, "Run whether user is logged
on or not"), intended to let both local Task Scheduler jobs survive this
laptop being logged out or locked -- a real gap, since both were
previously "Run only when user is logged on."

**Consequence, not caught until 2026-10-27**: `FiboEvening` did not
launch at all on its very next scheduled fire, 2026-10-26 18:30 IST (the
first weekday evening after the switch) -- `Last Result: 0x800710E0`
(Win32 error 4320, "The operator or administrator has refused the
request"), and `data/fibo_live/scheduler.log` has zero bytes written for
that run, confirming this is a **launch-level refusal**: Task Scheduler
never got as far as starting `python.exe`, let alone reaching the
script's own first `log()` call. **File ACLs were checked and ruled out
as the cause** -- `icacls` on every link in the path chain (`C:\projects`,
`C:\projects\trade-new`, the user's `AppData\Local`, the Python
installation directory, and `python.exe` itself) shows SYSTEM already
has Full Control everywhere; this was not a permissions gap in the
filesystem sense.

**The real reason is unrecoverable, by construction, not just bad luck**:
`Microsoft-Windows-TaskScheduler/Operational` -- the event log that would
have recorded Task Scheduler's own specific refusal reason -- is
**disabled** (`IsEnabled: False`) on this machine, and always has been.
It was never recording, so there is no log to go back and read. **Action
item, before any future scheduler change on this laptop: enable this log
first** (`wevtutil sl Microsoft-Windows-TaskScheduler/Operational
/e:true`, or via Event Viewer -> Applications and Services Logs ->
Microsoft -> Windows -> TaskScheduler -> Operational -> "Enable Log") --
so the NEXT scheduler-level failure, whatever it is, is diagnosable
instead of reasoned about after the fact from indirect evidence.

**Cost**: the evening job's failure meant no `watchlist_run` was ever
logged targeting 2026-10-27, which cascaded into the 2026-10-27 09:35
morning run refusing immediately (nothing to act on). **Two forward-test
days lost** (2026-10-26 and 2026-10-27) -- not a data-quality problem,
a availability one: the signal pipeline simply never had a watchlist to
check against on either day.

**Reverted 2026-10-27**, via the Task Scheduler GUI, both tasks back to
running as the user's own account (`arjun kante`), "Run only when user is
logged on" -- the configuration both jobs ran under successfully for
weeks before 2026-10-23. Confirmed post-revert (`schtasks /query /v` and
`Get-ScheduledTask`): `Run As User: arjun kante`, `LogonType: Interactive`
for both tasks; triggers (`FiboEvening` weekdays 18:30 IST;
`TradeNew_OptionsDepth` weekdays 10:30/12:30/14:30 IST), battery settings
(`DisallowStartIfOnBatteries: False`, `StopIfGoingOnBatteries: False`),
and working directory (`C:\projects\trade-new`) all survived the round
trip unchanged. `TradeNew_OptionsDepth` had already fired successfully
under the reverted account by the time this was checked (`Last Result:
0`, its 14:30 run that same afternoon).

**The logout/lock-screen problem this switch was trying to solve is
UNSOLVED and deliberately left that way for now** -- revisiting it (most
likely: "Run whether user is logged on or not" WITH a correctly stored
password, rather than the SYSTEM account, which is what actually broke)
should happen as its own deliberate, separately-tested change on top of
this now-confirmed-working baseline, with the Operational log enabled
first so a second failure -- if there is one -- is diagnosable the first
time, not after another two lost days.

## The Box Theory DEV run cost ~17 hours of wall clock for ~4 hours of actual work -- the lesson is about unattended jobs in general, not this study

**2026-10-16 evening through 2026-10-17 20:29.** `scripts/box_theory_
dev_run.py` (`src/box_theory/`, a separate study, see `BOX_THEORY.md`)
needed six process starts to produce one finished result, across two
genuine code bugs and at least two environment-level kills unrelated to
either. Recorded here because the lesson is general -- any future long,
unattended, multi-stage script in this project should assume it will be
interrupted and should be built accordingly from the start, not patched
into that shape after paying for the gap twice.

**What actually happened, in order:**

1. **Launch 1** (2026-10-16 ~22:47, backgrounded via `nohup` inside a
   shell wrapper): died silently with no error, mid Stage 1. Root cause
   found later: this environment tears down backgrounded processes at
   conversation turn boundaries -- a wrapper process dying to the same
   cause took the actual job down with it. Not a code bug.
2. **Launch 2** (same evening, backgrounded directly via the tool's own
   `run_in_background` instead of `nohup`): this one crashed on a real
   bug -- `resolve_exit` raised an unhandled `ValueError` on a stock-day
   whose own archive never reached 15:15 (an afternoon trading halt),
   a case no Section 2b eligibility check was checking for, since those
   all validate the PREVIOUS session, never today's. Fixed with a
   fallback to the latest available candle (the same convention `fibo.
   resolution.resolve_trade` already uses for an analogous gap), plus a
   bounded per-trade exception handler so the NEXT unanticipated edge
   case costs one skipped trade, not the whole run.
3. **Launch 3** (after the fix, `run_in_background` again): killed by
   the same turn-boundary teardown as Launch 1 -- confirmed this was a
   pattern, not a fluke, by watching both the job and its own separate
   polling watcher die at the same instant. Switched launch mechanism
   entirely: a one-off Windows Task Scheduler task
   (`TradeNew_BoxTheoryDevRun`), a process owned by the OS scheduler, not
   a child of any tool session -- the same mechanism already proven
   reliable for `FiboEvening`/`TradeNew_OptionsDepth`.
4. **Launch 4** (2026-10-17 13:30, Task Scheduler): ran for real --
   Stage 1 (27.1 min), Stage 2, and partway into Stage 3 (FAST at
   100/500 seeds) before being deliberately killed to apply an
   authorized, zero-rule-impact fix (Stage 4 and Stage 5 were each
   calling `build_month_pool` for nearly the same ~75 months
   independently, paying the ~30s/month cost twice for the same data).
5. **Launch 5** (14:21, after the Stage 4/5 merge): resumed Stage 1-2
   from their checkpoints, but Stage 3 had no mid-stage checkpoint of
   its own, so its 500-seed TIMING null restarted from seed 0 --
   SECOND TIME this exact loss happened (first at Launch 4's kill, now
   again). Reached FAST at 300/500 seeds before this run surfaced the
   second real bug: `build_timing_pool` kept every context's full
   `day_raw`/`candles5` pandas frames alive for all 82,365 trades,
   for the whole null computation, even though the array-native draw
   path (`resolve_exit_arrays`) never reads them after the numpy arrays
   are cached -- confirmed by a clean, isolated re-measurement (not a
   guess): peak OS-tracked working set 4.27 GB, draw time for the same
   20-seed probe nearly tripled (107s -> 295s) versus the first
   measurement on identical work. Fixed by dropping the two keys right
   after `prepare_ctx` extracts the arrays it actually needs.
6. **Launch 6** (15:26, after the memory fix): completed cleanly,
   302.8 minutes end to end, through Stage 6's final report.

**Afterwards** (this entry's other half): added per-seed-batch
checkpointing to Stage 3 and the merged Stage 4+5 (`CHECKPOINT_EVERY_
SEEDS`, a month-by-month checkpoint for Stage 4+5), verified by
deliberately killing a smoke-scale run mid-stage twice and confirming
each resumed from its last checkpoint rather than from zero, with
byte-identical final output either way.

**The lesson, stated the way it should have been applied from the
start**: a script expected to run unattended for hours should get (a)
checkpointing fine-grained enough that a kill never costs more than a
few minutes of recomputation, built in from the first version, not
added after two restarts already paid the tax -- and (b) a one-off
timing-and-peak-memory measurement on a representative slice BEFORE the
real launch, the same discipline this file already asks for throttle
costs (`fibo_morning.py`'s own ETA section) and getMarketData limits,
just not yet generalized to every long job. Neither fix would have
been expensive to do first; both were expensive to discover by paying
for their absence twice.

## Running tally: intraday pattern studies (not an operational lesson -- kept here because no dedicated results ledger exists yet)

Each of these is its own pre-registration, its own `src/<name>/`, its own
`test_seal` with an independent sealed TEST window -- not one shared
holdout ledger the way the fundamentals/factor system's sealed price
holdout is (`README.md`'s own "Final project state" table, `FINDINGS.md`
Section 7 -- RETIRED, unrelated to any of these). One line each, updated
as studies close, most recent last:

| Study | DEV result | TEST read? | Headline finding |
|---|---|---|---|
| Box Theory V1 (FAST/SLOW) | NO EDGE, both configs, 0th percentile vs SELECTION null | No | `BOX_FINDINGS.md` |
| Box Theory V2 (FAST/SLOW retry) | NO EDGE, SELECTION null percentile 27.7 (still far short of 95th) | No | `BOX_V2_FINDINGS.md` |
| Fibo (ORB/golden-zone breakout) | Mixed at DEV (passed SELECTION null at 100th, failed TIMING null at 8.9th) | **Yes** -- the only one of these that reached TEST; TIMING null replicated out of sample (2.3rd percentile), same NO-EDGE verdict | `FIBO_FINDINGS.md` |
| FVG (Configs A/B, ICT-sourced) | NO EDGE, both configs (0th / 14.3th percentile vs SELECTION null) | No | `FVG_FINDINGS.md` |
| IPO listing-day first-candle momentum | NO EDGE -- SELECTION null percentile 0.0 (unfiltered buying beat the filter in all 10,000 resamples); MDE=0.36R, too small a sample to have concluded much else; genuinely first-exposure data (not a re-exposed holdout the way the other four are) | No -- 199-listing sealed window remains the only untouched data in this project; stays sealed (`PREREGISTRATION_IPO.md` Section 12: this rule set is not retried) | `IPO_FINDINGS.md` |

**Pattern worth naming**: four of these five studies failed on the
SELECTION null specifically (Box V1, FVG, IPO at or near 0th percentile;
Box V2 at 27.7th) -- a signal that beating "do the same thing on a random
comparable day/entity" is the harder bar these retail-trading-style entry
triggers keep missing, independent of which specific pattern was tried.

## STANDING RULE: a stop pinned to a price level other than entry MUST have a minimum stop-distance floor

**Found 2026-10-27, investigating a single POC trade at net R -275.9**
(`POC_FINDINGS.md`). This project's fixed-Rs-risk sizing formula,
`qty = floor(500 / (entry_price - stop_price))`, used by every intraday
study here, has no ceiling on `qty` -- if the per-share risk denominator
is allowed to get arbitrarily small, `qty`, and with it `position_size_rs`
and every bps-scaled cost component, grows without bound. This is not
hypothetical: `INE124G01033` on 2017-02-07 had a stop distance of
**Rs 0.000495 (0.000383% of entry)**, sized to `qty = 1,010,101`, a
**Rs 130.5 million** position, and **Rs 137,450** of cost on a nominal
Rs 500 risk unit -- gross R was a clean -0.99999999 (the stop itself was
honored exactly, to the fraction of a paisa; no gap, no execution bug).
Six trades in POC's own DEV sample exceeded net R of -100 this way.

**The rule, stated for every future study using this sizing formula**:
if a strategy's STOP is pinned to a price level that is NOT a fixed
percentage of entry (a prior high/low, a volume node, a box edge, a gap
boundary, a swing point -- anything computed independently of where
entry happens to fill), that study's pre-registration MUST include an
explicit MINIMUM stop-distance floor (as a percentage of entry), checked
and skipped on, before sizing. A maximum-risk ceiling alone (every one of
these studies already has one, e.g. POC's own 5% `STOP_TOO_WIDE`) does
NOT protect against this -- it bounds the stop from being too FAR away,
never too NEAR.

**This is a gap the sizing CONVENTION allowed, not a defect discovered in
any already-closed result.** Checked directly against every other
intraday study's own real DEV trade records before writing this down,
not assumed:

| Study | Stop construction | Can it collapse toward zero? | Max `cost_rs` observed in real DEV trades |
|---|---|---|---|
| Box Theory V1 | fixed 3% of entry | No -- 3% of any positive price is never degenerate | Rs 56.87 |
| Box Theory V2 | fixed 3% of entry | No -- same | Rs 56.87 |
| Darvas | the box's own confirmed bottom price | No -- bounded by its own multi-week construction (2.3%-69.7% observed in practice) | Rs 145.45 |
| FVG | `GAP_LOW`, **with an explicit 0.5% minimum-distance floor already in its own pre-registration** (`stop_too_tight` skip) | No -- the floor already does exactly what this rule asks for | Rs 152.45 |
| **POC** | **0.5% below an independently-derived level (the POC), no minimum floor** | **Yes -- and did, live** | **Rs 239,868.84** |

**FVG is the pattern to copy, not a coincidence to note**: its own
pre-registration already states "0.5% floor, checked once the fill price
is known: skip ... unless `(entry_price - GAP_LOW) / entry_price >=
0.005`" -- written before FVG's own DEV run, for exactly this reason.
POC's stop (`POC_PRICE x (1 - 0.005)`) is structurally the same shape of
risk (a fixed level, not a fixed percentage of entry) and needed the
identical floor, but POC's own pre-registration never added one -- found
only after it fired twice (first as the `ENTRY_BELOW_STOP` skip, a
one-paisa-away case caught before DEV scale; then again, worse, once the
real 13,907-trade DEV sample made the tail visible).

**Action for every future study**: before pre-registering a stop rule,
ask explicitly "is this a fixed percentage of entry, or a level entry
could land arbitrarily close to?" If the latter, the minimum-floor check
is not optional and must be stated as a frozen parameter in Section
6/7-equivalent of that study's own pre-registration, the same place the
maximum-risk ceiling already lives.

## Momentum basket snapshot, `monitor_logs/momentum_basket_log.jsonl` -- SUPERSEDED, see below

**SUPERSEDED.** This file's own one row (`snapshot_date=2026-10-26`) has
been migrated verbatim to `data/momentum_live/v1/baskets.jsonl` (see the
new section immediately below this one), which is now the canonical
record. This file is kept, untouched, as the original -- not deleted --
but is no longer where new basket rows are written or where this record
should be read from. The reason for the move: this file sits in a
plainly git-tracked directory (`monitor_logs/`, no special carve-out),
while the momentum basket is this laptop's own dated evidence in exactly
the sense `data/fibo_live/v1/events.jsonl` already is -- it deserved the
same deliberate `.gitignore` carve-out and the same explicit "append-
only, never edited" treatment that file gets, not an ordinary tracked
file that happens to hold evidence. Everything below this annotation
describes the ORIGINAL write and is left as-is for the historical
record; read the new section for the current state.

**What it is: one basket, one window.** `scripts/run_momentum_basket_
snapshot.py` freezes the top-decile `momentum_12_1` names, by the exact
universe/selection methodology `scripts/run_momentum_backtest.py`
already reported, on one dated snapshot (first recorded 2026-10-26,
check-in 2027-01-26, `REBALANCE_DAYS=63` -- momentum's own tested
holding horizon, not an arbitrary interval), before any outcome is
known. Appended to `monitor_logs/momentum_basket_log.jsonl`, written
once per snapshot and never edited -- a second run for a date already
recorded refuses rather than overwriting. Each holding carries entity_id,
symbol, isin, rank, momentum_12_1 value, RAW close price at the snapshot
date, and liquidity tercile.

**What it is NOT: not a validated result, not a backtest, not a signal.**
When the check-in date arrives and a basket return is finally computed,
**that is a single descriptive data point** -- the same "n=1 is
descriptive, not a significance claim" standard this project already
applies elsewhere (`experiments.csv`'s `mechanical_drawdown_descriptive`
entry). One basket resolving positive or negative proves nothing on its
own about momentum as a forward signal; it is one more trial toward
whatever evidence eventually accumulates, not a conclusion in itself.
Never treat a single basket's resolved return as grounds to size,
fund, or act on a live position, and never let it substitute for the
actual backtest/holdout evidence already on record (`experiments.csv`,
`FINDINGS.md`).

**Cost model to apply at check-in: the existing tercile model, not a
cost-free number.** `COST_BY_TERCILE_BPS = {"high_liq": 23.0, "mid_liq":
32.5, "low_liq": 118.0}` (round-trip, unchanged from `scripts/run_
momentum_backtest.py`'s own calibration -- see that script's own
comment for the Corwin-Schultz/ground-truth provenance of these three
numbers). Each basket holding's own `liquidity_tercile` field was
recorded specifically so the correct per-stock rate can be applied at
check-in, not a single blended guess across the whole basket. A reported
return that does not state which of these three numbers (or the
cost-free gross return, labeled as such) it used should not be trusted
at face value.

**Known limitation, stated plainly, not discovered later**: the
check-in date (2027-01-26) is calculated by stepping forward 63 NSE
trading days from the snapshot date, skipping weekends and every
confirmed holiday -- but `data_layer.nse_holidays`' calendar only
covers 2016-2026 (see "Holiday calendar now reaches the runner" above);
part of this stretch falls in 2027, where an unconfirmed day is treated
as an ordinary trading day (`HolidayCalendarMissing`, same fail-safe
stance `box_theory.holiday.previous_nse_trading_day` already takes).
The calculated date lands on 2027-01-26 -- Republic Day, a fixed-date
national holiday every year -- which the uncovered calendar could not
catch; the true 63rd NSE trading day is very likely 2027-01-27, one day
later. The record's own `check_in_date_calendar_uncertain` field is
`true` for exactly this reason. **At check-in, verify the actual NSE
trading-day count against the real calendar rather than trusting the
recorded `check_in_date` blindly** -- recorded here so that correction
is expected, not a surprise.

**Holdout note**: reads today's price via `read_full_entity_panel_
authorized(con, authorize_holdout=True)`, same bypass and same
justification `scripts/run_momentum_persistence_monitor.py` already
uses (the historical holdout is retired per `FINDINGS.md` Section 7;
there is no slot left to spend). Logged to `data/holdout_access_log.txt`
on every run, as an audit trail, not a charge against a resource that
still exists.

## `data/momentum_live/v1/baskets.jsonl` -- the canonical momentum basket record (migrated from `monitor_logs/`)

**This file, not `monitor_logs/momentum_basket_log.jsonl` (see the
section above, now annotated superseded), is where the momentum
strategy's forward record lives.** One row so far, migrated verbatim
from the original (byte-identical on every pre-existing field; two
fields added, `migrated_from` and `check_in_date_note`, documented
below) -- no value was re-derived or recomputed in the move. `entity_id`,
`symbol`, `rank`, and RAW close for each of 147 holdings, `snapshot_date
2026-10-26`, `check_in_date 2027-01-26` (see the uncertainty note
below), `rebalance_horizon_trading_days 63`.

**Tracked in git -- a deliberate `.gitignore` exception, same reasoning
as `data/fibo_live/v1/events.jsonl`** (see that file's own `OPERATIONS.md`
section above for the full argument; restated here, not duplicated at
length): this is this laptop's own dated decision record, not
redistributed NSE data, so the licensing rationale for ignoring the rest
of `data/` does not apply to it. Its evidentiary value depends entirely
on the write having happened BEFORE the check-in outcome exists --
exactly the same "git commit timestamp as independent, third-party-
dated proof" argument `events.jsonl` relies on. The `.gitignore` chain
(`/data/*` -> `!/data/momentum_live` -> `/data/momentum_live/*` ->
`!/data/momentum_live/v1` -> `/data/momentum_live/v1/*` ->
`!/data/momentum_live/v1/baskets.jsonl`) walks back down through every
parent directory per gitignore(5), identical mechanics to the
`fibo_live` chain, confirmed with `git check-ignore -v` and `git add
--dry-run` against only this one path before committing.

**APPEND-ONLY. NEVER EDITED AFTER WRITING.** A basket row, once written,
is not corrected, reformatted, or touched again for any reason --
editing it after the fact would destroy the only thing that makes it
evidence: a dated record that existed before its own outcome did. If a
field is later found wrong, the fix is a NEW row (or a dated correction
note elsewhere), never a rewrite of the original bytes. This is the
same discipline `events.jsonl` already follows.

**What this is: one basket, one window, a single descriptive observation
when it resolves.** Not a validated result and not a second sealed test.
The strategy already passed its one sealed TEST (`FINDINGS.md` Section
2, Study 1) -- this basket does not re-test that, re-open the holdout,
or add statistical weight to it. When `check_in_date` arrives and a
return is finally computable, that return is a single `n=1` descriptive
data point, nothing more -- it does not confirm, refute, or move the
confidence of the sealed-test result either way. Never size, fund, or
act on a live position because of how this one basket resolves.

**Cost model to apply at check-in: the existing tercile model, not a
cost-free number.** `COST_BY_TERCILE_BPS = {"high_liq": 23.0, "mid_liq":
32.5, "low_liq": 118.0}` (round-trip bps), applied per holding using
that holding's own already-recorded `liquidity_tercile` field -- not a
single blended guess across the whole basket. Same model, same
provenance, as the section above.

**Check-in date uncertainty, now recorded IN the record itself, not only
in this doc**: the migrated row's own `check_in_date_note` field spells
out, in the JSON itself, that `check_in_date=2027-01-26` was computed
against a holiday calendar covering 2016-2026 only, that 2027-01-26 is
Republic Day (a fixed national holiday the uncovered calendar could not
catch), that the true 63rd NSE trading day is very likely 2027-01-27 but
NOT confirmed, and that **the 2027 NSE holiday calendar must be loaded
into `data_layer.nse_holidays` and this date re-verified before
check-in is acted on**. `check_in_date_calendar_uncertain: true` is the
machine-readable flag; `check_in_date_note` is why, so a reader of the
record alone -- without this doc -- still gets the full warning.

**Benchmark correction, appended 2026-10-31 (line 2 of the file, the
original line 1 untouched)**: the original snapshot captured no
benchmark level -- `index_eod` was stale (last date 2026-09-18) at write
time. `index_eod` was backfilled the same day via `scripts/
backfill_nifty_index.py` (the project's existing, previously-unscheduled
NSE index-close ingestion path, `src/data_layer/index_nse.py` -- it has
no cron/dead-man's-switch of its own, unlike `fibo_morning`/`fibo_
evening`; its own `fetch_log` had not been touched since the module was
written on 2026-09-23, which is why the table was stale in the first
place). The backfill is now current through 2026-10-30 (28 new dates
`ok`, one `no_data` on 2026-10-20 -- a real NSE holiday, not a fetch
failure). A new JSON line, `schema: "momentum_basket_correction_v1"`,
was appended with NIFTY50's OHLC for 2026-10-26 (close **22753.20**),
referencing the original row by its own natural key
(`corrects_snapshot_date: "2026-10-26"`, `corrects_recorded_at`) rather
than editing it -- the same append-a-new-row-referencing-the-original
convention `src/fibo_live/eventlog.py`'s own correction events use
(`data_correction`/`watchlist_run_correction` in `events.jsonl`:
a new row with a foreign key back to the thing being corrected, never a
rewrite). Captured on 2026-10-31, before the 2027-01-26/27 check-in and
before any return exists -- fetching this later, at check-in, would be
reconstruction after the fact, not a benchmark level known at snapshot
time.

## `index_eod` now backfilled with the evening job, not a one-off script

**The staleness above was a scheduling gap, not a broken script.**
`src/data_layer/index_nse.py` / `scripts/backfill_nifty_index.py` worked
correctly when run -- it just had no recurring job of its own, unlike
`prices_eod` (`fibo_morning`/`fibo_evening`) or the options-depth
collector. Written and run once, 2026-09-23; never run again until
2026-10-31, by which point it was over a month stale.

**Fixed by adding the backfill to `scripts/fibo_evening.py`'s own run,
not a new scheduled task** -- the reasoning: `index_eod` and `prices_eod`
need the same fresh-data window (NIFTY50's close for the same trading
day the bhavcopy fetch just confirmed), so piggybacking on the job that
already runs nightly and already resolves that date (`data_date`) is
simpler and more reliable than standing up a second cron/Task Scheduler
entry that could itself drift out of sync. Inserted right after
`data_date` is resolved, BEFORE the watchlist-idempotency early return
(same placement principle as the options-depth health line already
there -- a maintenance/health step should fire on every run, not only
on runs that go on to compute a new watchlist). Calls `backfill_index_
range(con, date(2016,1,1), data_date, RAW_INDEX_DIR)` every run -- the
same unbounded-start convention `backfill_nifty_index.py` already uses,
cheap even run nightly because `fetch_log` makes every already-covered
date an instant skip (no network call), and bounded to `data_date`
(never `date.today()`) so this job never reaches for an index date ahead
of the equity data it just confirmed exists.

**Logs one line every run, the same way the options-depth health check
does** (`scheduler.log`, via `make_logger()`): `"NIFTY50 index backfill:
N new date(s) loaded, M no_data this run; index_eod {has|MISSING} a row
for <data_date>."`, plus a loud `WARNING` line if `index_eod` still has
no row for `data_date` after the backfill (NSE's index file not yet
published, or a genuine fetch failure) -- visible in `scheduler.log`
going forward instead of silently drifting stale again, unnoticed, the
way it did for five weeks before this was added.

## STANDING RULE: any study comparing two or more configurations must compute the minimum detectable difference BEFORE the preregistration is finalized

**This is the second time, not the first, that a fully-specified
comparison study turned out to be unanswerable by its own data --
discovered only after the full design was already locked.**
`FINDINGS.md` Section 12 (momentum + earnings-yield combination): a
plausible effect needed 8-72 years of data to distinguish from noise,
depending on which metric and which assumed true effect size, found
only after `PREREGISTRATION_COMBINATION.md` was drafted in full.
`PORTFOLIO_FINDINGS.md` (momentum portfolio construction, 24-
configuration grid): plausible effects needed to be 10-20x larger than
anything concentration/weighting/rebalance could realistically produce,
found only because this study's OWN preregistration happened to require
the power calculation as an explicit, separate step before the grid --
which is what caught it before 23 configurations' worth of compute (and,
worse, 23 uninterpretable p-values) were spent on a comparison that
could never have resolved anything.

**The rule, going forward, for any future study in this project whose
verdict rests on configuration A beating configuration B (or a null, or
a prior finding) by some margin**: compute the minimum detectable
difference from the DATA'S OWN OBSERVED VARIANCE first -- before the set
of configurations to test, the significance threshold, or the decision
rule is finalized in the preregistration, not after. Per `FINDINGS.md`
Section 12's own discipline (still the right discipline, restated here
as a standing rule rather than a one-off practice): compute this from
VARIANCE ONLY, never from a mean or an already-observed effect -- sizing
a test's power using a result you have already seen is the same
post-hoc reasoning this project's whole preregistration discipline
exists to prevent. If the minimum detectable difference is implausibly
large relative to any real-world effect the comparison could plausibly
produce, that is itself the finding, reported as such, and the full
comparison is not run -- exactly what `PREREGISTRATION_PORTFOLIO.md`'s
own Section 7/Section 11 Step 2 structure already enforced, and why it
is now the template for every future comparison study, not just this
one.

## STANDING RULE: a bug that affects SELECTION must have its blast radius measured in BOTH directions, not only on the already-selected population

**Discovered live, on Bug #18 (BUGS.md), the two-scale-method defect
behind `FIBO_FINDINGS.md` Section 11.** The first blast-radius
measurement checked only one direction: of the Fibo sealed test's 188
trades and the DEV window's 67, how many would have been REJECTED under
the corrected scale. That measurement was accurate as far as it went --
9 of 188 and 5 of 67 -- but it answered only half the question, because
it could only see the population the bug had already let through. It
never checked the much larger population on the other side of the same
decision boundary: of the ~20,000 DEV-window days the ORIGINAL code
rejected as `SETUP_OFF`, how many should have been accepted under the
corrected scale? That question was not "not yet answered" -- it was not
asked at all, because the task as first scoped (re-measure the known
trade list) never pointed at the rejected population.

**The reverse direction turned out to be 6x larger than the one that was
checked.** The DEV window's full, honest recomputation did not shrink
67 trades to 62 (the expected "minus the 5 bad ones") -- it grew to 120:
the same scale defect that falsely INCLUDED 5 trades also falsely
EXCLUDED 58 others, net +53. A selection-stage bug, by construction, has
exactly two failure modes -- false positive and false negative -- and a
blast-radius measurement that only samples the already-selected side of
the boundary structurally cannot see the other one, no matter how
carefully it checks the side it does sample.

**The rule, going forward**: when a bug is found to affect SELECTION
(not just a recorded price, return, or other value on an
already-selected row), the blast-radius measurement must cover BOTH the
already-selected population (did the bug let in rows that shouldn't be
there) AND the rejected population (did the bug keep out rows that
should be there) -- before any fix is scoped as "remove N known-bad
rows." If only the selected side is checked, say so explicitly in the
report rather than letting a partial measurement be read as the full
one; a reader who sees "9 of 188 affected" with no mention of the
rejected side has no way to know the other side was never looked at.

## STANDING RULE: a rule expressed in CANDLES silently changes its real-time meaning when candle size is the variable under test

**Discovered at the Phase 1 feasibility check for Liquidity Study E
(timeframe comparison, `LIQUIDITY_E_FINDINGS.md`), before any DEV trade
was computed.** Study E proposed comparing 5-minute vs 1-hour
sweep-and-reclaim confirmation, reusing `poc.v4.find_sweep`/
`find_reclaim` unchanged on both candle widths -- deliberately, so the
comparison would run through identical code. The reclaim rule itself,
`RECLAIM_WINDOW_CANDLES = 3`, was never touched. But "3 candles" is 15
minutes at 5-minute granularity and 3 hours at 1-hour granularity -- a
12x difference in real-time patience that moved WITH the variable the
study intended to isolate, not independently of it. The two arms would
have differed in both confirmation granularity and reclaim patience at
once; any observed difference between them could not have been
attributed to timeframe alone. A sample-based feasibility estimate
caught this before the ~45-50 hour full run, not after it -- the
mechanism was also the reason the hourly arm produced MORE sample
trades than the 5-minute arm, not fewer, directly contradicting the
pre-committed prediction (which reasoned from Studies C's and D's own
"slower confirmation discards winners" finding, an analogy that only
holds when the real-time window is actually held constant, which it was
not here).

**The rule, going forward**: before finalizing any study that varies
candle width (or any other time-bucketing granularity) as the
independent variable, every OTHER rule in that study expressed as a
candle count ("N candles," "within 3 bars," a lookback of "K candles")
must be re-stated in real time (minutes) and held constant across arms
-- or the preregistration must say explicitly that it is deliberately
letting that window vary too, and interpret any result accordingly.
Silence on this point is not neutral: a candle-count rule reused
unchanged across differently-sized candles is not "the same rule
applied at a different resolution," it is a different rule, and a
study that doesn't notice is comparing two things at once while
reporting it as one.

**Reusable implementation notes from the same feasibility check** (not
standing rules, just facts worth not re-deriving for the next
hourly-candle study in this project): (1) the day's last hourly bucket
(15:15-15:30, a 15-minute partial) is eligible to serve as a sweep or
confirmation candle like any other -- established precedent from
`poc.v3.find_entry_v3`, which uses the bucket's own actual `bucket_end`
for the close timestamp rather than an assumed fixed offset, not
re-derived for Study E's own Phase 1 sample. (2) The first hourly
bucket (09:15-10:15) is excluded from sweep eligibility by construction
whenever `poc.v4.find_sweep` is reused unchanged on hourly candles --
it filters to `ts >= ENTRY_WINDOW_START` (09:45) using each candle's
own START time, and the first hourly bucket starts at 09:15, before the
window opens. A real asymmetry with no 5-minute-arm equivalent (whose
first in-window candle starts exactly at 09:45), worth stating
explicitly in any future study's own preregistration rather than
discovering it mid-run.

## The Phase 1 feasibility gate paid for itself a second time -- Liquidity Study F, before any preregistration was written

Study F (`LIQUIDITY_F_ABANDONED.md`) proposed fixing Study E's own
confound by holding the reclaim window's WIDTH constant in real time
(15 minutes, regardless of the sweep's own timeframe) -- the correct
fix for the lesson this file's own entry above records. It did not,
however, hold the window's START constant: establishing a sweep on an
hourly candle means the sweep is only knowable at that candle's close,
so the reclaim check could not start until up to 55 minutes (averaging
roughly 30) after the sweep's own extreme occurred, against ~5 minutes
for Studies A and B. That uncontrolled latency, not the sweep's own
timeframe, turned out to dominate the result -- roughly doubling the
trade count against the direction the coarser grid alone predicts, and
making the comparison unidentifiable (no outcome could be attributed to
timeframe alone) rather than merely confounded.

**This is the second time the Phase 1 feasibility-estimate-first
discipline has caught a fatal design problem before any backtest
compute was spent on it, in immediate succession within the same study
family.** Study E was caught before an estimated ~45-50 hour run; Study
F before an estimated ~37 hour run; neither ever reached a
preregistration, let alone a DEV backtest. The discipline itself (an
explicit, approval-gated Phase 1 step, required before any
preregistration is written) is now validated twice in a row, not just
once -- worth treating as load-bearing for every future comparison
study in this project, not only the Liquidity family.

## STANDING RULE: reconcile stage counts before interpreting any result

**RECONCILE STAGE COUNTS BEFORE INTERPRETING ANY RESULT.** Before reading
the numbers from any stage, check its row counts against the prior
stage's counts, unscaling where a sample fraction was applied, and check
that the buckets sum to their parent. A mismatch is a defect until
explained.

This caught the withdrawn Study F measurement (`MEASUREMENT_F_REJECTED_
BUCKETS.md`), where the selected (`RECLAIMED`) bucket reconciled cleanly
against Phase 1's own counts and both rejected buckets (`NOT_RECLAIMED`,
`SWEEP_EXTENDED`) were short by roughly 15x. The result had plausible
signs and narrow confidence intervals and was wrong -- a biased
subsample, not a measurement, produced by a counterfactual that
re-detected its own setup instead of reusing the one already found
(`PROJECT_CONTEXT.md` §7 finding #14). Nothing about the numbers
themselves looked wrong; only the arithmetic against the prior stage
did.

## STANDING RULE: documentation facts are updated by search, not by section

**DOCUMENTATION FACTS ARE UPDATED BY SEARCH, NOT BY SECTION.** When a fact
changes, grep for every statement of that fact across all documents and
update them in one commit. Do not act on an instruction that names
specific sections -- treat the named sections as where the issue was
noticed, not as the scope. This rule exists because the same
fix-where-noticed defect was committed twice in documentation on
2026-11-07, in instructions about that very defect, both times caught by
flagging rather than editing.

## STANDING RULE: adjacent staleness -- same fact fix it, different fact flag it

**When you spot adjacent staleness while executing an instruction: if it
is the SAME fact as the one being corrected, fix it in the same commit
and report that you did. If it is a DIFFERENT fact, flag it and do not
edit.** Both of tonight's cases were the same fact and should have been
swept without asking.

## STANDING RULE: a flag written inside a per-study document is not a correction

Any defect or discrepancy flagged inside a per-study document (a
preregistration, a findings record, a closure note) must also be recorded
in `OPERATIONS.md` or `PROJECT_CONTEXT.md` §7 **in the same commit**, or it
does not count as recorded. POC V3, V4, and V5 each wrote down, in their
own text, that the family's Bonferroni denominator was stale -- and it
stayed stale through V5, because nothing carried that flag anywhere a
later session would see it without re-reading all five documents in
sequence. A flag that lives only in the file where it was noticed has the
same blast radius as a bug fix applied only where it was noticed (finding
#4) -- it is the same defect shape, one layer up, in documentation instead
of code.

## STANDING RULE: a figure is not a project fact until it is committed

**A FIGURE IS NOT A PROJECT FACT UNTIL IT IS COMMITTED.** Statements made
in conversation, including mine and including instructions that assert a
number as settled, are not records. If a figure cannot be traced to a
committed file, it is UNVERIFIED regardless of who stated it or how
confidently. Three instances on 2026-11-07: a document described as handed
over that had never reached the machine, a numbered findings ledger
referenced before it existed in the repo, and Liquidity E/F Bonferroni
figures asserted as settled that exist only in chat.

## Evening job dead-man's switch (healthchecks.io), added 2026-11-15

**Same defect shape as the morning job's own heartbeat (above), found one
layer up, in the place the original fix never reached -- `PROJECT_CONTEXT.md`
Section 7 finding #4 ("fixed where noticed, not everywhere the pattern
recurs").** A 2026-11-15 health check of the forward test found the
evening job (`scripts/fibo_evening.py`, Windows Task Scheduler, 18:30
IST on the laptop) had produced no watchlist for 7 straight trading days
(2026-11-06 through 2026-11-13). Of the 10 failure-days found in that
check, 3 (2026-10-29, 2026-11-11, 2026-11-12) have **zero** entries in
`data/fibo_live/scheduler.log` -- Task Scheduler never launched
`python.exe` at all. No exception handler, log line, or email-on-error
inside the script could ever have detected those three days, because the
process never started to run any of that code. This is caught not by
recording it here as a flag -- that alone would just repeat the mistake
finding #15 names ("a flag recorded in a per-study document is not a
correction") -- but by escalating it to a monitored, independent check.

**Mechanism**: `src/fibo_live/heartbeat.py`'s `ping_evening_heartbeat`
does a GET to a healthchecks.io ping URL
(`FIBO_EVENING_HEALTHCHECK_URL` in `.env`, never committed). Called as
the **LAST statement** of `fibo_evening.py`'s `main()` -- only on the two
outcomes that represent a fully successful run (the normal
watchlist-computed path, and the recognized idempotent-skip path) --
never from the `run_unattended` wrapper, never at the top of `main()`,
and never on a stale-data refusal, a no-data skip, or an unhandled
exception. This is the mirror image of the morning job's own heartbeat,
deliberately: the morning job pings FIRST, 4x/day, to answer "did a run
happen at all" regardless of outcome; the evening job runs once/weekday
and is expected to fully succeed every time, so its ping answers "did it
reach the end" -- any failure between the start of `main()` and that
last line, including Task Scheduler never starting the process, leaves
the check overdue.

**Check configuration** (healthchecks.io project `trade_v2`, check name
"Fibo evening job"): cron schedule `30 18 * * 1-5`, timezone
`Asia/Kolkata`, grace time 1 hour (alerts by ~19:30 IST if no ping
arrived), email notification to the account owner.

**Verified live, 2026-11-15, by test not by reasoning**:
- A real successful ping was sent from this laptop and confirmed on the
  healthchecks.io dashboard ("Status: new -> up").
- Two new integration tests
  (`tests/test_fibo_evening_heartbeat_wiring.py`) reproduce the two
  failure shapes actually observed live -- a `GitPullError` from
  `pull_before_appending` (the 2026-11-06 through 2026-11-13 failures)
  and a locked-`warehouse.duckdb` `OSError` (2026-10-27, 2026-11-03) --
  run through the real `run_unattended` wrapper, and assert
  `requests.get` is never called in either case (monkeypatched to raise
  if it is). Both pass.
- Four unit tests (`tests/test_fibo_evening_heartbeat.py`) cover
  `ping_evening_heartbeat` itself: missing env var, successful ping,
  non-2xx response, and a network exception -- all fail-soft, never raise.
- The alert path itself was verified end-to-end, not assumed: an
  explicit failure signal (`GET .../fail`) was sent to the real check,
  the dashboard recorded "Status: up -> down", and a "DOWN | Fibo evening
  job" email was confirmed delivered to the account's inbox at the same
  timestamp. The check was then restored to "up" with a normal success
  ping before this entry was written, so Monday 2026-11-16's real
  18:30 run starts from a clean state.
- Two pre-existing tests (`tests/test_fibo_evening_staleness_ordering.py`)
  were found, while adding this, to never have mocked
  `backfill_index_range` -- they were making a real network call to NSE's
  index archive on every run, which produced a native access-violation
  crash live during this change. Unrelated to the heartbeat; fixed in the
  same commit as adjacent staleness found while executing this work (see
  "STANDING RULE: adjacent staleness" above), and flagged here rather
  than silently folded in.

**What this does not catch**: a run that starts, reaches the ping, and
still produced wrong output -- same stated limitation as the morning
job's own heartbeat. It also does not catch a healthchecks.io outage or
an email-delivery failure on the alerting side; that residual is the same
one the morning job's external-pinger design already accepts (see
"External pinger" above) and is not re-solved here.

**Grep for the same shape elsewhere, per finding #9 (blast radius in both
directions) and finding #4 -- fixed in the same pass, not recorded as a
future candidate** (that would have repeated finding #15's exact
mistake). See "Options-depth collector dead-man's switch" below for the
fix. The grep itself, run against this machine's actual live
`Get-ScheduledTask` list (not just the `*_task.xml` files committed to
this repo, which can go stale) and this repo's GitHub Actions workflows:

| job | recurring? | verdict |
|---|---|---|
| `FiboEvening` | yes, weekdays | covered (above) |
| `TradeNew_OptionsDepth` | yes, weekdays 10:30/12:30/14:30 | **fixed below** |
| `TradeNew_BoxTheoryDevRun` | **no** -- one-shot `MSFT_TaskTimeTrigger`, already fired once (2026-10-17), no `NextRunTime` | out of scope -- not a recurring job, box theory is closed (`PROJECT_CONTEXT.md` Section 5) |
| `TradeNew_OptionsDepthTest` | **no** -- one-shot, already fired once (2026-10-12, killed mid-run per its own `LastTaskResult`), no `NextRunTime` | out of scope -- `test_options_depth.py` is explicitly a one-off manual probe, not a build artifact |
| `nse-pit-bhavcopy-probe` | yes, daily | out of scope -- runs `C:\projects\trade-info\ops\poll_bhavcopy.py`, a **different project's repo**, not this one |
| `fibo_morning.yml` (GitHub Actions) | yes, 4x/day via cron-job.org | already covered, before this session (healthchecks.io heartbeat, "External pinger" above) |
| `probe_github_actions.yml` (GitHub Actions) | **no** -- `workflow_dispatch` only, no `schedule:` | out of scope -- manual-trigger probe, nobody expects it to fire unattended |

No other recurring, in-scope scheduled job with this gap exists as of
2026-11-15.

## Evening job moved to 20:00 IST (from 18:30), 2026-11-15

**Rationale**: the dead-man's switch above does not ping on a stale-data
refusal (by design -- a refusal is a real problem, not a success). That
means a late NSE bhavcopy can, in principle, produce a DOWN alert on top
of `notify_evening_skipped`'s own email -- and a dead-man's switch that
cries wolf stops being read. `PROJECT_CONTEXT.md`'s own operational
constraints already noted "running it late is fine and actually safer
for bhavcopy availability" before this change. 20:00 also overlaps more
of the window this laptop is typically on than 18:30 does.

**The historical rate was checked, not assumed, and does not support the
premise as stated.** `fetch_log` has exactly 14 same-calendar-day NSE
bhavcopy fetch attempts for the evening job's own trade dates
(2026-10-08 through 2026-11-05 -- the entire history available; there is
no larger or independent sample, since the main warehouse's historical
bhavcopy load was a one-time bulk backfill, not a daily same-day fetch).
Of those 14:

| trade_date | attempted_at (IST) | status | why |
|---|---|---|---|
| 2026-10-11 | 18:33 | no_data | **Sunday** -- not a trading day, a weekend catch-up misfire, not a late bhavcopy |
| 2026-10-20 | 19:53 | no_data | **confirmed NSE holiday** -- same, not a late bhavcopy |
| 2026-10-27 | 16:04 | error | DuckDB lock conflict (see "DuckDB lock" section) -- unrelated to bhavcopy timing |
| remaining 11 | 18:30-22:44 | ok | — |

**Zero of the 11 genuine-trading-day attempts found NSE's bhavcopy
unavailable**, at attempt times ranging from 18:30 to 22:44 (several
already well past 20:00, all still succeeded). The two real
`notify_evening_skipped` emails this forward test has ever sent
(2026-10-09 "missing bhavcopy", 2026-10-11 "stale data") are not
late-bhavcopy cases either: 2026-10-09's was Bug #15 (a fetch attempted
at 00:23, hours before that day's market even opened, wrongly cached as
a confirmed holiday -- fixed 2026-10-11, cannot recur) and 2026-10-11's
is the same Sunday misfire as the row above.

**A second reason the feared scenario is rarer than it looks**: an
ordinary single evening's late bhavcopy does not reach `StaleDataError`
at all under the current code. `main()`'s backward-walk silently falls
back to the prior trading day's already-loaded data, which collapses
`target_trade_date` to a day that the PRIOR evening's run already
computed a watchlist for -- so `already_has_watchlist_run` recognizes it
as the idempotent-skip case (which pings the heartbeat as healthy, not a
refusal) rather than an error. `assert_data_current`'s `StaleDataError`
only fires past a 3-calendar-day gap (`DEFAULT_MAX_STALENESS_DAYS`) --
i.e. roughly two consecutive missed days, which has not yet occurred in
this forward test's history.

**Conclusion, stated against the ~5% concern threshold**: the measured
same-day failure rate at whatever time the job actually ran (18:30-22:44
in the available sample) is 0/11 genuine trading days, not ~11%, and the
mechanism that would have to fail for a refusal to fire at all (two
consecutive late bhavcopy days) has never been observed. This does not
mean the 18:30-specific risk is zero going forward -- 11 attempts is a
thin sample, concentrated in October-November 2026, and says nothing
about NSE's behavior on circuit-breaker or settlement-complication days
that have not yet occurred in this window. The move to 20:00 is made
anyway, because the stated rationale (bhavcopy availability, laptop
uptime) holds independent of this rate, but it should be read as a
precaution against a risk that has not materialized yet, not a fix to an
observed ~11% failure rate -- that figure does not reproduce from this
project's own `fetch_log`.

**Confirmed unaffected by this change**: `notify_evening_skipped` (the
email sent on a genuine `StaleDataError` or empty-warehouse refusal,
`fibo_evening.py`) is independent of both the heartbeat and the schedule
time -- still called in both refusal branches, unchanged.

**Changed**: healthchecks.io "Fibo evening job" check's cron schedule
(`30 18 * * 1-5` -> `0 20 * * 1-5`, same timezone `Asia/Kolkata`, same 1
hour grace); the live `FiboEvening` Windows Task Scheduler trigger
(`Set-ScheduledTask`, confirmed via `Get-ScheduledTask` --
`StartBoundary` now `20:00:00`, `DaysOfWeek` and all other settings/
action/principal unchanged); `scripts/_fibo_evening_task.xml` (the
committed reference export, re-synced from the live task via `schtasks
/query /xml` so it stays reproducible); `PROJECT_CONTEXT.md` Section 2's
two 18:30 references. The "Evening job dead-man's switch" section above
is left describing 18:30 because that is what was actually true and
verified at the time it was written (2026-11-15, before this move) --
not edited, per this project's own discipline against rewriting a
record after the fact; this section is the amendment.

## Options-depth collector dead-man's switch (healthchecks.io), added 2026-11-15

**Fixed in the same pass the gap was found** (see the table above) --
`src/options_depth/heartbeat.py`, a DUPLICATE of `src/fibo_live/
heartbeat.py` (not a cross-package import -- see that module's docstring
and `options_depth/__init__.py`'s own "nothing in those packages is
imported or modified here" rule; `options_depth/scheduler_support.py`
already set this precedent for this exact package).

**Shape, deliberately different from the evening job's**: this collector
runs 3x/trading day on fixed Task Scheduler triggers (10:30/12:30/14:30
IST) regardless of NSE's holiday calendar. Pinging only on a fully
successful snapshot would alert on every single market holiday -- the
precise "crying wolf" mistake the evening job's 18:30->20:00 move (above)
was made to avoid. The ping therefore fires on **both** outcomes that
represent correct, intended behavior: a recorded snapshot, and
`check_market_hours()` correctly refusing to run (weekend, holiday,
outside session) -- never on a login failure, a spot-fetch failure, a
stale-session detection, zero resolved contracts, or zero rows fetched
across every chunk, all genuine problems that must surface.

**Check configuration** (healthchecks.io project `trade_v2`, check name
"Options depth collector"): cron schedule `30 10,12,14 * * 1-5` (one cron
expression, comma-separated hours, matching all three trigger times
exactly), timezone `Asia/Kolkata`, grace time 30 minutes (tighter than
the evening job's 1 hour -- pings are only 2 hours apart at this cadence,
and each run completes in well under a minute), email notification to
the account owner.

**Verified live, 2026-11-15, by test not by reasoning**, same method as
the evening job:
- 4 unit tests (`tests/test_options_depth_heartbeat.py`): missing env
  var, successful ping, non-2xx response, network exception.
- 4 integration tests (`tests/test_options_depth_heartbeat_wiring.py`),
  run through the real `main()`: a non-trading-window refusal pings
  (proving the holiday case above is actually handled), a login failure
  and a spot-fetch failure both leave `requests.get` uncalled
  (monkeypatched to raise if it is), and a full successful run (fake
  spot + one fake contract + one fake chunk) pings.
- A real successful ping was sent from this laptop and confirmed on the
  healthchecks.io dashboard ("Status: new -> up").
- An explicit failure signal (`GET .../fail`) was sent to the real check;
  the dashboard recorded "Status: up -> down", and a "DOWN | Options
  depth collector" email was confirmed delivered to the account's inbox
  at 20:09, the same timestamp. Restored to "up" with a normal success
  ping immediately after.
- Full `fibo`/`options_depth` test selection: 185 passed, 0 failed.

**What this does not catch**: same stated limitation as both other
heartbeats in this file -- a run that starts, reaches the ping, and still
recorded wrong data; a healthchecks.io outage; an email-delivery failure.

## git pull --ff-only was a single-writer assumption in a two-writer system -- fixed 2026-11-15

**Root cause, stated plainly**: `pull_before_appending` (`src/fibo_live/
git_sync.py`) used `git pull --ff-only`, which only ever succeeds if the
laptop's local history is a strict subset of origin's. Its own docstring
said so explicitly: "fibo_morning.py must be the ONLY thing that ever
commits to this repo from anywhere else." That assumption was false from
the day the morning job moved to GitHub Actions (2026-10-16) -- GitHub
Actions and this laptop are two independent writers to the same
`events.jsonl`, so a diverged history (the laptop has a commit origin
lacks, origin has a commit the laptop lacks) is the NORMAL state, not an
error. `--ff-only` treated it as fatal every time, with no automatic
recovery: 7 straight trading days, 2026-11-06 through 2026-11-13, every
single evening run aborted at this exact line before touching anything
else.

**Fix**: `git pull --no-rebase` (explicit, regardless of this machine's
`pull.rebase` config -- never `--ff-only`, never a rebase) plus a new
`.gitattributes`: `data/fibo_live/v1/*.jsonl merge=union`. The file is
append-only and every line carries its own timestamp, so line order is
not semantically load-bearing -- exactly the precondition a union merge
(keep both sides' lines, never a manual conflict) needs to be safe.
**No rebase, anywhere in this fix**: rebase rewrites committer
timestamps, and this project's entire provenance argument (`git_sync.py`'s
own module docstring, `FIBO_FINDINGS.md`) depends on a commit's timestamp
being untouched evidence that an event was logged before its outcome was
known. A merge commit's own (new) timestamp never alters the timestamps
already recorded on the commits it merges.

**A known, accepted limit, not papered over**: the union driver's own
guarantee is not airtight -- a genuinely overlapping edit (both sides add
a line with the same `event_id`, surrounded by other distinct lines) can
still produce a literal duplicate line in the merged file (proven live,
not assumed, in `tests/test_fibo_git_union_merge.py`'s second test).
`fibo_live/eventlog.py`'s `read_events` now dedupes by `event_id`,
keeping the first occurrence, as the actual guarantee the system relies
on -- every reader in this codebase (`fibo_morning.py`, `fibo_evening.py`,
`src/reports/fibo_live_web.py`) goes through `read_events`, never a raw
file read, so this closes the gap for the whole system, not just one
caller.

**Verified by test, not reasoning**: `tests/test_fibo_git_union_merge.py`
(2 tests, real git subprocesses, no mocking) reproduces the two-writer
shape directly -- distinct events from both sides merge with no loss and
no duplication; a forced overlapping duplicate-`event_id` case shows the
raw merged file CAN still duplicate a line, and `read_events` collapses
it back to one. `tests/test_git_sync_pull.py` gained a new test,
`test_merges_cleanly_when_laptop_and_origin_have_both_diverged`,
reproducing the literal historical failure (laptop has an unpushed
commit, origin has a commit the laptop lacks) through `pull_before_
appending` itself, proving it no longer raises `GitPullError`.
`tests/test_fibo_eventlog_dedupe.py` (4 tests) covers the dedupe logic in
isolation. All 10 new/changed tests pass; full `fibo`/`options_depth`
selection unaffected.

**Did today's incidental merge commit already resolve the divergence?
Yes -- and that is luck, not a fix.** Commit `679fdac` ("Merge
remote-tracking branch 'origin/main'"), timestamped 2026-11-15 17:55:45,
landed on this machine from unrelated work (a lead-lag study commit made
locally interleaved with the morning job's own `0753fb6`/`398a5c1`/etc.
"Fibo morning events" commits) minutes before this health check began --
confirmed via `git status -sb` showing `main...origin/main` with no
ahead/behind count, i.e. genuinely in sync right now. **That merge was
not produced by any mechanism this project controls or can rely on
recurring** -- it happened to occur because another line of work on this
same machine triggered an ordinary `git pull`/merge at the right moment,
not because anything watches for or resolves Fibo's own divergence. Had
that unrelated work not happened today, the evening job would still have
been stuck on 2026-11-13's `GitPullError` through Monday 2026-11-16
18:30 (now 20:00) and beyond. The code fix above is what actually
prevents recurrence -- the incidental merge only explains why the repo
happened to be unblocked before this fix landed, not why it is safe
going forward.

## warehouse.duckdb lock conflict -- retry with backoff, and who actually holds it, 2026-11-15

**Cost 2 forward-test days before this fix**: 2026-10-27 and 2026-11-03,
`fibo_evening.py` aborted immediately (`_duckdb.IOException: ... The
process cannot access the file because it is being used by another
process.`) the instant it tried to open `warehouse.duckdb`. Confirmed
live, not assumed: `duckdb.connect()` raises this INSTANTLY when another
process already holds the file open on Windows -- it does not block and
wait on its own -- reproduced directly with two concurrent Python
processes, byte-for-byte the same error text as the historical log lines.
This means a bounded sleep-and-retry genuinely helps for a transient
hold, which is exactly what was added:
`scripts/fibo_evening.py::_open_warehouse_with_retry` -- 5 attempts,
exponential backoff (3/6/12/24s), well inside the Task Scheduler task's
15-minute execution limit. On exhaustion it calls `sys.exit(1)`
deliberately (a `SystemExit`, not a raised exception) so it survives
`run_unattended`'s `except Exception` and actually terminates the process
non-zero -- Task Scheduler's own run history (`Get-ScheduledTaskInfo`'s
`LastTaskResult`) becomes a second, independent signal on top of the
dead-man's switch already going overdue (the heartbeat is never reached
either way). This is the one deliberate exception to "a crashed run must
never block the next scheduled one" in this file -- safe here because
Task Scheduler fires on its own schedule regardless of the previous run's
exit code; nothing in this task's configuration retries or reschedules
based on `LastTaskResult`.

**Who actually holds the lock -- checked, not guessed, per the explicit
ask ("if it is the options-depth collector or a stray Streamlit session,
say so")**:
- **The options-depth collector is structurally ruled out, not just
  unlikely.** `src/options_depth/writer.py` never imports `duckdb` and
  never opens `warehouse.duckdb` or any `.duckdb` file at all -- it
  writes only a CSV (`data/options_depth/v1/nifty_depth_log.csv`). No
  lock contention with this file is possible from that process, same
  conclusion (different file, same verification method) as this file's
  earlier "NOT a lock conflict with the options backfill" entry above
  for `data/options_history/options_history.duckdb`.
- **`scripts/serve_screener.py`** opens a read-only connection but
  explicitly calls `con.close()` right after building its in-memory
  cache, before serving anything -- ruled out.
- **The prime suspect, by elimination: `scripts/research_app.py`'s
  Streamlit research browser.** `@st.cache_resource` caches a read-only
  `warehouse.duckdb` connection for the ENTIRE Streamlit server process
  lifetime -- never explicitly closed anywhere in that script. It is the
  only long-lived process anywhere in this codebase that holds this
  specific file open indefinitely once started. Confirmed mechanistically
  (two concurrent Python processes, one holding a read-only connection,
  the second's read-write `connect()` call fails with the exact
  historical error text) -- but NOT confirmed as the actual cause on
  2026-10-27/2026-11-03 specifically, since nothing audits which process
  had the file open at those exact timestamps; no Streamlit process was
  running on this machine at the time of this check (2026-11-15). Stated
  as the leading candidate by elimination, not as a closed finding.

**UPDATE 2026-11-16, re-examined because the elimination above was done
before an important fact was known**: this session's events.jsonl
hardening work (BUGS.md Bug #24) found 5 test files
(`test_adjustment_factors.py`, `test_fibo_price_scale.py`,
`test_fibo_scale_probe.py`, `test_isin_lineage.py`,
`test_momentum_entity_aware.py`) that were silently opening the real
`data/warehouse.duckdb` in WRITE mode (`get_connection`, not
`get_read_connection`) despite only ever reading from it -- a live,
previously-unconsidered candidate for who held the lock on 2026-10-27
and 2026-11-03, since the elimination above never checked whether the
test suite itself was running at those moments. Re-checked, with the
real timestamped evidence this time rather than reasoning from
elimination alone:

- **The historical-rate table earlier in this file (2026-10-27, "16:04")
  is a DIFFERENT event from the one that actually cost a forward-test
  day.** `fetch_log` has an `error` row for trade_date 2026-10-27 at
  `attempted_at` 16:04:03 -- but `scheduler.log` shows the evening job's
  16:01:15 run that day completed successfully (watchlist computed,
  committed, and pushed by 16:03:12), with no second invocation logged
  at 16:04 at all. That fetch_log row is from some OTHER process calling
  the same bhavcopy-fetch-and-log function, unexplained, but not the
  scheduled evening run. The run that actually failed and cost the day
  is logged separately, with a full traceback, at **18:30:04** -- the
  job's normal scheduled time before the 20:00 move.
- **Both real incidents now have an exact Windows PID from the OS
  error text**: `File is already open in ...python.exe (PID 30856)` at
  18:30:04 on 2026-10-27, and `PID 44160` at 18:30:10 on 2026-11-03.
  Neither PID is resolvable after the fact -- no process-list snapshot
  was captured at either moment, and PIDs are not preserved across
  reboots. This cannot be narrowed further than "some python.exe
  process," from the OS message alone.
- **`scripts/research_app.py` did not exist at all until 16:52:31 on
  2026-10-27** (`git log --diff-filter=A`), roughly 48 minutes AFTER
  the (unrelated) 16:04 fetch_log anomaly but 1h38m BEFORE the real
  18:30:04 incident -- so Streamlit was not yet capable of being the
  holder for anything before 16:52 that day, but remains fully possible
  for the actual 18:30:04 failure. The commit log shows a 5.5-hour gap
  with no commits between 17:01:31 and 22:31:59 that day, spanning the
  incident -- consistent with, though not proof of, a freshly-built
  research app being opened in a browser tab and left there. For
  2026-11-03 (a week after research_app.py already existed), the commit
  immediately before the 18:30:10 incident is at 17:37:31, leaving a
  ~53-minute gap before the failure -- also consistent with the same
  pattern, though less pronounced than the first.
- **The 5 write-mode test files cannot be ruled out, but are
  mechanistically a weaker fit than Streamlit, not a stronger one.**
  `scheduler.log`'s own fibo_morning/evening-specific test noise (see
  "Test output was polluting the real scheduler.log," below) is
  clustered at 15:53:21-15:53:35 on 2026-10-27 -- over two hours before
  the 18:30:04 incident, not concurrent with it -- and there is no
  comparable log trace for 2026-11-03 at all. That noise is not
  dispositive either way for THESE 5 files specifically, since none of
  them write to scheduler.log (their fixtures open the warehouse
  directly, silently). But their connections are module-scoped and
  close within however long one test file takes to run -- on the order
  of seconds -- while Streamlit's `@st.cache_resource` connection, once
  opened, stays open for the life of the server process, which this
  project's own TTL fix (above) was written specifically to address.
  For a brief-lived test connection to be the explanation, pytest would
  need to have been running at the exact second of 18:30:0X on TWO
  separate days; for Streamlit, it only needs to have been started at
  some earlier point and left open, which the commit-gap evidence above
  is consistent with on both dates.

**Conclusion: Streamlit remains the leading candidate, now on direct
timeline evidence rather than elimination alone, but this is still not
a closed finding** -- the test-file candidate is real and now
explicitly considered (not simply missed), not excluded with certainty,
and the underlying PIDs are permanently unresolvable. The actual fix
(retry with backoff, above) does not depend on which one it was.

**Verified by test, not reasoning**: `tests/test_fibo_evening_duckdb_lock_retry.py`
(4 tests) -- succeeds immediately when unlocked, succeeds after transient
locks clear within the attempt budget (with the exact exponential backoff
schedule asserted), exits non-zero with the right code after exhausting
all 5 attempts, and confirms `SystemExit` specifically survives
`run_unattended`'s swallow-everything wrapper. `tests/
test_fibo_evening_heartbeat_wiring.py`'s DuckDB-lock wiring test was
upgraded to exercise the real retry-then-exhaust path (previously a bare
`OSError`, now a real `duckdb.IOException` through the actual retry
function) and still proves the heartbeat is never reached.

## Test output was polluting the real scheduler.log -- fixed 2026-11-15

**Found live, during the 2026-11-15 health check**: `data/fibo_live/
scheduler.log` mixed SYM1..SYM16 fixture noise, a `RuntimeError:
simulated network-down failure`, and fake "Angel One login FAILED" lines
into the same file read during that incident review, briefly costing
audit time while each was checked and ruled out as test noise rather than
a real production event.

**Root cause**: `src/fibo_live/scheduler_support.py`'s `make_logger()`
defaulted to the real `SCHEDULER_LOG` path, bound once at THIS MODULE'S
OWN import time. `scripts/fibo_morning.py`/`fibo_evening.py` both call
`log = make_logger()` with no argument at their own module level --
`tests/test_fibo_morning_idempotency.py` (the SYM1..SYM16 fixture file)
correctly monkeypatches `append_event`/`read_events` to a tmp_path, but
never `log`, so every `log()` call reached during those tests wrote
straight into the real file.

**Fix, and a wrong first attempt corrected before it shipped**: the
default now resolves lazily, inside `make_logger()`, at call time. The
first version keyed this on `PYTEST_CURRENT_TEST` -- proven wrong live,
immediately, by running the exact test that caused the original
pollution and watching the real log grow by 29 lines anyway: that env var
is only set once pytest starts RUNNING an individual test, which is
AFTER every test module (including the one whose import already executed
`log = make_logger()`) has been imported during collection. Replaced
with `"pytest" in sys.modules`, true from pytest's own process startup,
before collection -- re-ran the same test, the real log did not move (a
before/after `wc -l` comparison, not just a passing test). Duplicated
into `src/options_depth/scheduler_support.py` (same package-decoupling
convention as everything else in that package).

**Verified by test**: `tests/test_fibo_scheduler_log_test_isolation.py`
and `tests/test_options_depth_scheduler_log_test_isolation.py` (2 tests
each) assert the real mechanism directly, not just the intent. Full
`fibo`/`options_depth` selection (205 tests) run with the real log's line
count checked before and after: unchanged.

**Not fixed, out of scope**: the existing historical pollution already in
`data/fibo_live/scheduler.log` was left as-is -- it is gitignored,
local-only, and not something this fix should silently edit or truncate.

## 2027 NSE holiday master -- checked, not loaded: NSE has not published it yet (2026-11-15)

**UPDATE 2026-11-19**: this entry's own guard description below (refuse
loudly) is now REVERSED -- see `OPERATIONS_UNATTENDED.md`'s "Holiday-
calendar guard now degrades instead of refusing." A one-command loader,
`scripts/fetch_nse_holiday_calendar.py`, also now exists (`OPERATIONS_
UNATTENDED.md`'s "2026-12: load next year's NSE holiday calendar"
entry) -- the "do not fabricate or guess 2027 dates" decision below is
unaffected; this script fetches the real circular, it does not guess.

**Checked at the source, not assumed either way.** NSE's own official
Holidays page (nseindia.com, Resources > Holidays, Equities segment) has
a Year selector whose only option is **2026** -- no 2027 entry exists in
that dropdown at all, confirmed by reading the control's own accessibility
tree (not a screenshot guess). NSE typically issues its following year's
trading-holiday circular in December, not six weeks ahead of year-end --
this is consistent with that pattern, not an anomaly.

**Decision: do not fabricate or guess 2027 dates.** `data/raw/
nse_cm_holidays.pkl` and `data/raw/nse_cm_holidays_fallback.json` are
left exactly as they are (years 2016-2026 only). `src/data_layer/
nse_holidays.py`'s existing `HolidayCalendarMissing` fail-safe (raise,
never silently assume True or False for an uncovered year) is the
correct behavior here and needs no change -- a fabricated 2027 calendar
that turned out wrong would be worse than the current, honest "cannot
verify" state: it could make `next_trading_day`/`previous_trading_day`
silently skip a real trading day or silently trade through a real
holiday, with no error raised to catch it.

**What this means operationally, past 2026-12-31 (six weeks from this
entry)**: both Fibo jobs' `next_trading_day`/`previous_trading_day`
degrade to the documented weekend-only fallback the moment they hit a
2027 date (already-flagged, already-handled degradation, `fibo_evening.py`/
`fibo_morning.py`'s own docstrings) -- logged as a visible WARNING every
time, never silent. The momentum basket's ~2027-01-27 check-in date
(`PROJECT_CONTEXT.md` Section 2) remains calendar-uncertain for the same
reason, unchanged from before this check -- not resolved, because the
underlying uncertainty (NSE hasn't published) is real, not a gap in this
project's own data pipeline.

**The mechanism that actually catches this, added 2026-11-15, is a guard,
not a reminder** (see "Trading-day logic now refuses loudly on an
uncovered year" below) -- `PROJECT_CONTEXT.md` Section 7 finding #15
names exactly why a documented "recheck monthly" intention is not a fix
on its own: a flag nobody is forced to act on dies. `next_trading_day`
(evening) and `previous_trading_day` (morning) now REFUSE LOUDLY the
first time either one is asked to compute past 2026-12-31, instead of
degrading to the weekend-only heuristic -- the evening refusal leaves
its dead-man's-switch heartbeat unreached (a healthchecks.io DOWN alert
the same night), and the morning refusal logs a durable REFUSED
session_status event, same as every other morning refusal. The system
tells us in January; nobody has to remember to ask.

**The monthly recheck note above is kept as a convenience, not as the
mechanism**: re-checking NSE's Holidays page once a month from December
2026 can resolve this BEFORE the guard would ever fire, avoiding a
January outage entirely -- worth doing, but the guard is what makes this
safe even if nobody does.

## Trading-day logic now refuses loudly on an uncovered year, instead of degrading -- 2026-11-15

**REVERSED 2026-11-19** -- see `OPERATIONS_UNATTENDED.md`'s "Holiday-
calendar guard now degrades instead of refusing" for the full reasoning.
Refusing was right for the problem that existed on 2026-11-15 (a human
checking in daily, able to fix it the same day); it is the wrong trade
for the 2026-12/2027-01 unattended window, where refusing means the
forward test silently stops for weeks. Both functions now degrade to
weekend-only and send a loud, independent email instead of stopping the
run. The section below is kept as the historical record of the original
decision and its reasoning, not edited in place.

**Replaced, not just flagged.** `scripts/fibo_evening.py`'s
`next_trading_day` and `scripts/fibo_morning.py`'s `previous_trading_day`
both used to catch `HolidayCalendarMissing` (no calendar entry for a
candidate date's year -- the real, current state for 2027) and degrade to
the old reactive, fetch_log-only heuristic, logging a WARNING but
otherwise proceeding as if nothing were wrong. `PROJECT_CONTEXT.md`
Section 7 finding #15 names this exact shape: a documented intention
("reload the calendar before it runs out") is not a correction, because
nothing forces it to happen -- it dies the moment nobody acts on it.

**Fix**: both functions now let `HolidayCalendarMissing` propagate
uncaught. Each caller handles it as a first-class refusal, not a crash:

- `fibo_evening.py`'s `main()` catches it where `next_trading_day` is
  called, emails `notify_evening_skipped` (reason "holiday calendar
  missing"), closes the connection, and returns -- **before** the
  dead-man's-switch heartbeat call at the end of the function. The
  healthchecks.io check goes overdue the same evening and alerts, the
  same mechanism every other evening failure already uses.
- `fibo_morning.py`'s `main()` catches it around `assert_watchlist_current`
  (which calls `previous_trading_day` internally) and routes it through
  `log_refusal` -- the one durable, visible path every other morning
  refusal (stale watchlist, Angel login failure, etc.) already uses,
  producing a `REFUSED` `session_status` event the same morning.

**Verified by test**: `tests/test_holiday_week_oct2026.py` gained 4 tests
replacing 2 that asserted the old degrade behavior -- `next_trading_day`/
`previous_trading_day` propagate the exception uncaught, the evening
`main()` never reaches the heartbeat and does send the email, and the
morning `main()` logs exactly one `REFUSED` session_status event naming
the holiday-calendar cause. `tests/test_fibo_morning_watchlist_freshness.py`'s
own calendar-missing test was updated to expect `HolidayCalendarMissing`
propagating rather than a wrongly-computed `StaleWatchlistError`. Full
`fibo`/`options_depth` selection (205 tests) and the full repo suite (678
tests, 1 pre-existing unrelated failure -- `test_monitor_persistence.py`,
see BUGS.md/this file's own note on it) both pass.

**What this does NOT do**: prevent 2027 from arriving uncovered -- it
only guarantees the first real computation that needs a 2027 date fails
loudly and visibly instead of quietly guessing wrong. Loading the actual
2027 calendar the moment NSE publishes it is still the real fix; see the
section above.

## research_app.py already opens the warehouse read-only -- and that doesn't eliminate the lock class anyway (2026-11-15)

**Checked, not assumed.** `scripts/research_app.py` imports
`data_layer.db.get_read_connection` (aliased `get_warehouse_con`) and
`fibo.intraday_db.get_read_connection` -- both genuinely pass
`read_only=True` to `duckdb.connect`. There is no `get_connection` (write)
import anywhere in that file, and no raw `duckdb.connect` call either.
**Nothing was changed here because there was nothing to change** -- the
file already does exactly what was asked.

**A second thing worth recording, confirmed live, not assumed**: making
a reader read-only does NOT eliminate the lock-contention class with a
WRITER, contrary to the natural assumption. Reproduced directly with two
concurrent local Python processes on this machine (DuckDB 1.5.5): two
simultaneous READ-ONLY connections to the same file coexist fine; a
single READ-ONLY connection already open in one process still blocks a
second process's READ-WRITE `duckdb.connect()` attempt, with the exact
same "being used by another process" error the evening job hit live.
DuckDB's local-file concurrency model here is N-readers-XOR-1-writer, not
N-readers-AND-1-writer. A long-lived cached connection in
`research_app.py` -- already read-only -- would still collide with
`fibo_evening.py`'s write connection if both happened to be open at once.

**Consequence**: `_open_warehouse_with_retry`'s bounded retry (added
earlier, this file's "warehouse.duckdb lock conflict" section) is not
"defence in depth" behind a primary fix -- for the specific
reader-vs-writer collision this machine can produce, it was, until the
TTL below, the only mitigation available short of never running
`research_app.py` near 20:00, or moving to a setup with real multi-process
read+write support (outside this change's scope, not requested, not
built). Kept as originally
implemented; nothing reverted.

## research_app.py: a 15-minute TTL added to bound the collision window (2026-11-15)

**The correction to record plainly, since the premise behind asking for
this was itself wrong and that matters for anyone reading this later**:
`read_only=True` was ALREADY in place on both of `research_app.py`'s
cached connections before any of this session's changes (see the section
above) -- it is not, and was never going to be, a mitigation for the
specific collision this file documents, because DuckDB's local-file
concurrency model is N-readers-XOR-1-writer: a read-only reader still
blocks a write-mode connection from a separate process. The actual gap
was that `@st.cache_resource` had no TTL at all, so a cached connection
-- read-only or not -- could be held open for as long as the Streamlit
SERVER PROCESS runs, which is unbounded (days, if nobody restarts it).

**Fix**: `_CONNECTION_TTL_SECONDS = 900` (15 minutes) on `_connections()`.
Chosen for how this tool is actually used -- bursty, interactive research
sessions (open, look at a handful of charts, close) -- long enough that
an active session doesn't pay a reconnect on every rerun, short enough
that any session longer than a quick look cycles the connection at least
once.

**What this does and does not guarantee, confirmed live, not assumed**:
Streamlit's `cache_resource` TTL is evaluated LAZILY, on the next call to
the cached function -- there is no background thread that closes an
expired entry on its own (confirmed by reading `streamlit.runtime.
caching.ttl_cache`'s source: `expire()` is only invoked from `__setitem__`,
never from a timer). Verified directly, not inferred: a connection cached
with `ttl=2` seconds, in a process that made no further calls to the
cached function, was still blocking a separate process's write attempt 4
seconds later -- 2x past its own TTL. **This TTL does not guarantee the
connection closes the instant 15 idle minutes have passed while the
process sits untouched.** What it does guarantee: the next time ANYONE
uses the app, a connection older than 15 minutes is discarded and
replaced first. The practical effect is that the realistic exposure
window each day shrinks to "zero interaction with this app in the 15
minutes immediately before the evening job runs," not "any time, for as
long as the server has been running" -- the "hours to minutes" reduction
that was asked for, not an elimination. `_open_warehouse_with_retry`
(`scripts/fibo_evening.py`) remains the backstop for whatever window is
left, and its own failure message now names `research_app.py` as the
likely holder explicitly, with this TTL's actual behavior spelled out, so
the message is actionable rather than just "locked."

**Verified by test**: `tests/test_research_app_connection_ttl.py` (2
tests) -- the TTL is actually wired to the cache decorator (not just
present in a comment), and both connections are still read-only. Checked
by STATIC SOURCE INSPECTION (`ast.parse`), deliberately never by
importing `research_app.py` -- an early draft of this exact test did
import it, which executes `warehouse_con, intraday_con = _connections()`
at module level (plain top-level Streamlit-script code, run
unconditionally on import) and caches the result for the rest of the
process. That draft caused 19 unrelated test errors elsewhere in the same
pytest run (`test_fibo_scale_probe.py`, `test_isin_lineage.py`,
`test_momentum_entity_aware.py` -- all needing a real read-write
connection to the same file) -- a live instance of the exact collision
class this whole section exists to prevent, caused by the verification
test itself. Caught by running the full suite before committing, not by
reasoning about the risk in advance. See item B's conftest-level fix
(below) for the general version of this same mistake.

**The fuller fix, if this recurs after the TTL -- not built, not
requested**: a periodic snapshot/copy of `warehouse.duckdb` for
`research_app.py` to read from instead of the live file would eliminate
this collision class outright (no shared file handle at all). Noted here
as the next step if the TTL proves insufficient in practice, and left
there.

## Fibo TEST window is now visible in research_app.py -- a deliberate exception, with a standing rule (2026-11-16)

`scripts/research_app.py` added three Fibo entries (`fibo_dev`,
`fibo_test`, `fibo_live`, `src/viz/fibo_adapter.py`). `fibo_test` is a
deliberate exception to this tool's own rule that no sealed TEST window
is ever reachable -- justified because `FIBO_FINDINGS.md` Section 13 has
already read this window three times and its verdict is already closed
and recorded (PASS under the measured cost model, FAIL under the
refuted pessimistic one, NO EDGE under the strict original rule --
Section 13j); showing it here is a materiality/sanity-check view, the
same discipline this project already applies to re-reading other
retired windows (`data/holdout_access_log.txt`), never an open
question.

**STANDING RULE, same text as the UI's own persistent banner on
`fibo_test`**: any rule change suggested by looking at these charts must
be registered as a NEW trial with its own pre-registration. It must NOT
modify the running forward test (`scripts/fibo_evening.py`/
`fibo_morning.py`). This window has already been read three times
(Section 6b original, Section 9 first amendment, Section 13 twice); a
fourth read that changes the live strategy's own rules would not be a
materiality check, it would be exactly the "see the failure, then go
measure the input" sequence Section 9h already named as this project's
own recurring risk, now with a UI that makes looking easier and
therefore the temptation to act on what is seen correspondingly larger.
This rule binds regardless of how compelling a pattern looks on a chart.

Data sources, never recomputed live: DEV = `data/fibo_step5_dev_results_
corrected_scale.pkl` (120 trades). TEST = `data/fibo_test_results_
corrected_scale_amended.pkl` (216 trades, `net_r_amended` column --
confirmed by direct recomputation to reproduce Section 13d's own
+0.2679/t=4.661 exactly before this was built). LIVE = `data/fibo_live/
v1/events.jsonl`, read fresh every call (the one source here that is
supposed to change daily).

## New standing rule: every preregistration states its own "Hypothesis source" (2026-11-16)

`PREREGISTRATION_TEMPLATE.md` (new -- no canonical template existed
before this; the structure is drawn from the common pattern already
shared by all 22 existing `PREREGISTRATION_*.md` files, every one of
which already had its own "Provenance" section, just never a structured,
greppable field within it). Added one new required field at the top of
Provenance: **Hypothesis source**, a short checklist (structural/
decomposition, literature-sourced, a finding in a different closed study,
a diagnostic/bug investigation, "suggested by browsing closed-study
trades in the research app," or other) that must be stated plainly, not
left to be reconstructed later from prose.

**Why now**: `scripts/research_app.py` just gained a Fibo adapter with
browsable charts over closed-study trades, including the sealed TEST
window -- exactly the shape of access this project's own trial-counting
record already shows produces hypotheses (four chart observations, four
nulls so far), and that record is only visible because each one was
written down as such at the time, not reconstructed afterward. The
banner on `fibo_test` tells a reader not to act on idle pattern-spotting
from a chart; this field is what records it when someone does anyway --
the part that actually matters for trial counting, not a second warning.
Every future preregistration must fill this field in, same discipline as
every other frozen-before-the-read requirement in this project.

## Standing rule: pin the window, universe, and exclusion set in any reproduction/verification script (2026-11-17)

Any script that reproduces or verifies a recorded result must pin its
window, universe and exclusion set to the state those were in when the
result was recorded. An unpinned check silently drifts into a different
computation while still presenting itself as a reproduction. Found
2026-11-17 when four bug11_check scripts returned 7.31 against a recorded
3.64, having absorbed a rebalance that postdated the result -- and in
doing so leaked a period that had just been sealed.

Fixed: `run_holdout_study1_bug11_check.py` (window pinned to the original
5 rebalances through 2026-04-22; same-ISIN exclusion pinned to the
2026-09-27 read date, not the live set), `run_study2_largecap_bug11_
check.py` and `run_momentum_backtest_bug11_check.py` (exclusion set
pinned; their own window was already structurally incapable of drifting,
`read_entity_panel()` being physically capped at the sealed holdout
boundary -- pinned anyway for the same clarity). `run_holdout_study1_
bug11_check_versioned.py` already pinned its window correctly (its own
purpose is varying the exclusion set, by design); all four now also call
`data_layer.holdout.guard_momentum_rebalance_dates()` as a mechanical,
second-layer check underneath the manual pin.

**Pinning the window and the exclusion-set ENTITY COUNT is not the same
as pinning the exclusion set's CONTENT.** Found while verifying this
fix: `run_holdout_study1_bug11_check_versioned.py`'s own checkpoint
reconstruction (`unexplained_same_isin_jump_entities()` filtered by
`jump_date <= checkpoint`) recomputes `has_nearby_ca_record` and
`gap_days` against the CURRENT warehouse state every time it is run --
not a frozen historical snapshot -- so a nominally fixed checkpoint
(e.g. "~80 entities as of 2026-09-28") can resolve to a different actual
entity set, and a different margin, on a later run even with the window
and count unchanged. See `BUGS.md`'s new entry for the actual numbers;
not resolved here.

**AMENDMENT, 2026-11-17: pinning the window and exclusion-set count is
STILL not enough. A reproduction script that recomputes its own
exclusion list -- even pinned, even with matching counts -- is not
reproducing anything, because the detectors it calls read
`corporate_actions` unfiltered (`BUGS.md` Bug #27, Bug #28). The cheap
fix: a result that gets recorded must PERSIST the materialized
exclusion list it used (`src/data_layer/exclusion_list.py`,
`results/exclusions/`) -- the actual entity IDs and/or jump dates, not
the code that derives them. A script that PRODUCES a recorded result
calls `save_exclusion_list()`. A script that REPRODUCES one calls
`load_exclusion_list()` instead of calling the detectors again --
**never** re-derive the list live and call that a reproduction. The
loader has no recomputation fallback, under any flag; a missing file is
an error to fix by restoring or salvaging the file, not a cue to
rebuild something that might not match. Wired into `run_holdout_
study1_bug11_check.py`, `run_study2_largecap_bug11_check.py`,
`run_momentum_backtest_bug11_check.py`, and `run_holdout_study1_
lineage_check.py` (all four now save on every run). The as-of predicate
that would fix the detectors themselves stays separate and unscheduled
(`BUGS.md`'s resolution-path entry, "item B").

## Weekly full-suite run against real data, Task Scheduler entry registered 2026-11-17

**What this is for.** `python -m pytest` on this laptop, against a
normal checkout, skips ~45 tests that need real local data this repo's
`.gitignore` deliberately keeps out of version control --
`data/warehouse.duckdb`, `data/fibo_intraday.duckdb`, the real
multi-year `data/raw/nse_cm_holidays.pkl` (see `.github/workflows/
test_suite.yml`'s own comment for the exact count). GitHub Actions runs
the suite on every push but can never exercise those tests, structurally
-- a GitHub-hosted runner never has this data. **This job is the only
thing that runs the full ~707-test suite, including every one of those
~45 data-gated tests, against this project's actual warehouse, on any
kind of schedule.** A human running `pytest` by hand covers the same
ground opportunistically; this is the only unattended, recurring check
of it.

**Schedule and grace**, mirroring the two existing dead-man's-switches
in this file (Evening job, Options-depth collector, both above):
- Task Scheduler: `TradeNew_WeeklyFullTestSuite`, weekly trigger,
  **Saturday 09:00 IST**, `python.exe scripts/weekly_full_test_run.py`,
  working directory the repo root, `ExecutionTimeLimit` 30 minutes
  (the real suite takes ~90 seconds; this is headroom, not an estimate).
  **`StartWhenAvailable` is `True`** here, deliberately unlike the other
  two project tasks in this file (both `False`) -- a trading job that
  fires late is pointless or wrong, but a test suite that runs Sunday
  morning because the laptop was off Saturday is still a fully valid
  check, so catching up is strictly better than skipping the week.
- healthchecks.io project `trade_v2`, check name "Weekly test suite":
  cron `0 9 * * 6`, timezone `Asia/Kolkata` (matching the trigger
  exactly), **grace 1 day 12 hours** -- wide on purpose, both because
  `StartWhenAvailable` can legitimately push the real run into Sunday
  and because this is a weekly cadence (unlike the 1-hour/30-minute
  graces on the two sub-daily jobs above, which would false-alarm on
  every late Saturday run otherwise).
- Mechanism: `scripts/weekly_full_test_run.py` runs `pytest -q` as a
  subprocess and pings `WEEKLY_TEST_SUITE_HEALTHCHECK_URL` (`.env`,
  never committed) **only when pytest's own exit code is 0** -- every
  test either passed or was cleanly skipped. Never on a nonzero exit
  (a real failure OR a collection error). Same fail-soft contract as
  the other two heartbeats: a missing/empty env var or a network error
  talking to healthchecks.io is logged and swallowed, never raised --
  see the script's own docstring.

**The margin tripwire rides on this job.** `tests/test_margin_
tripwire.py`'s `test_live_corporate_actions_and_lineage_still_frozen`
and `test_live_no_in_window_price_revision` (added 2026-11-17, see
`FINDINGS.md` Section 2's final restatement and `src/data_layer/
margin_tripwire.py`) are data-gated the same way as the other ~45 --
they skip on every GitHub Actions push and run for real only here. **A
failure in either one makes this job red, withholding its heartbeat,
which is how a resumed `corporate_actions`/`isin_lineage` feed or an
in-window `prices_eod` revision reaches a human at all.** Anyone
disabling, renaming, or re-scheduling `TradeNew_WeeklyFullTestSuite`,
or changing `scripts/weekly_full_test_run.py`'s heartbeat logic, is also
turning off the only check that the momentum holdout's 3.50 margin
hasn't silently become unreproducible again. Nothing else watches for
either of those two conditions.

**Verified live, 2026-11-17, by test not by reasoning**, same method as
the other two heartbeats above:
- `WEEKLY_TEST_SUITE_HEALTHCHECK_URL` confirmed present and non-empty
  in `.env` (56-character `https://` URL).
- The Task Scheduler entry did not exist before this entry -- checked
  against the live `Get-ScheduledTask` list, not a repo file, and found
  absent. Registered as `TradeNew_WeeklyFullTestSuite`, matching
  `FiboEvening`/`TradeNew_OptionsDepth`'s own principal/action
  conventions (`python.exe`, `LogonType Interactive`, `RunLevel
  Limited`, this user). Confirmed back from the live list after
  registering: `StartBoundary 2026-11-17T09:00:00+05:30`, `DaysOfWeek
  64` (Saturday), `StartWhenAvailable True`, `ExecutionTimeLimit
  PT30M`.
- The healthchecks.io check itself ("Weekly test suite") already
  existed from when the script was first written, cron/grace as above,
  email notification ON to the account owner -- confirmed on the
  dashboard, "This check has never received a ping" before today.
- A real successful run (`python scripts/weekly_full_test_run.py`, full
  707-test suite, genuinely passing) sent a real ping; dashboard
  recorded "Status: new -> up" at 18:11.
- A temporary, disposable failing test
  (`tests/test_zz_tmp_force_fail.py`, one `assert False`, never
  committed) was added, the real script run again (`1 failed, 707
  passed`), and its own log line confirmed: "NOT pinging heartbeat --
  pytest exited nonzero." The dashboard's last-ping timestamp did not
  advance past 18:11, confirming the withhold is real, not just logged.
  The temporary test was deleted immediately after.
- An explicit failure signal (`GET .../fail`) was sent to the real
  check (same method as both other heartbeats); the dashboard recorded
  "Status: up -> down" at 18:13, and a "DOWN | Weekly test suite" email
  was confirmed delivered to the account's inbox at **18:13, the same
  timestamp**.
- Restored to "up" immediately after with a normal successful run of
  the real script; dashboard recorded "Status: down -> up" at 18:16.
  Saturday's first real run starts from a clean state.
- `scripts/weekly_full_test_run.py` itself was found, while doing this,
  to have existed on disk since an earlier session but never been
  committed to git -- committed in the same change as this section.

**What this does not catch**: same stated limitation as both other
heartbeats in this file -- a run that starts, reaches the ping, and the
suite still passed on a result that's quietly wrong (this job proves
the suite ran clean, not that the suite's own assertions are
sufficient); a healthchecks.io outage; an email-delivery failure on the
alerting side. For the margin tripwire specifically, a weekly cadence
also means a transient change -- `corporate_actions` resuming and then
going quiet again, or an in-window price row touched and then restored
-- between two Saturday runs could pass undetected: each run only sees
the warehouse's state at that moment, not everything that happened
during the week. See `src/data_layer/margin_tripwire.py` for the exact
two conditions it does check.

## `data/raw/sector/symbol_industry_map.csv` is a NIFTY Total Market export, not a general industry classification -- 2026-11-18

**Source**: byte-identical, symbol-for-symbol and label-for-label, to
`data/raw/sector/ind_niftytotalmarket_list.csv` (confirmed directly,
BUGS.md Bug #29) -- the NIFTY Total Market index's own constituent
industry tagging. **Ceiling**: that index covers only NSE's ~750
largest companies by free-float market cap, by its own published
methodology, out of this project's ~2,700+-entity NSE universe.

**Absence from this file means "outside the index," never
"unclassified" or "a fetch that failed."** Nothing was dropped
ingesting it -- it is a complete, faithful copy of its source. The
coverage ceiling is structural and will not close by re-fetching this
same source again. Whether NSE publishes classification for the
remaining ~2,000 listed companies elsewhere, and whether it is cheaply
fetchable, is open and was explicitly not chased (BUGS.md Bug #29).

**Consequence, found live**: unmapped is NOT the same as "known
non-financial." `src/reports/fundamental_screener.py`'s leverage-check
exemption used to default an unmapped company to "not Financial
Services" and apply the leverage checks anyway -- fixed 2026-11-18 to
mark those checks explicit NA ("sector unknown... review manually")
instead of silently deciding either way. Any future code that reads
`load_sector_map()`/this file must make the same distinction: unmapped
is UNKNOWN, a third state, not a default to either side of a binary.

## Evening job died silently at 20:00, 2026-11-17 -- collision-timing evidence, a second masking issue, and a new independent alert -- 2026-11-18

**Incident, full detail in `BUGS.md` Bug #31.** The scheduled 20:00
evening run exited nonzero with zero log lines; prices stayed one
trading day stale overnight; Wednesday's morning job had nothing fresh
to read. A manual diagnostic run did not reproduce the crash. The one
piece of hard evidence: a real commit landed in this same repository at
20:01:01, 61 seconds after the job's own trigger -- `pull_before_
appending()` runs before any logging exists, exactly where a `.git`
lock collision with concurrent development work would land. **Not
proven as the exact mechanism, but real enough to treat as a standing,
recurring risk**: this job now runs at 20:00 IST, inside the window
this project's own work happens in the same local repository. Running
the evening job to completion once (as was done to produce Wednesday's
watchlist) does not close this -- the next collision is a matter of
timing, not of this specific incident being resolved.

**Second, separate finding from the same incident**: healthchecks.io's
own "up" status for the Fibo evening check was restored the same night
by something that was NOT the evening job running -- ruled out every
code path in this repository (BUGS.md Bug #31 has the full elimination).
Leading, unconfirmed explanation is a manual "Ping Now!" dashboard
click. **A dashboard click can silence this check without fixing
anything it was meant to catch.**

**Mitigation added for the second finding, 2026-11-18: a REFUSED
morning session now emails independently of healthchecks.io.**
`scripts/fibo_morning.py`'s `log_refusal` -- the one place every
refusal path in `main()` already funnels through -- now calls
`notify_morning_refused()` whenever the status is `REFUSED` (never
`NON_TRADING_DAY`; a holiday is not alarming). Same idiom as
`fibo_evening.py`'s own `notify_evening_skipped`: `send_email` is
fail-soft, `already_notified`/`record_notification` dedupe per
`trade_date` so the `*/15` schedule re-hitting the same refusal all
morning sends one email, not nine. **This is deliberately a different
job, a different trigger condition, and a different channel (email,
not a ping a dashboard button can satisfy) from the healthchecks.io
heartbeat** -- the two are meant to fail independently of each other.
It does not require naming the evening job's cause: "No watchlist_run
event targets {date}" is already in `StaleWatchlistError`'s own
message, which is what gets emailed.

**What this still does not catch**: a REFUSED morning session only
fires once a human is at the point of reading email -- it is not a
dead-man's-switch on its own (nothing pages anyone if the morning job
itself never runs, the way healthchecks.io's overdue alert does for
the evening job). It also does not identify root cause -- a login
failure and a missing watchlist both land as separate REFUSED emails
with their own existing reason text, not a diagnosis. Tests:
`tests/test_fibo_morning_refusal_logging.py`'s `notify_morning_
refused` section.

## 10 missing trading days backfilled; prices_nse.py's bhavcopy fetch only ever secures the latest day, never revisits a day it missed -- 2026-11-18

**Full detail in `BUGS.md` Bug #30's closing update.** A full-history
scan found 10 weekday trading days missing from `prices_eod`, all
confirmed non-holidays: 2026-10-27/28/29/30 and
2026-11-03/06/09/11/12/13. Six of the ten had **no** `NSE_BHAVCOPY_
UDIFF` `fetch_log` row at all, while `NSE_INDEX_CLOSE_ALL` had already
recovered every one of them via its own separate batch catch-up logic
-- the index source backfills; the equity bhavcopy source does not.
**Mechanism**: `fibo_evening.py`'s fetch loop walks backward from
today only until it finds a day that already has data, then stops. If
today's own fetch succeeds on the first try (the ordinary case), the
loop never looks further back at all -- so a day missed on its own
evening is only ever revisited by a RUN THAT ITSELF ALSO FAILS on a
later day, which is why these came in scattered clusters rather than
one contiguous block. `assert_data_current` (staleness.py) cannot see
this either: it only compares "today" against the warehouse's latest
date, and the latest date kept advancing normally around each gap.

Backfilled all 10 via the existing idempotent
`data_layer.prices_nse.backfill_range`. Margin tripwire run and passed
both checks before and after (all 10 dates are outside the sealed
holdout window; `corporate_actions`/`isin_lineage` untouched) -- 3.50
and the 2026-10-26 basket file are confirmed, not assumed, unaffected.

**A second cause, not the backfill itself, kept the momentum universe
empty afterward**: `adjustment_factors` is a fully-recomputed derived
table (`materialize_adjustment_factors` deletes and reinserts it from
current `prices_eod`), so the newly-backfilled price rows had no
matching adjustment-factor rows until it was re-run -- any future
backfill into `prices_eod` must re-run `materialize_adjustment_
factors(con)` afterward, or every read path that inner-joins against
it will silently drop the new rows exactly like this one did.

**Structural fix, built but not yet wired into the evening job**:
`data_layer.price_gap_detector.find_missing_trading_days(con)` /
`scripts/run_price_gap_check.py` -- compares `prices_eod`'s full
history against the NSE holiday master and reports every gap. Run
against the now-backfilled warehouse: zero gaps found, 2016-01-01
through 2026-11-17 -- no other undiscovered gaps exist. Whether a
found gap should auto-backfill or just raise loudly during the evening
job is an open decision, deliberately left for a separate change.

## Gap detector wired into the evening job: auto-fill recent/unsealed gaps, alert-stop the rest -- 2026-11-18

**Full detail in `BUGS.md` Bug #30's second closing update.**
`scripts/fibo_evening.py` now calls `data_layer.gap_backfill.
run_gap_check_and_autofill()` every run, right where it used to call
`materialize_adjustment_factors()` unconditionally and nothing else. A
missing trading day auto-fills if it is both recent (<= 30 days old)
and outside any window a result has been recorded against; otherwise
the whole run refuses (emails via the existing `notify_evening_skipped`
path) rather than filling it.

**The blocking set is derived, not a hardcoded date list.** Each sealed
window carries its own `result_recorded_at` -- the first holdout blocks
because 3.50 is recorded against it; the second momentum window
(open-ended since 2026-10-23) does not block today, because nothing has
been evaluated against it yet. This matters operationally: an earlier
design blocked the second window unconditionally by date, and since
that window never closes on its own, every future gap from 2026-10-23
onward would have been permanently unfillable -- the auto-fill feature
would have been dead on arrival. Flipping one field on that window's
record is all a future change needs once a number actually gets
recorded against it.

**Any auto-fill landing inside the still-open second window is
audit-logged** to `data/window_fill_audit_log.txt` (dates and row
counts only, never price or entity-level data) -- so whoever evaluates
that window later can see exactly which of its dates were mechanically
backfilled, same discipline this project already applies to its
persisted exclusion lists.

**Any auto-fill triggers the full downstream rebuild** (adjustment_
factors, entity panel) and an automatic margin-tripwire re-run before
the run is allowed to continue -- a tripwire failure at that point
refuses the same way a human-decision gap does. `isin_lineage`, the
jump-detection functions, and `index_eod` are deliberately NOT part of
this rebuild (`gap_backfill.py`'s module docstring has the full
reasoning for each).

## HAZARD: `git worktree remove` can delete real files in `results/` -- 2026-11-19

**`results/` holds this project's persisted exclusion lists
(`results/exclusions/*.json`, `src/data_layer/exclusion_list.py`) --
real, committed, reproducibility-critical artifacts, not disposable
cache.** A one-off investigation (BUGS.md Bug #34's code-vs-data test)
created a `git worktree` at an old commit and junction-linked that
worktree's `results` directory back to the SAME live directory in the
main repo (so the old code being tested could read/compare against the
real, current exclusion lists without a copy). `git worktree remove`'s
own cleanup does not know the junction's target is shared, owned
content living elsewhere -- it deleted the real files in the main
repo's `results/exclusions/` as part of removing the worktree.

**Caught immediately by `git status` showing unexpected deletions in
the main working tree** (not expected, since worktree operations are
supposed to be isolated) -- restored via `git checkout HEAD --
results/`, then verified every restored file's `content_hash` actually
recomputes correctly (`load_exclusion_list`), not just that the files
visually looked present. See BUGS.md Bug #34 for the full incident and
verification.

**The rule, going forward: never junction- or symlink-link a worktree's
`results/` (or any directory containing real, non-gitignored project
artifacts) back to the main repo's live directory.** If a worktree
needs to read real data that `git` itself won't check out into it
(this project's pattern is `data/`, gitignored, linked the same way for
the SAME test and NOT affected by this incident -- `git worktree
remove` correctly left `data/warehouse.duckdb`'s hardlink alone, only
the `results/` junction was destructive), either: copy the needed files
into the worktree instead of linking them, or link only a file the
worktree's own code writes to-and-reads-from exclusively (never a
directory the MAIN repo also treats as its own), or avoid a worktree
entirely for that case (e.g. `git show <commit>:path > tempfile` to
extract old code, run it with `ROOT` pointed at the real repo directly,
no worktree at all). This is a `git worktree`/junction interaction
hazard, not a `data_layer.exclusion_list` defect -- that module's own
design (never falling back to recomputation, verifying by content hash)
is exactly what caught this quickly once it happened.

## Manual Fibo evening email recovery

Synchronize and verify the target watchlist and check for an existing digest
receipt before a manual send. After SMTP accepts the digest and the notification
receipt is appended, run from the repository root:

```powershell
$env:PYTHONPATH = "src"
python -B -c "from fibo_live.git_sync import sync_evening_events; sync_evening_events(print)"
```

Confirm the receipt event ID is on GitHub and the working tree is clean. If
publication fails after SMTP acceptance, keep the local receipt and retry Git
synchronization. Do not resend the digest to repair a Git failure.
