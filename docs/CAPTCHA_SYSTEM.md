# Intelligent Access & CAPTCHA Detection and Resolution System

`app/captcha/` is the one shared system every platform engine uses to detect an
access challenge (CAPTCHA, rate limit, access-denied, account checkpoint),
attempt only legitimate automated recovery, and — when that isn't enough —
pause the job in place, notify an operator, let them clear it at the real,
visible local browser window, independently re-verify the page before trusting
it, and resume. It replaces four previously-duplicated, independently-written
"wait for manual solve" implementations (Alibaba/Amazon/Samsung's shared
`challenge_resolution.resolve()` manual-wait branch, Instagram's checkpoint
wait, Twitter's manual-auth wait, and Best Buy/Walmart's own copy-pasted
`_wait_manual_solve`) with one engine. It additionally includes a second,
independent layer — `AnomalyMonitor` — that watches for *silent* restrictions
(empty/degraded results, response-time spikes, repeated job failures) that
never show an explicit CAPTCHA or access-denied page at all.

This system never attempts to solve, bypass, or evade a CAPTCHA. It only ever
does one of two things once a challenge is detected: back off and retry
(rate-limit/access-denied only), or hand off to a human at the already-open
browser window. The anomaly layer never solves or retries anything either — it
only records and escalates for a human to investigate.

The four layers from the original design, and where each lives:

| Layer                                        | Component                              | Status |
|-----------------------------------------------|-----------------------------------------|--------|
| 1. Explicit CAPTCHA/access-challenge detection | `CaptchaDetector` + `access_challenge.py` | done, all 9 platforms registered |
| 2. Silent/soft-block detection                 | `AnomalyMonitor.evaluate_scrape_result`  | done, job-level (see limitations) |
| 3. Anomaly monitoring (response time, failures) | `AnomalyMonitor.evaluate_response_time` / `.evaluate_job_exception` | done, job-level |
| 4. Human-in-the-loop resolution                | `CaptchaJobCoordinator` + `CaptchaHumanHandler` | done |

## Architecture

```
app/captcha/
  models.py              ChallengeState (11-state lifecycle), ChallengeSubType,
                          RecoveryStrategy, CaptchaChallenge, CaptchaUnresolvedError
  detector.py             CaptchaDetector  -- wraps access_challenge.classify_*,
                          adds reCAPTCHA/hCaptcha/Turnstile sub-type detection
  classifier.py           CaptchaClassifier -- decides RETRY_WITH_BACKOFF vs
                          WAIT_FOR_HUMAN from the detection + platform profile
  strategy_registry.py    CaptchaStrategyRegistry -- per-platform extra markers
                          (moved unchanged from each engine's own _EXTRA_CAPTCHA_*)
  recovery_engine.py      CaptchaRecoveryEngine -- thin wrapper around
                          challenge_resolution.resolve()'s existing backoff branch
  job_coordinator.py      CaptchaJobCoordinator -- the pause/notify/wait/verify/
                          resume state machine (the core of the system)
  human_handler.py        CaptchaHumanHandler -- list/resolve/fail/cancel, shared
                          by the CLI tool and the API router
  browser_controller.py   CaptchaBrowserController + BrowserAccessProvider --
                          "where's the browser" (local-desktop today; a future
                          remote-access provider plugs in here)
  notification_service.py NotificationChannel protocol, LoggingChannel (console
                          banner), DesktopToastChannel (stub, not implemented)
  verification_service.py CaptchaVerificationService -- re-checks the live page
                          before trusting any "it's resolved" signal
  state_repository.py     CaptchaStateRepository -- Mongo-or-local-file repo for
                          the captcha_challenges collection (same convention as
                          JobRepository)
  metrics.py              CaptchaMetrics -- counts by platform/state, resolution rate
  manager.py              CaptchaManager -- the single facade every platform
                          engine imports (captcha_manager.handle_challenge(...))

  anomaly_monitor.py      AnomalyMonitor -- Layers 2 & 3: silent/soft-block
                          detection + lightweight response-time/failure
                          anomaly monitoring, called once per job from
                          app.orchestrator.engine (no platform engine changes)
  anomaly_repository.py   AnomalyRepository (anomaly_events collection) +
                          PlatformBaselineRepository (per-platform rolling
                          counters: recent product counts, consecutive empty/
                          failure streaks, response-time samples)
```

### Lifecycle states

`DETECTED -> CLASSIFIED -> (AUTO_RECOVERY | WAITING_FOR_HUMAN) -> `
`VERIFICATION_IN_PROGRESS -> VERIFICATION_COMPLETED -> RESUMING -> RESOLVED`,
with `FAILED` / `TIMED_OUT` / `CANCELLED` as the other terminal states. One
`CaptchaChallenge` document per challenge instance lives in the
`captcha_challenges` collection (Mongo, or a local JSON file per challenge
under `local_data/captcha_challenges/` when `use_mongodb` is off, mirroring how
`jobs` already works). A job's own `JobStatus` additionally gains one new,
non-terminal member, `waiting_for_verification`, set for the duration of a
human wait and cleared back to `running` afterwards — the fine-grained
11-state lifecycle itself lives only on the challenge document.

### What every platform engine calls

```python
from app.captcha.manager import CaptchaUnresolvedError, captcha_manager

try:
    await captcha_manager.handle_challenge(
        platform="amazon", job_id=self.cfg.job_id, page_text=await page.content(),
        url=page.url, headless=self.cfg.headless, wait_for_clear=_clear_check,
        wait_seconds=self.cfg.captcha_wait_seconds,
    )
except CaptchaUnresolvedError as exc:
    raise BlockedError(str(exc)) from exc  # each platform keeps its own exception type
```

`wait_for_clear` is a zero-arg `async def -> bool` the engine already had
(re-check the page/session and report whether it's clear) — the same contract
`challenge_resolution.resolve()` already used, so migrating a call site is
almost always a drop-in replacement. `handle_challenge` returns `True` once
clear (or immediately, if nothing was blocking); it raises
`CaptchaUnresolvedError` if genuinely stuck (headless with no one to hand off
to, a human wait that timed out, or the job was cancelled mid-wait) — never
silently swallows a block.

Internally, `CaptchaJobCoordinator.handle_challenge`:

1. Detects + classifies via `CaptchaDetector`/`CaptchaClassifier`, using the
   platform's registered marker set (`strategy_registry.py`).
2. If the classification is RATE_LIMITED/ACCESS_DENIED and the platform's
   profile permits it, delegates to `CaptchaRecoveryEngine` (unchanged bounded
   backoff via `challenge_resolution.resolve()`).
3. Otherwise (any CAPTCHA, or a type the profile doesn't permit backing off
   from): headless or no `wait_for_clear` -> immediately `FAILED`, matching
   every platform's pre-migration headless behaviour exactly. Headed ->
   `WAITING_FOR_HUMAN`: the platform lock is released for the duration of the
   wait (`platform_locks.temporarily_release`, new), an operator is notified
   (console banner today), and the coordinator polls — on
   `settings.captcha_poll_interval_seconds` — both the engine's own
   `wait_for_clear()` and the challenge document's own state (so an
   operator's "resolve" action from a different process is also observed).
   Job cancellation is checked every iteration (none of the four previous
   implementations were cancellation-aware at all).
4. On any resolution signal, `CaptchaVerificationService` re-checks
   `wait_for_clear()` (`settings.captcha_verification_recheck_attempts` times)
   before trusting it — an operator's "resolved" click is never taken at face
   value.
5. The platform lock is reacquired, the job's status returns to `running`, and
   the call returns `True` so the engine's existing retry loop continues
   exactly where it left off.

## Layers 2 & 3: silent-block and anomaly monitoring (`anomaly_monitor.py`)

Unlike the CAPTCHA layer above, `AnomalyMonitor` is wired in exactly **one**
place, `Orchestrator._run_job_once` (`app/orchestrator/engine.py`), right
after a job's `adapter.scrape()` call returns (or raises). No platform
engine/adapter was changed to add this — it only reads the already-existing
`ScrapeResult.raw_products` count, elapsed wall-clock time, and job exceptions,
satisfying "operates independently of individual platform scrapers" literally.

```python
# after the scrape call
await anomaly_monitor.evaluate_scrape_result(platform=..., job_id=..., products_found=len(result.raw_products))
await anomaly_monitor.evaluate_response_time(platform=..., job_id=..., elapsed_seconds=...)
# on an exception from the scrape call, before re-raising it unchanged
await anomaly_monitor.evaluate_job_exception(platform=..., job_id=..., exc=...)
```

Each call reads/updates one small per-platform rolling-baseline document
(`platform_baselines` collection / `local_data/platform_baselines/*.json`):
recent product counts (last `anomaly_baseline_window`), a consecutive-empty-
result streak, a consecutive-failure streak, and recent response-time samples.

What gets flagged (each one written to the `anomaly_events` collection and, at
HIGH/CRITICAL, pushed through the same `CaptchaNotificationService` the
CAPTCHA layer uses via a new `notify_anomaly()` method — reusing the existing
channel fan-out/error-swallowing, not a second notification system):

- **`EMPTY_RESULT_ANOMALY`** — a platform whose rolling average is clearly
  non-zero (`anomaly_baseline_min_samples` prior samples required) returns 0
  products. WARNING below `anomaly_max_consecutive_empty_results` consecutive
  empty jobs, HIGH at/above it. A platform whose own history is *already*
  mostly empty does **not** trigger this — avoids the "product genuinely
  doesn't exist" false positive the spec explicitly calls out.
- **`INCOMPLETE_CONTENT`** — a completed job's product count drops more than
  `anomaly_empty_result_drop_ratio` below its platform's rolling average
  (WARNING).
- **`RESPONSE_TIME_ANOMALY`** — elapsed time exceeds the platform's rolling
  average by `anomaly_response_time_spike_multiplier` (INFO — a performance
  signal, never conflated with a confirmed block).
- **`REPEATED_ACCESS_RESTRICTION`** / **`JOB_LEVEL_FAILURE_SPIKE`** — a
  platform's consecutive job failures reach `anomaly_consecutive_failure_threshold`.
  HIGH normally; escalated to **CRITICAL** when more than one platform is
  simultaneously at/above the threshold at the same time (checked cheaply
  against the same baseline docs, no separate aggregation store). The anomaly
  type is `REPEATED_ACCESS_RESTRICTION` when the exception text itself looks
  access-related (`captcha`, `blocked`, `checkpoint`, `rate-limit`,
  `access denied`, `forbidden`, ...), else the generic
  `JOB_LEVEL_FAILURE_SPIKE` — purely a label, never used to change retry
  behaviour (that stays `orchestrator.engine`'s own, unchanged, logic).

Every `anomaly_monitor.evaluate_*` call is wrapped in `Orchestrator._safe_anomaly_eval`,
which swallows and logs any exception from the monitor itself — a Mongo hiccup
or a bug in this new code can never fail or mask the real scrape outcome.

Operator surface: `python -m app.tools.captcha_review anomalies [--platform NAME] [--status open]`,
`python -m app.tools.captcha_review ack <event_id>`, or the API
(`GET /captcha/anomalies`, `GET /captcha/anomalies/{event_id}`,
`POST /captcha/anomalies/{event_id}/acknowledge`).

## Job-status accuracy (never report COMPLETED when access was restricted)

A gap found during live validation: Alibaba's and Samsung's own engines treat
an unresolved CAPTCHA as a soft "stop early, keep whatever was collected"
signal internally (each engine's own `except BlockedError`/`except
_FATAL`-style catch around its page loop, pre-dating this system) rather than
letting the exception propagate — so `adapter.scrape()` returns normally even
though access was never actually restored, and the job used to be marked
`completed` with zero products. Twitter's credential-login path had the
opposite problem: a blocked navigation to `/home`/`/i/flow/login` surfaced as
a raw, uncaught `net::ERR_HTTP_RESPONSE_CODE_FAILURE` Playwright exception
instead of a classified access restriction, and a bare `except Exception`
silently fell through into an unnecessary second login attempt that failed
the same way.

Two independent, additive fixes (no existing CAPTCHA detection/classification
logic was touched or weakened):

1. **Three new terminal `JobStatus` members** (`app/schemas/scraping.py`):
   `completed_with_warnings`, `access_restricted`, `network_error` — alongside
   a new `TERMINAL_JOB_STATUSES` set every exhaustive `JobStatus` match site
   now uses (`Orchestrator._safe_mark_status`'s retry-budget check,
   `JobManager.cancel_job`'s already-finished check) instead of hand-rolled
   tuples, so the new members are never miscounted as "still running".
2. **`Orchestrator._run_job_once`** (`app/orchestrator/engine.py`), right
   before the final `mark_status` call that used to be a hardcoded
   `JobStatus.completed`: queries the new `CaptchaStateRepository.for_job(job_id)`
   (every `CaptchaChallenge` for this job, regardless of state) for any in
   `UNRESOLVED_TERMINAL_STATES` (`FAILED`/`TIMED_OUT`/`CANCELLED` — as opposed
   to `RESOLVED`/`VERIFICATION_COMPLETED`, which mean the block genuinely
   cleared). Zero products + an unresolved challenge -> `access_restricted`;
   some products (or non-empty `result.warnings`) -> `completed_with_warnings`;
   otherwise unchanged `completed`. This works regardless of whether the
   triggering exception propagated or was swallowed by the platform engine,
   because it reads the persisted challenge record rather than relying on
   exception flow.
3. **`Orchestrator.run_job`'s terminal-failure branch** now classifies by
   exception type instead of a blanket `failed`: `CaptchaUnresolvedError` ->
   `access_restricted`, `NetworkRouteError` (from `app.platforms.net_routing`)
   or a `"net::err_"` substring in the message -> `network_error`, else
   unchanged `failed`. `_is_non_retryable` gained an `isinstance(exc,
   CaptchaUnresolvedError)` check (replacing three now-redundant
   message-substring markers that happened to match only some of its actual
   reason strings) so an unresolved challenge is never auto-retried
   regardless of its specific reason text.
4. **Twitter's `app/platforms/twitter/auth.py`** gained
   `_goto_classifying_blocks()`: navigates, capturing the HTTP response
   status even when `page.goto()` raises (read off a `page.on("response")`
   listener, since Chromium surfaces a blocked navigation as
   `net::ERR_HTTP_RESPONSE_CODE_FAILURE` rather than returning the response
   normally). Classifies the captured status with the same
   `access_challenge.classify_response` every other platform already uses:
   - Not a recognized access-restriction signature (or no response ever
     arrived, so `status` stayed `None`) -> re-raised unchanged, so it is
     classified as `network_error` upstream. **Never assumed to be an IP
     block** -- a genuine DNS/TLS/connection-refused failure looks identical
     to "no response" and is handled identically.
   - A recognized restriction (HTTP 403/429/503) -> routed through
     `captcha_manager.handle_challenge(status_code=..., wait_for_clear=None,
     max_retries=...)`, reusing the existing detection/persistence/
     notification system, with **exactly one** bounded backoff retry of the
     same navigation (`max_retries=1` on the first block, `max_retries=0` -
     raise immediately - on a second consecutive block). Never loops,
     per "do not repeatedly retry the same failed login request."
   Applied at both `ensure_authenticated`'s `/home` session-check and
   `login_with_credentials`'s initial `/i/flow/login` navigation. A confirmed
   block on `/home` now re-raises `CaptchaUnresolvedError` instead of silently
   falling through to a credential login attempt that would hit the identical
   restriction on `/i/flow/login` -- the "unnecessary login route call" this
   was built to stop.

**Live-validated** (headless, three real jobs, `python` ad-hoc script, no test
files added): Twitter's dummy-account job against `x.com` -> `access_restricted`,
0 products, `error="exhausted 0 retries"`, two persisted `access_denied`
challenge documents (first `RESOLVED` after the one bounded backoff, second
`FAILED` once blocked again) -- confirms the real root cause is a genuine HTTP
403 from X's edge against automated navigation to `/home`/`/i/flow/login`
(reproduced identically with zero cookies in an earlier diagnostic; not a
network/DNS/TLS/proxy issue, and never reported as "successfully connected").
Alibaba and Samsung each hit a real CAPTCHA mid-run (`checkpoint`/`recaptcha`
respectively) and now correctly report `access_restricted` with 0 products and
a persisted `FAILED` challenge document (`"headless; no visible browser to
hand off to"`), instead of the previous `completed`.

## Reliability pass: don't let one restriction kill unrelated work

Follow-up live validation surfaced three further, more specific issues, each
investigated to its actual root cause before any fix:

**Alibaba's per-product fetch shared a job-wide "aborted" flag with the
per-page search loop** (`app/platforms/alibaba/engine.py`). A CAPTCHA hit
while fetching ONE product's reviews (`_fetch_reviews_for`'s `_one()`) called
the same `self._abort(...)` a search-page-level block uses, which set
`self.aborted` -- checked at the top of every other `_one()` call and in
`_fill_quota`'s queue loop, so it silently skipped every other, not-yet-tried
candidate product too (`detail_status="skipped_run_stopped"`), not just the
blocked one. This is distinct from a block on the shared search-results page,
which correctly aborts remaining search pages (same query, same block will
almost certainly repeat) and was left unchanged. The fix: `_one()`'s
exception handler now only calls `self._abort(...)` for a truly global
failure (the browser context itself is gone -- `BrowserClosedError`/
`_is_closed_error`); a per-product `BlockedError` now only marks that one
product failed and lets `_fill_quota` continue to the next candidates.
Samsung's own per-product loop (`_scrape_one`, dispatched via
`asyncio.gather`) was already fully independent per product with no shared
abort flag -- confirmed correct, no change needed there.

**Twitter's "exhausted 0 retries" message was accurate but misleading**
(`app/platforms/twitter/auth.py`). The retry mechanism *was* working --
`_goto_classifying_blocks` already performs exactly one bounded backoff retry
on the first block (`max_retries=1`) before giving up for good on a second
consecutive block (`max_retries=0`) -- but the raised message came straight
from `challenge_resolution.resolve()`'s generic `"exhausted {max_retries}
retries"` reason, which on that *second* call is always `"exhausted 0
retries"` regardless of what happened on the first call. It read as if the
retry config were missing or disabled, when in fact one retry had already
run (confirmed by the two persisted challenge documents: first `RESOLVED` via
`auto_recovery`, second `FAILED`). The second call's `CaptchaUnresolvedError`
is now caught and re-raised with an explicit message confirming one bounded
retry already happened and this is a confirmed restriction, not a
configuration problem.

**A finer failure-category taxonomy** (`app/captcha/failure_category.py`,
new) sits alongside the coarse `JobStatus`, surfaced as
`execution_meta.failure_category`: `CAPTCHA_REQUIRED`,
`AUTHENTICATION_REQUIRED`, `RATE_LIMITED`, `ACCESS_DENIED`, `NETWORK_ERROR`,
`DNS_ERROR`, `TIMEOUT`, `POSSIBLE_SOFT_BLOCK`, `TECHNICAL_ERROR`. A confirmed
`CaptchaChallenge` always wins (`classify_challenge`); a raw exception with no
challenge document is classified from its text (`classify_exception`); and a
job that completed without any confirmed block but that the independent
anomaly layer flagged as suspiciously empty/degraded gets
`POSSIBLE_SOFT_BLOCK` (`classify_anomaly`, fed from `AnomalyMonitor
.evaluate_scrape_result`'s own verdict, now returned by `_safe_anomaly_eval`
instead of discarded). This is a reporting label only -- it never changes
what gets retried, which stays `_is_non_retryable`/`_status_for_exception`'s
own `isinstance`-based logic. Confirmed already correct, no change needed:
transient network/DNS/timeout errors already get a small, configurable
bounded retry with exponential backoff (`settings.job_auto_retry_max`/
`job_auto_retry_backoff_seconds`, the existing `run_job` outer loop), while a
confirmed `CaptchaUnresolvedError` is never auto-retried
(`isinstance(exc, CaptchaUnresolvedError)` in `_is_non_retryable`) -- and a
genuine network failure is never misclassified as `access_restricted`,
because `_goto_classifying_blocks`/`access_challenge.classify_response` only
treat a recognized HTTP 403/429/503 (or a CAPTCHA URL/text marker) as blocked;
anything else re-raises unchanged.

**No platform here offers a self-service, no-approval API covering review
data** (researched, not implemented, per the explicit "prefer official APIs
where authorized and configured, don't auto-switch" instruction): the X API
v2 exists and is usable but review-equivalent read access (searching/reading
other users' posts) sits behind a paid tier; Alibaba's Open Platform requires
a gated developer-approval flow with no evidence any public endpoint exposes
buyer-side reviews; Samsung's own site has no public catalog/review API, and
its Bazaarvoice-powered review widget's syndication API requires a formal
partner relationship, not self-service signup. None of the three justify
building a new integration under "reuse existing, don't rebuild" -- browser
automation (with this system's existing, unchanged CAPTCHA detection) remains
the only currently-available access method for review data specifically on
all three platforms.

**Remaining limitations, stated plainly (not newly introduced by this pass --
confirmed by direct code inspection, not assumed):**
- Neither engine persists a mid-run page/product-position checkpoint anywhere
  durable (grepped both for any `execution_meta`/checkpoint write during the
  run itself -- none found). All progress tracking is in-memory for the
  duration of one `run()` call. Building a literal "resume from page N /
  product index N" checkpoint would mean rewriting each platform's internal
  loop into an explicit, serializable state machine -- the same materially
  larger, separate effort already called out as out of scope in the original
  migration plan. What this pass does deliver: isolated per-product failures
  (Alibaba fix above) so fewer products are needlessly skipped in the first
  place, and a confirmed `CaptchaChallenge` record plus `failure_category`
  giving an operator the exact reason and moment extraction stopped, even
  without a literal resumable cursor.
- `supports_incremental=True` on both Alibaba and Samsung only activates real
  per-product dedup (`IncrementalStore`) when `settings.use_mongodb` is on
  for that job; in local-file storage mode, re-submitting a job after a
  restriction clears re-scrapes every candidate product from scratch (no
  local-file equivalent of `IncrementalStore` exists). Flagged here rather
  than built now -- a local-file incremental store would be new, non-trivial
  infrastructure, not a reuse of what exists.
- The UI/reporting distinctions requested (successfully extracted vs.
  remaining vs. awaiting-access-restoration vs. skipped-with-reason vs.
  failed vs. intervention-requests) have no frontend to render them in --
  confirmed, no frontend of any kind exists in this repository. The
  underlying data already needed for such a UI exists today without further
  backend work: `execution_meta.failure_category`,
  `execution_meta.unresolved_challenge_ids`, per-product `warnings` entries
  (`"{product_id}: {error}"`) and each engine's own `detail_status` values
  (`skipped_completed`, `rejected_by_filters`, `failed`,
  `skipped_run_stopped`) already distinguish these cases; they are simply not
  rendered anywhere, since nothing in this codebase renders anything.

## Configuration (`app/core/config.py`)

```
captcha_system_enabled: bool = True            # kill switch; see below
captcha_poll_interval_seconds: float = 3.0     # unifies the old 2s/4s/5s split
captcha_lock_release_during_wait: bool = True  # platform_locks.temporarily_release
captcha_verification_recheck_attempts: int = 2

# Layers 2 & 3 -- silent-block / anomaly monitoring
anomaly_monitoring_enabled: bool = True
anomaly_max_consecutive_empty_results: int = 3
anomaly_empty_result_drop_ratio: float = 0.5
anomaly_baseline_min_samples: int = 3
anomaly_baseline_window: int = 20
anomaly_response_time_spike_multiplier: float = 3.0
anomaly_response_time_min_samples: int = 3
anomaly_consecutive_failure_threshold: int = 3
```

`captcha_system_enabled=False` is a deployment-wide kill switch for the new
pause/notify/wait machinery only: a detected challenge is still detected and
still fails the attempt immediately (same as today's headless behaviour) —
it never silently treats a real block as cleared.

Each platform's existing `captcha_wait_seconds` field (already present on
Alibaba/Amazon/Instagram/Samsung/Twitter; added to Best Buy/Walmart as part of
this migration, since they previously read the global
`settings.captcha_wait_seconds` directly) is passed through to
`handle_challenge(wait_seconds=...)` and overrides the global default for that
call.

## Operator workflow

```
python -m app.tools.captcha_review list
python -m app.tools.captcha_review resolve <challenge_id> --note "solved the slider"
python -m app.tools.captcha_review fail <challenge_id> --reason "giving up, account suspended"
```

or via the API (`GET /captcha/pending`, `GET /captcha/{id}`,
`POST /captcha/{id}/resolve`, `POST /captcha/{id}/fail`). `resolve` does not
itself mark the challenge resolved — it signals the waiting job's poll loop to
re-verify the live page, which is what actually resumes the job.

## Platform coverage

| Platform  | Detection                                   | Migrated onto CaptchaManager |
|-----------|----------------------------------------------|-------------------------------|
| Alibaba   | shared markers + `punish-component`/JS-eval (via `checkpoint_kind`) | yes |
| Amazon    | shared markers + `_EXTRA_CAPTCHA_TEXT`       | yes |
| Samsung   | shared markers only                          | yes |
| Best Buy  | shared markers + `"verify you are"`          | yes (search-page and review-pagination call sites now attempt recovery instead of giving up immediately) |
| Walmart   | shared markers + `"verify your identity"`/`"verify you are"` | yes (same improvement as Best Buy) |
| Instagram | URL-based account-checkpoint classifier (`checkpoint_kind()`) | yes, for the checkpoint wait |
| Twitter   | page-text/OTP regex (`_CHALLENGE_RE`) via `is_logged_in` polling | yes, for all 3 in-job manual-auth call sites |
| Flipkart, YouTube | — | registered in the strategy registry, no engine integration (neither has any CAPTCHA handling today) |

**Instagram's own username/password *login* wait (`_login_required`, distinct
from the account-checkpoint wait) was deliberately NOT migrated.** It polls
browser cookies rather than page content and can replace the `Page` object
entirely mid-wait (`_live_page`) if Instagram swaps the tab during login; it
also needs to raise immediately (not swallow) if the user closes the browser
mid-wait, which `CaptchaJobCoordinator`'s `wait_for_clear` callback contract
logs and swallows exceptions from by design (so a case like this needs a
different signal path, e.g. `cancel_requested`). Forcing this specific flow
onto the generic contract risked turning a fast, clean failure into a
full-timeout wait. It keeps its original, already-correct bespoke
implementation. Twitter's standalone `python -m app.platforms.twitter.auth`
interactive one-time setup tool (`_interactive_setup`) is similarly left alone
— it runs outside any job/job_id context.

## Known limitations

- **Headless CAPTCHA/access-restriction detections cannot literally "pause and
  wait indefinitely."** By the time a block is confirmed, the only browser
  that could show it to a human is already headless (no visible window) and,
  for Alibaba/Samsung, already closed by the engine's own cleanup before
  `adapter.scrape()` returns. There is no real browser session left to hand
  off to an operator in this mode -- this is a hard architectural fact, not a
  missing feature. What this system does instead, honestly: the job is marked
  `access_restricted` (never silently `completed`), the specific
  `CaptchaChallenge` document (with platform, job, challenge type, and the
  exact reason) is persisted so an operator can see exactly what happened and
  when, and the job can simply be re-submitted with `browser_headless=false`
  to get the real pause/notify/resume flow this system provides in headed
  mode. "Leave it safely paused and explain the limitation" is satisfied at
  the job-status/metadata level, not by inventing an unreal indefinite wait
  with no browser behind it.
- **No true mid-pagination checkpoint/resume.** This system delivers
  *pause-in-place*: the job's async call stays blocked inside one coroutine;
  the browser, its session, and every record already collected in memory are
  untouched (nothing is torn down, so nothing is lost — exactly as the four
  previous implementations already relied on). If the whole process crashes
  while a job is paused, the job is lost today and remains so after this
  change. A true page/cursor-level checkpoint surviving a process restart
  would require rewriting every platform's internal pagination loop into an
  explicit, serializable state machine — a separate, much larger effort.
- **No remote browser access.** "Secure local verification interface" is
  satisfied by the browser already being a real, visible, local OS window;
  `CaptchaBrowserController`/`BrowserAccessProvider` is a defined, unimplemented
  extension point for a future remote-viewing feature, not a working one.
- **Desktop notifications are not implemented.** `DesktopToastChannel` is
  defined but raises `NotImplementedError`; only the CLI/log channel is active,
  per explicit instruction for this pass.
- **Cancellation during a wait is only partially integrated with job status.**
  A cancelled-while-waiting job raises `CaptchaUnresolvedError("cancelled by
  request...")`, which `orchestrator.engine._NON_RETRYABLE_MARKERS` catches so
  it isn't auto-retried — but it is still marked `failed`, not `cancelled`,
  because `CaptchaUnresolvedError` isn't wired into `Orchestrator`'s internal
  `_JobCancelled` signal (that class is private to `orchestrator/engine.py`).
  Still strictly better than before this change, where none of the four prior
  implementations observed cancellation at all.
- **Per-platform wait-time override exists but the strategy registry's
  `permitted_strategies` is effectively identical across every platform today**
  (RETRY_WITH_BACKOFF + WAIT_FOR_HUMAN) — the registry supports narrowing it
  per platform, but no platform currently needs to.
- **`AnomalyMonitor` detects after the fact, not mid-job.** It runs once a
  job's `adapter.scrape()` call has already finished (or raised), not between
  each page/scroll of a platform's own pagination loop — no platform
  persists "I was on page N" anywhere (confirmed during the original CAPTCHA
  system audit), so stopping a scrape mid-loop on "3 consecutive empty pages"
  would require instrumenting all 9 platforms' internal loops individually, a
  materially larger, separate effort. Today it flags the finished job's result
  (empty/degraded/slow/failing) for operator review and feeds the baseline
  forward, but it cannot pause a job that is still mid-scrape the way the
  CAPTCHA layer can.
- **No frontend exists in this repository at all** (no React/Vue/templates of
  any kind) **and no RBAC/auth layer exists on any existing API route**
  (confirmed by inspection). Section 7 (frontend integration) and the
  authorization requirements in Section 5 of the original spec have nothing to
  extend — building either from scratch would be a new project, which the
  spec itself says not to do. The CLI (`captcha_review.py`) and the thin,
  unauthenticated `/captcha/*` API router (consistent with every other route
  in `app/api/v1/` today, none of which has auth either) are the operator
  surface.
- **No Slack/email/webhook integration exists in this repo.** `NotificationChannel`
  stays console/log-only (`LoggingChannel`) plus the unimplemented
  `DesktopToastChannel` stub; adding a real channel later is adding one class.
- **Celery runs one task per whole job** (`app/workers/tasks.py`), not a
  per-page task graph — consistent with the CAPTCHA layer's existing
  "pause-in-place, not a serialized checkpoint" limitation above; a Celery
  worker crash mid-job (mid-wait or mid-anomaly-tracking) loses that job's
  in-memory progress today, same as before this work.

## Verification performed

No new test files were added per the user's standing instruction (ad-hoc
verification only). Verified by:

- Direct `python -c` exercises of `CaptchaManager.handle_challenge` for every
  migrated platform: headless-with-no-wait fails immediately with the right
  challenge state; a non-blocked page returns `True` without creating any
  challenge document; a headed challenge (lock held via
  `platform_locks.platform_lock`) walks through
  `DETECTED -> CLASSIFIED -> WAITING_FOR_HUMAN -> VERIFICATION_IN_PROGRESS ->`
  `VERIFICATION_COMPLETED -> RESUMING -> RESOLVED`, releases and reacquires the
  platform lock, and notifies before waiting.
- `python -m pytest tests/ -q` before and after every phase: the same 13
  pre-existing failures (unrelated Instagram/Twitter mapper and Excel-export
  issues, confirmed identical via `git stash` before this work started) and no
  new ones, after each of Phase 0/1 (core package), Phase 2 (Alibaba/Amazon/
  Samsung), Phase 3 (Best Buy/Walmart), and Phase 4 (Instagram/Twitter).
- A full import smoke test of every touched module plus `app.main` (FastAPI
  app construction, including the new `/captcha` router registration).

**Layers 2 & 3 (this pass) additionally verified by:**

- Direct `python -c` exercises of `AnomalyMonitor` with `use_mongodb=False`:
  a healthy rolling baseline (4 successful runs, ~10 products) producing no
  anomaly; a sudden drop to 2 products correctly flagged `INCOMPLETE_CONTENT`/
  WARNING; three consecutive empty results correctly escalating
  WARNING → WARNING → HIGH; a response-time spike (60s against a ~10s
  baseline) correctly flagged `RESPONSE_TIME_ANOMALY`/INFO; three consecutive
  failures on one real platform correctly flagged HIGH, and a second platform
  simultaneously at the threshold correctly escalating to CRITICAL with both
  platform names named in `recommended_action`.
- `AnomalyRepository`/`PlatformBaselineRepository` create/get/list/
  set_status round-trip verified against the local-file backend.
- `python -m pytest tests/ -q` after the `orchestrator/engine.py` change: same
  13 pre-existing failures, no new ones.
- All ad-hoc verification artifacts under `local_data/anomaly_events/` and
  `local_data/platform_baselines/` were deleted afterwards; no new test files
  were added, per the user's standing instruction.

## Files created

`app/captcha/__init__.py`, `models.py`, `detector.py`, `classifier.py`,
`strategy_registry.py`, `recovery_engine.py`, `job_coordinator.py`,
`human_handler.py`, `browser_controller.py`, `notification_service.py`,
`verification_service.py`, `state_repository.py`, `metrics.py`, `manager.py`,
`anomaly_monitor.py`, `anomaly_repository.py`;
`app/tools/captcha_review.py`; `app/api/v1/captcha.py`; this document.

## Files modified

`app/core/config.py` (new settings, both passes), `app/core/exceptions.py`
(`ChallengeNotFoundError`), `app/core/identifiers.py` (`challenge_id()`,
`anomaly_event_id()`), `app/main.py` (router registration + index creation for
both `captcha_challenges` and the new `anomaly_events`/`platform_baselines`),
`app/orchestrator/engine.py` (`_NON_RETRYABLE_MARKERS` additions; the Layer
2/3 hook around the scrape call in `_run_job_once` + `_safe_anomaly_eval`),
`app/orchestrator/platform_locks.py` (`temporarily_release()`),
`app/schemas/scraping.py` (`JobStatus.waiting_for_verification`),
`app/storage/local_state.py` (`captcha_*` and `anomaly_*`/`baseline_*`
local-file-backed functions), `app/api/v1/captcha.py` (anomaly routes),
`app/tools/captcha_review.py` (`anomalies`/`ack` subcommands), and, per
platform, `engine.py`/`adapter.py` (+ `twitter/auth.py`) for Alibaba, Amazon,
Samsung, Best Buy, Walmart, Instagram, Twitter — threading `job_id` through
each adapter's engine-config construction and replacing each platform's own
manual-wait call site with `captcha_manager.handle_challenge(...)`.

**Job-status accuracy pass (this section):** `app/schemas/scraping.py`
(3 new `JobStatus` members + `TERMINAL_JOB_STATUSES`), `app/captcha/models.py`
(`UNRESOLVED_TERMINAL_STATES`), `app/captcha/state_repository.py`
(`CaptchaStateRepository.for_job()`), `app/orchestrator/engine.py`
(`_status_for_exception`, `isinstance`-based `_is_non_retryable`, the
post-scrape unresolved-challenge check in `_run_job_once`, `TERMINAL_JOB_STATUSES`
in `_safe_mark_status`), `app/orchestrator/job_manager.py` (`cancel_job`'s
terminal check uses `TERMINAL_JOB_STATUSES`), `app/platforms/twitter/auth.py`
(`_goto_classifying_blocks`, applied in `ensure_authenticated` and
`login_with_credentials`), `.gitignore` (added the three new local-mode
collection directories, matching the existing `local_data/jobs/` pattern).
