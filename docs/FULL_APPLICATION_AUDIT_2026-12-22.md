# Full Multi-Platform Scraping Application Audit — 2026-12-22

Complete, read-only, end-to-end audit of the whole application: architecture,
shared utilities, the CAPTCHA subsystem, all 10 implemented platform
scrapers, storage/processing/exports, the API, the frontend, security, and
testing/performance. Seven parallel audit passes were run (architecture +
CAPTCHA; e-commerce platforms; social/media platforms; storage + data
quality + exports; API + frontend + job lifecycle; testing execution +
performance/concurrency; security), each reading every relevant file in
full and verifying claims against actual code paths rather than naming
conventions. The full `pytest` suite was executed live. **No code was
modified as part of this audit.**

**Nothing in this document has been implemented. Fixes start only after
explicit approval.**

This supersedes and extends `docs/ECOMMERCE_PLATFORM_AUDIT_2026-12-15.md`
and `docs/SOCIAL_PLATFORM_AUDIT_2026-12-15.md` in scope (this pass covers
the whole application, not just platform scrapers) and in time (several
items from the 2026-12-15 passes are now visibly marked resolved in the
code via inline bug-ID comments — noted per platform below). Where a new
finding looks related to an old one, the old ID is cited for continuity.

---

## 1. Executive Summary

**Overall health: solid architecture, several real operational gaps, one
genuine security vulnerability, and a sharply uneven test safety net.**

The core engineering (orchestrator, CAPTCHA subsystem, storage layer,
Instagram/Twitter/Alibaba/Samsung platforms) shows real incident-driven
hardening — in-code comments document specific past bugs and their fixes,
race conditions are handled with the correct lock scope, and browser/Mongo
resource cleanup is disciplined almost everywhere. Three findings materially
change the production-readiness picture, though:

1. **A silent, unrecoverable CAPTCHA-failure mode exists on 4 of 10
   platforms in normal (headless) operation** — Amazon (broadest blast
   radius: every single page navigation), Walmart, Best Buy, and one
   Instagram checkpoint call `captcha_manager.handle_challenge(...)`
   without `notify_only=True`. A genuine CAPTCHA hit on any of these marks
   the challenge `FAILED` immediately, with **no Action Center entry, no
   notification, and no recovery path** — the job simply dies. This is the
   same bug class already fixed for Walmart/BestBuy's *dead-proxy* failure
   mode earlier this session, but is a distinct, still-open gap for the
   *CAPTCHA* path specifically.
2. **Flipkart's `search.marketplace` field is never validated**, unlike
   every other platform. A crafted API request can redirect Flipkart's real
   scraping browser to an arbitrary attacker-controlled domain — a genuine
   SSRF-class / data-poisoning vulnerability, not just a theoretical risk.
3. **Cooperative job cancellation only works for 3 of 10 platforms**
   (Alibaba, Amazon, Samsung). The UI's "Cancel" button is a no-op for
   Flipkart, Walmart, Best Buy, Instagram, Twitter, YouTube, and Google
   News once a scrape is actively running.

Test coverage is real but narrow: the full suite is green (**112 passed, 0
failed**, 16s), but it is almost entirely Instagram/Twitter parsing tests.
**8 of 10 platforms, the entire CAPTCHA subsystem, and the entire reporting
engine have zero automated tests** — including every fix made earlier this
session (the CAPTCHA dedup race fix, the Walmart/BestBuy silent-failure
fix), which currently rely only on ad-hoc scratchpad scripts, not permanent
regression tests.

There is no authentication on any API route and no CORS policy — acceptable
for the app's actual current shape (a Windows desktop tool, Playwright
browsers launched locally, `uvicorn` defaulting to `127.0.0.1`), but nothing
in the code enforces that boundary; it is a convention, not a guarantee.

No destructive or uncontrolled live testing was performed against real
platforms. Facebook, TikTok, and Reddit — named in the audit's requested
scope — **are not implemented anywhere in this repository** (confirmed via
exhaustive `Glob`/`Grep`); they exist only as unused string literals in
forward-looking schema enums. This is a scope gap versus the request, not a
bug.

---

## 2. Repository & Architecture Assessment

```
app/
  api/v1/          FastAPI routers (captcha, jobs, ops, platforms, records, scraping, social)
  captcha/         Detection, classification, human-handoff, recovery, anomaly monitoring
  core/            Settings, exceptions, identifiers, logging
  orchestrator/    Job engine, recovery, platform locks, cancellation, result aggregation
  platforms/       10 platform adapters/engines + shared net_routing/browser/session helpers
  processing/      Normalizer, deduplicator, validator, quality_checker, collection_splitter
  reporting/       19-section PDF/Excel/PPTX analytics engine (LLM-optional)
  storage/         Mongo repositories, incremental writer, local JSON/CSV/Excel export
  workers/         Celery app + tasks (incl. Celery-beat Google News scheduler)
frontend/src/      React + Vite + Tailwind, no component library
tests/             5 files — see Section 10
```

**Implemented platforms (10):** Amazon, Flipkart, Alibaba, Samsung, Walmart,
Best Buy (e-commerce); Instagram, YouTube, Twitter/X, Google News
(social/media). **Not implemented:** Facebook, TikTok, Reddit.

**Strengths confirmed by direct code reading:**
- Motor/Mongo client lifecycle is keyed by the *running event-loop object*
  (not `id(loop)`, explicitly guarding against a GC'd loop's id being
  reused) and evicted correctly — a correctly-implemented analogue of the
  Redis-client-reuse fix made earlier this session.
- Bulk writes are chunked (500 ops, `ordered=False`) and backpressured
  (`IncrementalStore`'s writer queue caps at 50) — large jobs can't balloon
  memory.
- The Alibaba/Samsung CAPTCHA-dedup race fix (asyncio.Lock + double-checked
  locking) from earlier this session is confirmed still correctly in place.
- 9 of 10 platform engines pair every `new_page()`/`new_context()`/browser
  launch with a guaranteed close on every exit path, including exceptions.
- No dangerous code patterns anywhere (`eval`/`exec`/`shell=True`/unsafe
  `yaml.load`/`pickle.loads` — zero matches across the whole `app/` tree).
- Proxy credentials are consistently redacted before logging
  (`redact_credentials()`), and no secret value (cookie, token, password,
  proxy URL) was found logged in full anywhere.

**Architectural weaknesses confirmed:**
- **ARCH-001** (High) — a fully-implemented YouTube-enrichment feature and
  its documented public API flag (`ScrapingOptions.include_youtube`) are
  never actually called from `_run_job_once` (`app/orchestrator/engine.py:524-588`,
  `app/schemas/scraping.py:81-87`). Verified via `Grep`: zero call sites.
  Setting this flag on any job does nothing, silently.
- **ARCH-002 / JOB-001** (High, confirmed independently by two separate
  audit passes) — `raise_if_cancelled()` is only called inside the
  per-product/review loop of **3 of 10 platforms** (Alibaba, Amazon,
  Samsung). `app/orchestrator/cancellation.py:77-92` documents that it must
  be called explicitly at a safe boundary; `Grep` across Flipkart, BestBuy,
  Walmart, Instagram, Twitter, YouTube, and Google News engines found zero
  matches. The orchestrator itself only re-checks cancellation *between*
  whole job attempts (`engine.py:246,295`), and one attempt is the entire
  scrape — so cancelling one of these 7 platforms' jobs does nothing until
  it finishes on its own.
- **ARCH-003** (High) — `last_heartbeat_at` is only ever written by
  `IncrementalStore`, which only 5 of 10 platforms use
  (`supports_incremental=True`: Alibaba, Amazon, BestBuy, Samsung,
  Walmart). `job_heartbeat_timeout_minutes` defaults to **10.0**
  (`app/core/config.py:217`). Any legitimately-running job on Flipkart,
  Instagram, Twitter, YouTube, or Google News that takes longer than 10
  minutes (easy to reach — multi-page search, scrolling, comment
  enrichment) gets falsely flagged "abandoned" by the Celery-beat recovery
  pass (`app/orchestrator/recovery.py:98-107`, runs every 60s) and
  **re-dispatched as a duplicate**, even though it's healthy and still
  working. The original run's eventual terminal-state write then becomes a
  silent no-op once the recovery pass bumps `execution_version`.
- **ARCH-005** (Medium) — the Redis distributed platform-lock has a fixed
  4-hour TTL (`app/orchestrator/platform_locks.py:57,79`) that is never
  refreshed while held. A single job whose active scraping (excluding
  CAPTCHA-wait time, which does release the lock) runs past 4 hours can
  have its lock silently expire, letting a second queued job for the same
  platform start sharing the same persistent Chrome profile directory
  concurrently — the exact "stale browser lock" failure class this lock
  exists to prevent, reintroduced via TTL expiry.
- **ARCH-006** (Medium) — `app/captcha/anomaly_monitor.py`'s
  `evaluate_scrape_result`/`evaluate_response_time`/`evaluate_job_exception`
  each do an unlocked get→mutate→put against the anomaly baseline, outside
  the platform-lock's scope. Two jobs for the same platform finishing
  close together can lose updates to the anomaly-detection baseline
  (degrades soft-block detection, does not crash).
- **ARCH-007** (Low-Medium) — `result_aggregator._product_id` doesn't
  recognize Google News' `article_id` key, so same-run duplicate dedup is a
  silent no-op for that platform (Mongo storage self-heals via its own
  `_id`; only local JSON/CSV exports can show duplicate rows).
- **ARCH-008** (Medium, observability gap) — Amazon's 503/"rush hour"
  throttle backoff calls `app/platforms/challenge_resolution.py`'s `resolve()`
  directly, bypassing `captcha_manager`/`job_coordinator` entirely. This is
  a legitimate design choice (pure backoff, no human action needed), but it
  means Amazon throttle events never produce a persisted challenge,
  intervention event, or notification — invisible to the Action
  Center/anomaly dashboard, unlike every other access-restriction path in
  the app.
- **OPS-001** (Low, informational — explains a previously-open question)
  — Celery workers never log to file directly: `app/core/logging.py:13`
  always attaches a plain `StreamHandler(sys.stdout)`, and
  `worker_hijack_root_logger=False`/`worker_redirect_stdouts=False`
  (`celery_app.py:28-29`) mean Celery's own `--logfile` flag does not
  capture this app's logging. This fully explains the previously-observed
  0-byte `celery_worker2.log`/`3.log`/`4.log` files — a launch-configuration
  issue, not a code bug.

---

## 3. Platform-Wise Audit Summary

Full bug detail for every ID below is in **Section 4**. This section gives
each platform's health and any platform-specific edge-case/data-quality
notes not already captured as a numbered bug.

### E-commerce

| Platform | Health | Open bugs | Notes |
|---|---|---|---|
| **Amazon** | Most heavily engineered of the six — tiered-fallback variant mapping, budget-bounded review collection. | **AMZ-001** (Critical) | Also: `max_products` can overshoot by up to `detail_concurrency - 1` under concurrency (unverified live, low severity). |
| **Flipkart** | Clean this pass — dense inline bug-ID comments (F-H1..F-H4, F-M1..F-M7, F-L1..F-L5, F-C1/F-C2 from the 2026-12-15 audit) confirmed **already resolved**. | **SEC-002** (Critical) | Field-inference discipline (guessing `model_number`/`color`/`capacity` from title regex) is looser than Amazon's "never guess" rule — a data-quality inconsistency, not a bug. |
| **Alibaba** | Clean — CAPTCHA-dedup race fix confirmed intact with correct `notify_only` pattern; feedback-API pagination and price-ladder parsing both unusually well-hardened. | None | A dead `else` branch in `run()` is unreachable in the real adapter-driven path — confirmed harmless. |
| **Samsung** | Clean — most extensively self-documented platform in the repo; CAPTCHA fix confirmed intact with correct `notify_only` pattern. | None | `review_variant_attrs()` always returns `{}` in practice (Samsung's review API carries no SKU signal) — permanent data-granularity limit, not a bug, correctly reported as `parent_level`. |
| **Walmart** | Confirmed network-failure-reraise fix (this session) intact. **Least-verified platform in the codebase** — `parsing.py` explicitly documents `extract_variants`/`manufacturer_info`/`seller_info`/`delivery_info`/`warranty_info` as built from third-party docs, never confirmed against a live payload (proxy was down during development). | **WMT-001** (High), **WMT-002** (Medium) | `variant_details` is never populated — `_aggregate_availability()`/price-range logic permanently no-ops (matches old #W-H1, still open). |
| **Best Buy** | Confirmed network-failure-reraise fix (this session) intact. Already fixed the anonymous-review-collision problem Walmart's code claims but lacks. | **BBY-001** (High) | Same `variant_details`-never-populated gap as Walmart. |

### Social / Media

| Platform | Health | Open bugs | Notes |
|---|---|---|---|
| **Instagram** | Most defensively-written module in the repo — self-documents known tradeoffs inline, aborts cleanly instead of reporting false-empty success, real checkpoint/rate-limit detection. | **IG-002** (High) | **IG-001** (Low, potential/unverified): comments-only payload can be silently dropped if its post hasn't been ingested yet under unlucky request ordering — not reproduced live. |
| **YouTube** | API-key mode is solid (per-video comment failures isolated, real API errors propagate correctly). Playwright fallback mode is the weak path. | **YT-001** (Medium-High), **YT-002** (Medium-High) | |
| **Twitter/X** | Most carefully-reasoned session/auth module in the repo — distinguishes a dead session from a per-post restriction, handles X's identity-confirmation interstitial and stale SPA DOM nodes. "Log in now" flow confirmed intact. | **TWT-001** (Medium-High) | |
| **Google News** | Newest module — simple, well-isolated RSS-fetch adapter, no browser. Scheduled Celery-beat task correctly shares the same `JobManager.create_job()` path as manual jobs. | **GNEWS-001** (Low) | Whether a total RSS-fetch failure is adequately surfaced as a job failure (vs. a misleading "completed, 0 articles") was flagged by the social-platforms pass but not conclusively answered by the architecture pass — **open question**, not yet a confirmed bug either way. |

### Cross-platform patterns

1. The CAPTCHA `notify_only` gap is a systemic class, not a one-off — it
   spans Amazon, Walmart, Best Buy, and Instagram (AMZ-001, WMT-001,
   BBY-001, IG-002), while Alibaba, Samsung, and Amazon's own sign-in path
   demonstrate the correct pattern in the *same codebase* — this is an
   inconsistency, not a missing capability.
2. Confidence/anti-fabrication discipline in parsing varies sharply:
   Amazon/Samsung explicitly refuse to guess without a confirmed structural
   signal; Walmart's parsing is explicitly documented as
   never-live-verified in several central functions; Flipkart sits closer
   to Walmart's end for title-derived field inference.
3. Variant/SKU architecture differs with real consequences: Amazon,
   Flipkart, and Samsung all build real per-SKU `variant_details`; Walmart
   and Best Buy have **no variant_details producer at all** — their
   availability/price-range logic is permanently dead code.
4. Review-completeness reporting (`review_coverage()`/`incomplete_reason`)
   exists on Amazon, Flipkart, Alibaba, and Samsung but not on Walmart or
   Best Buy — a reporting-engine consumer can't tell "that's all the
   reviews" from "we stopped early" on those two platforms.
5. The same silent-empty-results failure class fixed for Walmart/BestBuy
   this session (dead proxy → false "completed, 0 results") still has open
   analogues on YouTube's Playwright path (YT-001) and Twitter's search
   path (TWT-001).

---

## 4. Confirmed Bugs — Master Table

| ID | Severity | File:Line | Function | Root Cause | Repro | Impact | Fix |
|---|---|---|---|---|---|---|---|
| **AMZ-001** | **Critical** | `app/platforms/amazon/engine.py:437-441` | `_resolve_captcha()` (called from every `_goto()`, i.e. every page load, and again in review pagination) | `handle_challenge(...)` called without `notify_only=self.cfg.headless`, unlike the identical call in `_ensure_signed_in()` two lines away. `job_coordinator._wait_for_human`'s `if headless:` branch sets the challenge straight to terminal `FAILED` — no notify, no `WAITING_FOR_HUMAN`. | Headless worker hits any CAPTCHA/interstitial during search, product, variant, or review navigation. | Job hard-fails with zero Action Center visibility and no recovery path — this is the engine's single most-travelled code path. | Add `notify_only=self.cfg.headless` at both call sites. |
| **SEC-002** | **Critical** (High given today's localhost-only deployment; Critical if ever exposed) | `app/platforms/flipkart/engine.py:294-306`; `app/schemas/scraping.py:56` (`SearchParams.marketplace`, no validation) | `FlipkartEngine._search_url` | Unlike Amazon/Alibaba/Instagram/Twitter, Flipkart never validates `marketplace` against an allowlist before building `https://www.<value>/search?...`. | `POST /api/v1/scraping/jobs` with `{"platform":"flipkart","search":{"product":"x","marketplace":"attacker.example.com"}}`. | The real Playwright browser (using Flipkart's persistent profile) navigates to an attacker-controlled host; can return crafted HTML written into Mongo/exports as if real, and is an SSRF-class primitive if ever network-exposed. | Validate `marketplace` against an allowlist (`flipkart.com`), same pattern as every other platform. |
| **WMT-001** | **High** | `app/platforms/walmart/engine.py:445-461` | `_wait_manual_solve()` (3 call sites) | Same root cause as AMZ-001. | Headless worker hits Walmart's press-and-hold CAPTCHA. | Job hard-fails invisibly, no recovery path. | Add `notify_only=self.cfg.headless` at all 3 sites. |
| **BBY-001** | **High** | `app/platforms/bestbuy/engine.py:763-779` | `_wait_manual_solve()` (3 call sites) | Same root cause as AMZ-001. | Headless worker hits Best Buy's bot-check or region splash. | Job hard-fails invisibly, no recovery path. | Add `notify_only=self.cfg.headless` at all 3 sites. |
| **IG-002** | **High** | `app/platforms/instagram/engine.py:1042-1046` | non-login checkpoint handler | Same root cause as AMZ-001 (Instagram's *login-wall* path already passes `notify_only` correctly — only this checkpoint doesn't). | Headless worker hits this specific Instagram checkpoint. | Job hard-fails invisibly, no recovery path. | Add `notify_only=self.cfg.headless`. |
| **ARCH-002 / JOB-001** | **High** | `app/orchestrator/cancellation.py:77-92`; 7 platform engines | `raise_if_cancelled` (never called in Flipkart/BestBuy/Walmart/Instagram/Twitter/YouTube/Google News) | Orchestrator only checks cancellation between whole job attempts, not mid-scrape, for these 7 platforms. | Cancel a running job on any of the 7 affected platforms. | "Cancel" is a no-op — job runs to completion regardless. | Add `await raise_if_cancelled(job_id)` at a safe per-product/page boundary in each of the 7 engines. |
| **ARCH-003** | **High** | `app/orchestrator/recovery.py:98-107`; `app/core/config.py:217` (`job_heartbeat_timeout_minutes=10.0`) | `recover_stuck_jobs` | Heartbeats only exist for `IncrementalStore`-using platforms (5/10). Non-incremental platforms (Flipkart, Instagram, Twitter, YouTube, Google News) never get one, so any run past 10 minutes looks "abandoned." | Run a legitimately long (>10 min) job on any of the 5 non-incremental platforms. | Healthy job gets duplicate-redispatched; wasted re-scrape, potential duplicate CAPTCHA/login triggers; original job's terminal write silently becomes a no-op. | Wire a lightweight heartbeat into the generic job loop for all platforms, or exempt non-incremental platforms from heartbeat-based recovery in favor of `job_hard_time_limit_seconds`. |
| **ARCH-001** | **High** | `app/orchestrator/engine.py:524-588`; `app/schemas/scraping.py:81-87` | `_should_enrich_youtube`/`_enrich_youtube` | Fully implemented feature + documented public API flag (`include_youtube`) never called anywhere — `Grep`-confirmed zero call sites. | Submit any e-commerce job with `scraping_options.include_youtube: true`. | Documented feature silently does nothing. | Wire the call into `_run_job_once`, or remove the dead code + misleading schema field. |
| **SEC-001** | **High** (context-dependent — Low if genuinely never exposed beyond localhost) | `app/main.py` (no auth dependency/middleware anywhere); confirmed independently by 3 of 7 audit passes | entire API | No authentication/authorization, no CORS policy, anywhere. | Reach the port with any HTTP client. | Full read/write access to all data, job control, and the destructive-capable `app/ops` backup/restore routes, for anyone who can reach the socket. Mitigated today only by `uvicorn`'s `127.0.0.1` default — not enforced in code. | Add a minimal API-key dependency before ever exposing this beyond localhost; document the localhost-only assumption explicitly. |
| **YT-001** | **Medium-High** | `app/platforms/youtube/engine.py:921-980` | `_pw_search_videos` | When `ytd-video-renderer` never renders within 12s (consent/bot-check interstitial, markup drift), the function falls through a broad-except branch and returns `[]` — indistinguishable from a genuinely empty search. | A YouTube Playwright-path search hits a render/block failure. | Job reports `completed`, 0 videos, no error — same failure class fixed for Walmart/BestBuy this session, left open here. | Track whether a real navigation/render ever succeeded; re-raise on total failure instead of returning `[]`, mirroring the Walmart/BestBuy fix. |
| **YT-002** | **Medium-High** | `app/platforms/youtube/engine.py` (whole Playwright path) | n/a — absence | Unlike every other browser-driven platform, YouTube's Playwright engine has **no CAPTCHA/"unusual traffic" detection** and no `app.captcha` integration at all. | YouTube ever shows an anti-bot interstitial to the Playwright path. | Invisible to the operator — manifests only as empty results (compounds YT-001). | Add a block/CAPTCHA detection + `captcha_manager.handle_challenge` call, mirroring Instagram/Twitter's pattern. |
| **TWT-001** | **Medium-High** | `app/platforms/twitter/engine.py:1150-1156` | `run()` search-result collection | After a successful authenticated navigation, if no `article` elements render within timeout, `run()` only appends a warning and proceeds with `posts=[]` — unlike Instagram's adapter, which aborts the job (`ScrapingError`) when nothing was collected. | A soft/undetected block on `/search`, or selector/markup drift, after a confirmed-good page load. | Job reports `completed`, 0 posts, no error — same failure class as YT-001, same root cause class fixed for Walmart/BestBuy. | Raise instead of warn when zero candidates are found across every scroll round after a confirmed-good load, mirroring Instagram's `engine.aborted` pattern. |
| **TEST-001** | **High** (process/coverage gap) | `tests/` (5 files total) | n/a | 8 of 10 platforms, the entire `app/captcha/*` subsystem, and the entire `app/reporting/*` engine have zero automated tests. Even this session's own fixes (CAPTCHA dedup race, Walmart/BestBuy reraise) have no permanent regression test — only ad-hoc scratchpad scripts. | n/a | High regression risk on every untested area; a future change can silently reintroduce any bug already found and fixed. | See Section 10 for specific recommended test files. |
| **WMT-002** | Medium | `app/platforms/walmart/mapper.py:255-260` | `_review_record()` | Code comment claims parity with Best Buy's anonymous-review-disambiguation fix, but the index-based fallback branch (`bestbuy/mapper.py:306-315`) was never actually ported — Walmart hashes only `(product_id, reviewer, posted, text)` with no list-index fallback. | Two genuinely distinct anonymous (no name/date/text) Walmart reviews on the same product. | Both hash identically; the second is silently dropped as a duplicate — real review data loss. | Port Best Buy's index-based fallback branch into Walmart's `_review_record()`. |
| **ARCH-005** | Medium | `app/orchestrator/platform_locks.py:57,79` | `_redis_acquire`/`platform_lock` | Fixed 4-hour lock TTL, never refreshed while held. | A single job's active scraping (excluding CAPTCHA-wait) runs past 4 hours. | Two jobs can share one Chrome profile directory concurrently — the exact "stale browser lock" class this lock exists to prevent. | Refresh (`PEXPIRE`) the TTL from inside the poll/heartbeat cycle while the lock is held. |
| **ARCH-006** | Medium | `app/captcha/anomaly_monitor.py:39-43,87,97-113,123-126` | `evaluate_scrape_result`/`evaluate_response_time`/`evaluate_job_exception` | Unlocked get→mutate→put against the shared anomaly baseline. | Two jobs for the same platform finish within the same second. | Lost updates to anomaly-detection sample counts/streaks — degrades detection, doesn't crash. | Use an atomic Mongo update (`$push`/`$inc` with `$slice`), or guard with a per-platform lock. |
| **ARCH-008** | Medium | `app/platforms/challenge_resolution.py` via `app/platforms/amazon/engine.py:548` | Amazon 503/throttle backoff | Bypasses `captcha_manager`/`job_coordinator` entirely — pure backoff, no persisted challenge/notification. | Amazon hits a 503/"rush hour" throttle. | Throttle events are invisible to the Action Center/anomaly dashboard, unlike every other access-restriction path in the app. | Route through `captcha_manager` (even if it auto-resolves without a human) for consistent observability, or explicitly document the intentional bypass. |
| **DATA-001** | Medium | `app/storage/incremental.py:178-191`; `app/orchestrator/engine.py:339-356` | `IncrementalStore._flush`; end-of-job dedup pass | Dedup runs twice for incremental-storage platforms (Alibaba/Amazon/BestBuy/Samsung/Walmart): once per ~500-record flush batch, once more at job end over the complete set — but the corrected end-of-job verdict is only **written to Mongo** for not-yet-flushed records, not for already-flushed batches. | The same review content (by `content_hash`) appears in two different flush batches of one job. | MongoDB can under-report true duplicate content for large incremental jobs; the exported JSON/Excel file is *not* affected (uses the corrected in-memory set) — so DB and export can disagree for the same job. | Re-run dedup over the complete record set before any DB write and re-upsert already-flushed records whose verdict changed, or make content-hash lookups job-scoped across all batches instead of batch-local. |
| **SOC-001** | Medium | `app/processing/collection_splitter.py:554-556` (reads `reviews_collected`/`top_level_reviews`/`replies`); `app/platforms/instagram/mapper.py:336-343` (produces `comments_available`/`comments_extracted`/`top_level_extracted`/`replies_extracted` instead) | `_social_post_doc()` | Key-name mismatch: the splitter's generic social-post builder expects Twitter's key names (which match the shared `STANDARD_SOCIAL_RECORD` schema); Instagram's mapper uses different native key names and is never run through the Twitter-only projection step that would reconcile them. | Any Instagram job with comments collected. | Every Instagram record in the derived `instagram_posts` summary collection has `comments_collected`/`comments_available`/`replies_collected` permanently null, even though the data is fully present elsewhere in the record under different keys. Raw per-record data is intact; only the cross-post analytics summary collection is affected. | Either rename Instagram's mapper keys to match `STANDARD_SOCIAL_RECORD`, or have the splitter read platform-appropriate key names with a fallback chain. |
| **PERF-001** | Medium | `app/storage/repositories/job_repository.py:121-130` | `list_all()` | Fetches every document in the `jobs` collection into Python memory with no server-side `.limit()`/`.sort()`, then sorts/slices in application code. | Call the job-history/monitor endpoint once the `jobs` collection has grown large. | Linear slowdown and memory growth proportional to total jobs ever created, forever. | Use `.sort("created_at", -1).limit(limit)` server-side. |
| **API-001 / UI-001** | Medium | `app/main.py:65-70` (only `AppError` gets the JSON envelope); `frontend/src/api/client.js:8-9` (`JSON.parse` runs before the `res.ok` check) | `_app_error_handler`; `request()` | Any unhandled non-`AppError` exception falls through to Starlette's default plain-text `"Internal Server Error"` body; the frontend unconditionally `JSON.parse`s every response body before checking status, throwing an uncaught `SyntaxError` on that plain-text body instead of a usable error. | Any uncaught bug/library exception in any endpoint (e.g. a malformed legacy job document causing a `KeyError`). | Every frontend error handler expecting `{"error":{"message":...}}` instead sees a confusing raw JS parse error; `err.status` is undefined so status-based UI branching silently fails. | Add a catch-all FastAPI exception handler returning the same JSON envelope; wrap the frontend's `JSON.parse` in try/catch with a `res.statusText` fallback. |
| **UI-002** | Medium | `frontend/src/pages/JobsMonitor.jsx:102-146`; no backend route for `local_data/exports/**` | job detail panel | `JobStatusResponse.exports` (per-format file paths) is returned by the API but never rendered in the UI, and no route serves those files for download (only generated analytics *reports* have a working download path). | Complete any scrape job, open its detail panel. | A completed job's raw JSON/CSV/Excel export is invisible and undownloadable from the UI — only retrievable by a human with filesystem access to the server/desktop machine. | Render `exports` as download links, backed by a new `GET /jobs/{job_id}/exports/{format}` route that validates the path stays under `local_data/exports/`. |
| **GNEWS-001** | Low | `app/platforms/google_news/scheduler.py:44-50` | `refresh_tracked_news` | A bare (no `:keyword`) tracked-brand entry sets both `search.product` and `search.brand` to the same brand name; `_build_query()` joins `[brand, product, *keywords]`, producing a duplicated query like `"Acme Acme"`. | Configure a tracked-brand entry with no keyword suffix; trigger the scheduled task. | Redundant/duplicated search term sent to Google News RSS — cosmetic data-quality issue, not a crash. | Deduplicate the joined query terms, or drop `product` when it equals `brand`. |
| **PERF-002 / ARCH (dedup_locks)** | Low | `app/captcha/job_coordinator.py:75` (`_dedup_locks` dict) | `handle_challenge()` | Never evicts entries, keyed `(job_id, platform, intervention_type)`, for the life of the worker process. | Process stays up across many thousands of CAPTCHA-hitting jobs. | Slow, unbounded (but low-impact — tiny `asyncio.Lock` objects) memory growth. | Evict on job terminal state, or switch to a bounded LRU. |
| **PERF-003** | Low | `app/platforms/amazon/engine.py:369-372`, `run():1319-1384` | `_launch()`/`run()` (non-persistent-profile path) | `browser` object from `_do_launch()` is discarded; only `ctx` is retained and closed in `finally` — `browser.close()` is never called explicitly, unlike all 5 other engines with the same pattern. | Run a non-persistent-profile Amazon job. | The underlying Chromium process isn't explicitly closed — relies on `async_playwright()`'s own driver-shutdown cleanup at the end of the same `run()` call, bounded but not immediate/explicit. | Retain and explicitly close the `browser` reference in `finally`, mirroring the other 5 engines. |
| **PERF-004** | Low | `app/platforms/amazon/engine.py:675` | review-page fetch retry | Fixed-delay backoff (`3 * attempt`), no jitter — the only such site in the codebase; every other retry site uses `random.uniform(...)`. | Concurrent Amazon jobs hit the same failure simultaneously. | Minor thundering-herd risk on retry. | Add jitter: `3 * attempt + random.uniform(0, 1.5)`. |
| **API-002** | Low | `app/api/v1/social.py:17` | module init | Constructs its own `JobManager()` instead of importing the shared singleton `scraping.py`/`jobs.py` both correctly use — violates the codebase's own documented "one shared instance" invariant. | Compare `social.py:17` to `scraping.py:5`. | None today (`JobManager` is currently stateless) — latent risk if it ever gains instance state. | Import the shared `job_manager` singleton instead. |
| **UI-003** | Low | `frontend/src/pages/DataExplorer.jsx` (whole file) | `DataExplorer` | No export/download affordance for Mongo-backed record search results — only a CLI script (`app/tools/export_db_to_excel.py`) exists, with no UI/API exposure. | Search/filter records in Data Explorer. | No way to get filtered results out of the browser except reading rows 20 at a time. | Add a paginated export action/endpoint, or surface the existing CLI script in the UI as a documented workaround. |
| **SEC-004** | Low | `app/platforms/browser_launch.py:331-332` | `launch_direct_chrome` (Chrome-fallback path) | Creates a temp profile dir under the OS temp folder when no persistent `profile_dir` is given and Playwright's own launcher failed; never `rmtree`s it. | The rare Chrome-fallback launch path is used repeatedly. | Disk-space leak, low severity, fallback-path-only. | `rmtree` the temp dir on context close. |
| **OPS-001** | Low, informational | `app/core/logging.py:13`; `app/workers/celery_app.py:28-29` | logging setup | Explained above in Section 2 — Celery's `--logfile` doesn't capture this app's stdout-based logging. | Start a worker with `--logfile`. | Explains the previously-found 0-byte `celery_worker2/3/4.log` files — operational, not a code bug. | If per-worker file logs are wanted, add an explicit `FileHandler` in `app/core/logging.py`, or rely on shell redirection as currently done for `celery_worker.log`. |

---

## 5. Potential / Unverified Risks

Clearly distinct from Section 4 — these are plausible but not reproduced
live, or depend on a future code change to become active:

- **Amazon `max_products` overshoot** under `detail_concurrency > 1`: the
  length check on `models` happens before an `await`, so concurrent tasks
  can all pass the check before any appends — can overshoot the cap by up
  to `detail_concurrency - 1`. Not reproduced live; low severity
  (over-collection, not corruption).
- **IG-001**: Instagram's `ingest()` can silently drop a comments-only
  payload if its parent post's own JSON hasn't been ingested yet, under
  unlucky request ordering. Plausible, not reproduced live.
- **GNEWS-002 / GNEWS-R1**: whether a total Google News RSS-fetch failure
  (DNS/timeout/HTTP error) is adequately surfaced as a job failure, or
  silently reports "completed, 0 articles" the way Walmart/BestBuy used
  to — flagged by the social-platforms pass, not conclusively resolved by
  the architecture pass. **Needs a follow-up read of how the orchestrator
  treats a warnings-only, non-raised empty result** before deciding if this
  needs the same re-raise treatment applied to Walmart/BestBuy.
- **`job_coordinator`'s per-call dedup lock doesn't prevent duplicate
  concurrent *waits* on a reused challenge_id** for any platform other than
  Alibaba/Samsung, which separately added their own engine-level lock
  around the entire detect+handle_challenge call. Currently dormant because
  Amazon/BestBuy/Walmart/Instagram/Twitter's product/review loops run
  strictly sequentially (no `asyncio.gather`/concurrent tasks in those
  loops today) — would resurface silently if concurrency is ever added to
  any of those five engines without replicating the Alibaba/Samsung lock
  pattern.
- **`platform_options: dict[str, dict[str, Any]]`** (`app/schemas/scraping.py:315`)
  is `Any`-typed on its inner values; only spot-checked (Instagram
  `profiles`, Twitter `target_accounts`) for safe usage — not exhaustively
  traced across all ~9 platforms' option consumers for a path/shell/SSRF
  risk.
- **MongoDB query performance at scale**: `record_repository.stats()`
  iterates every matching document in Python to bucket by day rather than
  using a Mongo aggregation pipeline — fine today (collections are small),
  would need revisiting if `records` grows into the millions.
- **No equivalent embedded-array cap for Instagram/Twitter reviews/replies**
  the way `record_repository._cap_youtube_comments` caps YouTube comments
  to stay under MongoDB's 16MB document limit — unverified in practice (no
  evidence it has actually happened), but an asymmetry worth closing.
- **Dependency CVEs could not be checked** — no internet access in this
  environment for `pip-audit`/`npm audit`/live CVE databases. All installed
  versions look recent, not obviously stale majors, but this is not a
  substitute for an actual audit-tool run.
- `requirements.txt` uses unpinned `>=` ranges throughout rather than a
  lockfile — a fresh install could silently pick up a different version
  than what's actually running today.

---

## 6. Edge Case Findings & Missing Test Scenarios

See the coverage matrix in Section 10. Edge cases from the original audit
brief with **no test coverage anywhere**: empty results (any platform),
CAPTCHA/rate-limit/login-expiry (any platform), network failure/timeout
(including the Walmart/BestBuy fix made this session), browser crash /
interrupted job / recovery (`recovery.py`, `recovery_engine.py`). Partial
coverage exists only for duplicate-record handling (Twitter has one test;
no e-commerce equivalent).

Platform-specific edge cases not covered by any test or explicit handling,
beyond what's already a numbered bug above:
- Walmart/Best Buy: no `review_coverage()`/`incomplete_reason` signal, so a
  consumer can't distinguish "that's all the reviews" from "we stopped
  early" (contrast with Amazon/Flipkart/Alibaba/Samsung, which all have
  this).
- Samsung: `review_variant_attrs()` always returns `{}` — a permanent,
  correctly-reported data-granularity limit (every review reported
  `parent_level`), not an edge case to fix, just to be aware of downstream.

---

## 7. Data Quality & Database Reliability Assessment

**Strong structural consistency.** Every platform funnels through the same
`_product_doc`/`_review_doc_from_*`/`_retailer_doc` builders in
`collection_splitter.py`, so `products`/`reviews`/`retailers` have one
consistent shape regardless of source platform, with platform-specific
extras preserved verbatim under `platform_attributes` rather than lost or
coerced.

**Product/review identity keys are stable across re-scrapes** — ids prefer
the platform's real id, falling back to a content-derived hash only for
placeholder/missing ids, and the fallback deliberately excludes any
positional/list-index component so re-scraped content correctly upserts
instead of duplicating.

**Previously-flagged candidate issues, re-verified against current code and
found RESOLVED (not re-flagged as bugs):**
1. `collection_splitter._social_post_doc()`'s influencer-field propagation
   (`author_verified`/`author_is_influencer`/`author_influencer_tier`/`author_type`,
   with `badge` fallback) — present and correct at lines 541-549.
2. `twitter/mapper.py`'s `AuthorBlock` reading engine-computed
   `influencer_details`/`account_classification` — present and correct at
   lines 296-300, with an in-code comment documenting this was previously
   dropped and has since been fixed.
3. `report_data_service.py`'s `_PRODUCT_FIELDS` projection missing
   `"promotion"` — present and correct at line 31 (projected) and copied at
   line 149.

**Confirmed issue:** DATA-001 (incremental cross-batch dedup gap, Section 4).

**Other notes:**
- No currency normalization exists anywhere in the codebase (`Grep` for
  `currency_convert`/`exchange_rate` — zero hits). Prices are stored
  verbatim in each platform's native currency; any cross-currency aggregate
  outside this audit's scope (the reporting engine) must do its own
  conversion.
- `app/processing/normalizer.py` does not actually normalize fields despite
  its name — it's an 8-line wrapper around dedup + validate. Real
  field-level normalization lives decentralized in individual platform
  mappers (not audited in depth in this pass).
- `validator.py` only rejects records missing *required* fields; every
  other quality signal is recorded (`missing_optional_fields`) but never
  blocks storage — likely deliberate (partial data still useful), but a
  weaker guarantee than `quality.status == "accepted"` implies to a
  downstream reader.
- `langdetect`-based language tagging can mislabel short/mixed-script
  content — confirmed directly: a real Flipkart export record containing a
  Devanagari-script review was tagged `language: "en"`. A known
  `langdetect` weakness, not a code bug, with no confidence threshold or
  fallback currently applied.
- Indexes are well-matched to actual query patterns for every collection
  reviewed; no dead or missing index found for a hot query path in scope.
- Partial bulk-write failures (`BulkWriteError`) are logged with up to 20
  failing doc ids but don't affect the job's own reported status — worth
  checking against real-world failure rates if this becomes a concern.

---

## 8. API, Frontend, Export & End-to-End Workflow Findings

**Full trace — New Extraction form → job creation → polling → CAPTCHA
intervention → completion → Data Explorer → export:**

- Form → job creation: clean. Request/option validation happens before any
  DB or dispatch work, mapped to proper 422 errors.
- Job creation → dispatch: clean. Correctly branches inline-vs-Celery, with
  a documented Windows Proactor-loop workaround for the inline path.
- Status polling: clean — `useTrackedJobs` polls every 4s with correct
  interval cleanup; no leak.
- CAPTCHA intervention surfaced: clean — `CaptchaAccess.jsx`'s 6 separate
  polling loops (5 platform-specific + 1 general) all have correct
  `clearInterval` cleanup on unmount. (The 5 near-identical blocks are a
  DRY opportunity, not a bug.)
- **Job completion → cancellation guarantee: broken for 7/10 platforms —
  see ARCH-002/JOB-001.** This is the most load-bearing break in the whole
  trace, since the UI actively offers a "Cancel" button that implies it
  works everywhere.
- Job completion → data retrievable in Data Explorer: works correctly via
  `GET /records`.
- **Job completion → export downloadable: broken for raw scrape-job
  exports — see UI-002/UI-003.** Only generated analytics *reports* (a
  separate subsystem) have a working download path end-to-end.

**Authentication/authorization assessment:** see SEC-001 (Section 4) — none
exists anywhere; acceptable for the app's current localhost-only shape, not
enforced in code.

**Export correctness (verified against real files, not just code):**
- JSON export correctly preserves Unicode/multilingual content — confirmed
  against a real exported file containing unescaped Devanagari text.
- The 2-byte `"[]"` empty-array export for the earlier Walmart/BestBuy
  dead-proxy jobs is correct, intended behavior for zero records — the
  export mechanism itself was never at fault.
- Excel export uses `Workbook(write_only=True)` (correct for large
  datasets), truncates oversized cells visibly rather than raising, and
  gives reviews their own sheet.
- CSV export correctly guards against formula injection (`=`/`+`/`-`/`@`
  prefix escaping) and uses `utf-8-sig` for correct non-Latin rendering in
  Excel.
- Export column sets correctly differ by platform category (social-only
  fields excluded from e-commerce exports).
- Missing-field handling degrades gracefully to blank cells, never crashes.

---

## 9. Security Vulnerabilities & Performance Bottlenecks

**Security — see Section 4 for full detail on SEC-001/SEC-002/SEC-004.**
Additional findings not already a numbered bug:
- **SEC-003** (Low, informational, not itself a vulnerability): no CORS
  middleware is configured at all — this is actually the *safe* default
  (browsers enforce same-origin), flagged only so that if CORS is ever
  added later, it is never configured as
  `allow_origins=["*"]` + `allow_credentials=True` (a common, dangerous
  copy-paste combination).
- SSRF, MongoDB injection, and path traversal were **specifically checked
  and ruled out** as general classes (beyond the Flipkart-specific
  SEC-002): proxy targets are server-config-only and never
  request-influenced; free-text search is `re.escape()`'d before reaching
  a Mongo `$regex` filter and no endpoint passes an unstructured dict into
  a query; filesystem path sanitization strips separators before any
  path-join.
- No raw secret values (cookies, tokens, passwords, proxy URLs) were found
  logged anywhere in the codebase.
- Backup/restore (`app/ops/backup.py`/`restore.py`) is Celery-beat-only,
  never reachable via any HTTP route — no injection surface via user input
  for the underlying `mongodump`/`mongorestore` calls.

**Performance — see PERF-001 through PERF-004 in Section 4.** Additional
notes:
- Celery concurrency (worker count/prefetch) is not configured in code —
  presumably set via CLI flags at startup, not inspected in this pass.
- `platform_lock()` only serializes same-platform jobs, by design — there
  is no global ceiling on "N different platforms' jobs running
  simultaneously, each launching its own browser." Worth awareness if job
  volume scales up; not a bug given the architecture's documented intent.
- No blocking synchronous I/O found inside any async function anywhere in
  the codebase (`Grep` for `requests.get/post`, `time.sleep` — zero
  matches). The one genuinely slow synchronous operation (Excel generation
  via openpyxl) is correctly offloaded via `asyncio.to_thread`.
- Browser-resource-leak checklist: **9 of 10 platforms correctly pair every
  page/context/browser with a guaranteed close on every exit path.** Only
  Amazon has a gap (PERF-003), and it's low-severity/bounded.

---

## 10. Test Execution Results, Coverage Gaps & Limitations

**Actually executed** (not assumed):
```
.venv/Scripts/python.exe -m pytest -q
```
**Result: 112 passed, 0 failed, 0 skipped, 16.09s.** One cosmetic
`PytestDeprecationWarning` (`asyncio_default_fixture_loop_scope` unset).
`pytest-timeout` is not installed; no timeout flag was used or needed.

**Coverage matrix:**

| Area | Tested? | Depth |
|---|---|---|
| Instagram | Yes | Deep (`test_instagram.py`, 416 lines) |
| Twitter/X | Yes | Very deep (`test_twitter_platform.py`, 1594 lines) |
| Amazon, Flipkart, Alibaba, Samsung, Walmart, Best Buy | **No** | Zero dedicated tests for any of the 6 e-commerce platforms |
| YouTube, Google News | **No** | Zero dedicated tests |
| `app/captcha/*` (entire subsystem) | **No** | Zero tests — includes this session's own dedup-lock race fix, verified only by an ad-hoc scratchpad script |
| `app/orchestrator/*` | Partial | Only Instagram's `run_job()` end-to-end path is exercised (mocked adapter); no coverage of retries, cancellation, recovery, or platform-lock serialization |
| `app/storage/*` | Partial | Only the local (no-Mongo) path is tested; the MongoDB-backed path has zero tests |
| `app/processing/*` | Indirect only | Exercised transitively through Instagram/Twitter mapper tests; no direct unit tests |
| `app/reporting/*` (entire engine) | **No** | Zero tests for the whole 19-section PDF/Excel/PPTX analytics engine |
| `app/api/v1/*` | Partial | Only `social.py`'s validation path is tested; no FastAPI `TestClient` test exists for `jobs.py`, `captcha.py`, `records.py`, `platforms.py`, or `ops.py` |

**Recommended new tests (described, not implemented, per repo's
no-new-test-files-without-asking convention being respected here as
descriptions only):**
- `tests/test_walmart_bestbuy_nav_failure.py` — mock `page.goto` to raise
  `net::ERR_TIMED_OUT`; assert re-raise + `network_error` classification.
  Directly guards this session's fix.
- `tests/test_captcha_dedup_race.py` — promote the scratchpad
  `_diag_captcha_race.py` script into a permanent test. This session's
  CAPTCHA-race fix currently has no regression test at all.
- `tests/test_amazon_parsing.py` / `tests/test_flipkart_parsing.py` /
  `tests/test_samsung_parsing.py` / `tests/test_alibaba_parsing.py` — mock
  HTML fixtures (reuse each engine's existing `_save_debug` output) feeding
  `parsing.py` directly, mirroring `test_instagram.py`'s structure.
- `tests/test_orchestrator_recovery.py` — simulate a stuck/orphaned job,
  assert correct recovery; would have caught ARCH-003.
- `tests/test_api_jobs.py` — FastAPI `TestClient` coverage for
  `/jobs`, `/captcha/*` validation/error-response shape.

**Limitations of this audit:** no internet access (no live CVE lookups), no
destructive live testing against real platforms, MongoDB was queried
read-only for only a couple of spot-checks, and `platform_options`'
Any-typed inner values were not exhaustively traced across all 9 consuming
platforms (see Section 5).

---

## 11. Prioritized Remediation Roadmap

**Critical**
1. **AMZ-001** — add `notify_only=self.cfg.headless` to Amazon's
   per-navigation CAPTCHA handler (widest blast radius of any single bug in
   this audit).
2. **SEC-002** — validate Flipkart's `search.marketplace` against an
   allowlist.

**High**
3. **WMT-001**, **BBY-001**, **IG-002** — same `notify_only` fix as AMZ-001,
   3 more call-site groups.
4. **ARCH-002 / JOB-001** — wire `raise_if_cancelled()` into the 7
   platforms' scrape loops that don't call it.
5. **ARCH-003** — fix false stuck-job recovery for the 5 non-incremental
   platforms (heartbeat gap).
6. **ARCH-001** — wire up or remove the dead YouTube-enrichment feature.
7. **SEC-001** — document the localhost-only assumption explicitly;
   consider a minimal API-key gate before any wider exposure.
8. **YT-001, YT-002, TWT-001** — close the silent-empty-results gap on
   YouTube/Twitter search, and add CAPTCHA detection to YouTube's Playwright
   path.
9. **TEST-001** — prioritize regression tests for this session's own two
   fixes (CAPTCHA race, Walmart/BestBuy reraise) first, then expand
   e-commerce-platform and CAPTCHA-subsystem coverage.

**Medium**
10. **WMT-002** — port Best Buy's anonymous-review-collision fix into
    Walmart.
11. **ARCH-005, ARCH-006, ARCH-008** — lock-TTL refresh, anomaly-baseline
    race, Amazon throttle observability gap.
12. **DATA-001** — incremental cross-batch dedup gap.
13. **SOC-001** — Instagram comment-coverage key mismatch.
14. **PERF-001** — bound `job_repository.list_all()`.
15. **API-001 / UI-001** — consistent error envelope + defensive JSON
    parsing on the frontend.
16. **UI-002** — surface raw job exports for download in the UI.
17. **GNEWS-001** — dedupe Google News scheduled-query terms.

**Low**
18. **PERF-002, PERF-003, PERF-004, API-002, UI-003, SEC-004, OPS-001** —
    see Section 4 for each; none are urgent, all are quick, isolated fixes.

---

## 12. Production Readiness Assessment

**Ready for its actual current use case** (a single-user Windows desktop
tool, localhost-only, operator present to handle CAPTCHA/login prompts)
**with caveats.** Not ready for unattended/headless production operation at
scale without addressing the Critical/High items above — specifically, the
CAPTCHA `notify_only` gap means a meaningful fraction of headless-mode jobs
across 4 platforms can fail silently with no way for an operator to even
notice, let alone recover, short of noticing the job never completed. Not
ready for any deployment beyond localhost without fixing SEC-001 (auth) and
SEC-002 (Flipkart marketplace validation) first.

The architecture itself is sound and the codebase shows real,
incident-driven maturity in its best-covered areas (Alibaba, Samsung,
Instagram, Twitter, the storage layer). The gap between those areas and the
weaker ones (Walmart/BestBuy's unverified parsing, the near-total lack of
e-commerce/CAPTCHA/reporting test coverage) is the main risk to long-term
maintainability — not a sign of poor engineering, but of uneven investment
across platforms added at different times under different pressures.

**Required before broader production use:**
- All Critical and High items in Section 11.
- A working (non-dead) US residential proxy for Walmart/BestBuy — already
  known from this session, still an open operational item outside code.
- At minimum, regression tests for this session's own fixes before they
  can regress silently.
