# Web Data Extractor — Application Overview & End-to-End Flow

This document describes what the application does, how a request moves
through the system end to end, every feature area, and how the pieces fit
together. It reflects the `dev` branch as of 2026-12-15.

---

## 1. What this application is

A platform-pluggable web data extraction service. It scrapes:

- **Product listings, offers, and reviews** from six e-commerce platforms
  (Alibaba, Amazon, Flipkart, Samsung, Best Buy, Walmart), and
- **Posts/videos and their comments** from three social/media platforms
  (Instagram, Twitter/X, YouTube),

normalizes everything into one common record schema, stores it in MongoDB
(or local JSON/Excel/CSV files if MongoDB is disabled), and generates
analytics reports (PDF/Excel, with optional LLM-written narrative insights)
on top of the stored data.

It is a FastAPI service backed by Playwright-driven browser automation,
with Celery for background job execution and a self-hosted MongoDB +
backup/restore/retention system for persistence.

---

## 2. High-level architecture

```
                         ┌─────────────────────────┐
  Client ───HTTP────────▶│   FastAPI app (main.py) │
                         └───────────┬─────────────┘
                                     │
                 ┌───────────────────┼────────────────────┐
                 ▼                   ▼                    ▼
        /api/v1/scraping    /api/v1/jobs,platforms   /reports (reporting)
        /api/v1/social              │                     │
                 │                  │                     │
                 ▼                  │                     ▼
         JobManager.create_job()    │           ReportService (async)
                 │                  │                     │
     inline thread/task  OR  Celery task                  │
       (job_executor)       (run_scrape_job)               │
                 │                  │                     │
                 └────────┬─────────┘                     │
                          ▼                                │
                 Orchestrator.run_job()                    │
          (per-platform lock, retry loop, cancel checks)   │
                          │                                │
                          ▼                                │
              PlatformAdapter.scrape()                      │
        (Playwright browser automation, per-platform)       │
                          │                                │
                          ▼                                │
          Processing pipeline (dedupe → validate →          │
            normalize → quality-check)                      │
                          │                                │
           ┌──────────────┼───────────────┐                │
           ▼               ▼               ▼                │
   MongoDB (records, CollectionsRepository  Local JSON/      │
    products, reviews,   (products/reviews/  Excel/CSV        │
    retailers, ...)       social_users/...)  export           │
           │                                                  │
           ▼                                                  │
  review_sentiment_sync (lexicon sentiment/aspects/complaints) │
           │                                                  │
           └─────────────────────── feeds ────────────────────┘
                                                               ▼
                                               Reporting subsystem reads
                                               reviews/report_review_sentiments,
                                               computes analytics, generates
                                               PDF/Excel + LLM/deterministic
                                               insights
```

Supporting infrastructure that cuts across all of the above: a shared
platform-adapter contract and registry, anti-bot/CAPTCHA handling, US-proxy
routing for geo-restricted platforms, persistent authenticated browser
profiles, and a Celery-Beat-scheduled MongoDB backup/restore/retention/
disk-monitoring system.

---

## 3. Tech stack

| Area | Library/Tool |
|---|---|
| Web/API | FastAPI, Uvicorn, Pydantic v2 + pydantic-settings |
| Task queue | Celery + Redis (broker and result backend) |
| Browser automation | Playwright (+ playwright-stealth), lxml, BeautifulSoup4 |
| Storage | MongoDB via Motor (async driver) + PyMongo; openpyxl for Excel |
| Identifiers | uuid6 (UUIDv7 backport) |
| NLP | langdetect (language detection), an in-house lexicon classifier |
| Reporting | ReportLab (PDF), Matplotlib (charts), httpx (LLM provider calls) |
| Media | faster-whisper (audio/video transcription) |
| Testing | pytest, pytest-asyncio |
| Deployment | Docker Compose (MongoDB 7.0 + Redis 7) |

---

## 4. End-to-end flow: from API request to stored, reported data

### 4.1 Request intake

A client calls one of:

- `POST /api/v1/scraping/jobs` — general e-commerce/social job creation
  (`ScrapeJobRequest` body: `platform`, `search`, `filters`,
  `scraping_options`, `platform_options`).
- `POST /api/v1/social/jobs` — a social-specific request shape
  (`SocialScrapeRequest`), converted internally into the same
  `ScrapeJobRequest`; rejects any platform not in the implemented social set.

Both land in `JobManager.create_job()` (`app/orchestrator/job_manager.py`):

1. Look up the platform's adapter via `registry.get_adapter(platform)`.
2. `adapter.validate_options(raw)` then `adapter.validate_request(request)` —
   platform-specific rejection (e.g. an unsupported Amazon marketplace, a bad
   Alibaba currency code). Failures return `400`.
3. Mint a job id via `app.core.identifiers` (UUIDv7, platform-coded prefix,
   e.g. `amz_job_019a…`).
4. Write a `jobs` document with status `pending` → `queued` (via
   `JobRepository`, backed by MongoDB or a local-file fallback if
   `use_mongodb=False`).
5. Dispatch the job (see below) and return **`202 Accepted`** immediately
   with `{job_id, status: queued, platform, created_at}` — the caller never
   blocks on the scrape itself.

### 4.2 Dispatch: inline vs. Celery

`settings.job_executor` is the single switch:

- **`inline`** — the job runs in the API process itself. On Windows this is
  a dedicated daemon thread running its own `ProactorEventLoop` (Windows'
  default `SelectorEventLoop` can't spawn Playwright's Chrome subprocess);
  on other platforms it's an `asyncio.Task` on the main loop, tracked so a
  graceful shutdown can drain in-flight jobs for up to
  `settings.shutdown_drain_seconds` before giving up on them.
- **`celery`** (the default) — `run_scrape_job.delay(job_id)` enqueues onto
  Redis; a separately-run Celery worker process picks it up and calls
  `asyncio.run(Orchestrator().run_job(job_id))`. Requires a worker process
  (`celery -A app.workers.celery_app worker`) — without one, jobs stay
  `queued` forever.

Either path converges on `Orchestrator.run_job()`.

### 4.3 Running a job (`app/orchestrator/engine.py`)

1. Mark the job `running`.
2. Loop up to `1 + settings.job_auto_retry_max` attempts, checking for a
   cooperative cancellation request before each attempt.
3. Each attempt (`_run_job_once`):
   - Re-validates the stored request, resolves the adapter + options.
   - Resolves per-job storage overrides (Mongo/CSV/JSON) vs. service
     defaults.
   - Opens an `IncrementalStore` if the adapter opts into
     `supports_incremental` (today: Amazon only) — this streams
     product-by-product writes as the scrape progresses, rather than
     waiting for the whole job, and keeps a crash-safe `.partial.jsonl`.
   - Acquires a **per-platform lock** (in-process `asyncio.Lock` for inline
     mode, a Redis-backed distributed lock for Celery mode) so two jobs
     never drive the same platform's persistent Chrome profile at once.
   - Calls `adapter.scrape(request, options, run_id=job_id)` — the actual
     Playwright browser automation (see §6).
   - Dedupes raw scraped products (`result_aggregator.dedupe_products`,
     keyed on each platform's own raw id field).
   - Converts raw dicts to `SocialMentionRecord`s (`adapter.to_records`, off
     the event loop via a thread).
   - Assigns tenant/project identity and calendar-quarter report-scope ids
     (`_assign_identity` — reuses an existing record id if the same
     `source_item_id` was seen before, so re-scrapes update instead of
     duplicating).
   - Runs the **processing pipeline** (§5).
   - Writes to **storage** (§7): MongoDB (`records` + the split
     products/retailers/reviews/social collections) and/or local
     JSON/Excel/CSV export.
   - Computes a quality summary (counts of accepted/rejected/irrelevant/
     unique/duplicate records).
   - Runs `review_sentiment_sync` to populate `report_review_sentiments`
     immediately (so reports don't need to wait for a later pass).
   - Marks the job `completed` with `products_scraped`, `records_written`,
     `exports`, and a detailed `execution_meta` (performance stats,
     warnings, storage mode used).

**Retry and error handling**: any exception is caught by the retry loop.
`_is_non_retryable()` checks the error text for known permanent markers
(rate-limit cooldowns, "run again after", etc.) — a match, or exhausted
attempts, marks the job `failed` immediately; otherwise it backs off
(`job_auto_retry_backoff_seconds * 2^(attempt-1)`) and retries. A
cancellation request short-circuits straight to `cancelled`. All
status-writes themselves retry up to 5× with backoff and never raise, so a
transient DB blip can't crash a job or leave it stuck at `running`.

### 4.4 Job status lifecycle

```
pending → queued → running → completed
                           ↘ failed
                           ↘ cancelled
```

- `pending`/`queued` — set at creation.
- `running` — set at the start of each attempt (re-set with updated
  `execution_meta.auto_retry` info on each retry).
- `completed` — only on a fully successful run.
- `failed` — retries exhausted, or a non-retryable error.
- `cancelled` — cancellation requested before start, or observed at a safe
  checkpoint mid-run.

`GET /api/v1/jobs/{job_id}` polls status; `POST /api/v1/jobs/{job_id}/cancel`
requests cancellation (immediate if not yet running, cooperative if
running).

---

## 5. Processing pipeline

Runs on every batch of records between scraping and storage
(`app/processing/`), in this order:

1. **Deduplication** (`deduplicator.py`) — content-hash based: the first
   record with a given `deduplication.content_hash` is canonical
   (`duplicate_status="unique"`); later records sharing that hash are
   marked `"duplicate"` with a pointer to the canonical record. Records
   with no hash are always treated as unique.
2. **Validation** (`validator.py`) — per record: four hard-required fields
   (`_id`, `tenant.tenant_id`, `source.platform`, `source.source_item_id`)
   missing → `quality.status="rejected"`. A platform-dependent set of
   *optional* fields is also checked, purely to populate
   `quality.missing_optional_fields` (informational only). A relevance
   check (listings need text-or-products; mentions need non-empty text)
   sets `"irrelevant"` on failure; otherwise `"accepted"`.
3. **Quality summary** (`quality_checker.py`) — a tally
   (total/accepted/rejected/irrelevant/unique/duplicate) attached to the
   job.
4. **Collection split** (`collection_splitter.py`, used inside
   `CollectionsRepository`) — routes each record into `products` /
   `retailers` / `reviews` (e-commerce), or `social_users` (+
   `youtube_videos`/`youtube_comments` for YouTube only). Instagram/Twitter
   post+comment content does **not** currently reach a dedicated per-item
   collection this way — only the social-user profile doc does; the full
   post/comment content lives in the `records` collection and is exposed to
   reporting via the scrape-time `review_sentiment_sync` pass instead.

Language detection (`language.py`) is a separate, cached utility (LRU cache
of 100k entries, with a small process pool for batches ≥300 texts) used
elsewhere in the pipeline rather than a pipeline stage itself.

---

## 6. Platform scrapers

Every platform implements the same `PlatformAdapter` contract
(`app/platforms/base.py`): `config_schema()`, `validate_options()`,
`validate_request()` (optional), `async scrape(...) -> ScrapeResult`, and
`to_records(...) -> list[SocialMentionRecord]`. `app/platforms/registry.py`
is a flat, import-time-built dict mapping platform name → adapter instance;
`GET /api/v1/platforms` lists what's registered, and
`GET /api/v1/platforms/{platform}/config-schema` returns that platform's
options schema.

| Platform | What it scrapes | Auth model |
|---|---|---|
| **Alibaba** | B2B product listings + both product reviews and supplier (store) feedback | None required; optional persistent profile helps with CAPTCHA continuity |
| **Amazon** | Product listings + reviews across 5 English storefronts (`.in`, `.com`, `.co.uk`, `.ca`, `.com.au`) | Optional manual sign-in in a persistent Chrome profile (unlocks full review pages; works unauthenticated with reduced coverage) |
| **Flipkart** | Product listings + reviews (up to 4 sort orders merged when `collect_all_reviews`) | None required |
| **Samsung** | Samsung.com product listings + Bazaarvoice-sourced reviews | None required |
| **Best Buy** | Product listings + reviews | None required (currently blocked by an external Akamai bot-block on product-detail pages — known, not a code defect) |
| **Walmart** | Product listings + reviews | None required (currently blocked by an external IP-reputation block at the search-page level — known, not a code defect) |
| **YouTube** | Videos + comments/replies | Dual-mode: official Data API (`youtube_api_key`) when configured, else a no-login Playwright DOM-scraping fallback |
| **Instagram** | Posts + comments + author profile | Required: username/password, a session cookie (`INSTAGRAM_SESSIONID`), or a pre-authenticated persistent profile |
| **Twitter/X** | Search-matched original posts + their replies + author/commenter profiles | Required: persistent authenticated Chrome profile (`python -m app.platforms.twitter.auth`), session cookies (`TWITTER_AUTH_TOKEN`/`TWITTER_CT0`), or dummy-account credentials (falls back to a manual sign-in hand-off if X's anti-automation detection blocks a scripted login) |

Platform-specific operational detail worth knowing (see `README.md` for the
full per-platform notes on Twitter/Amazon/Alibaba/Flipkart):

- **Amazon**: review listings are exhaustively collected by partitioning
  across star rating, sort order, format, and mined keywords when
  `collect_all_reviews` is set; a shared request budget (not just a
  concurrency count) governs how fast Amazon is hit, with its own cooldown
  file to back off after a rate-limit hit.
- **Alibaba**: distinguishes customer product reviews from supplier (store)
  feedback via `review_type`, both collected to their last page by default.
- **Flipkart**: merges all 4 review sort orders when `collect_all_reviews`
  is set, de-duplicating across them; retries a known login-redirect
  failure mode with backoff.
- **Twitter/X**: applies an explainable product-relevance score (default
  minimum `0.75`) to search results before accepting a post as a record —
  relevance is deterministic text/context matching, not an external AI
  classifier. Each accepted post becomes one record; its replies are stored
  only inside that record's `reviews` list, capped at 200 per post.

### Shared scraping infrastructure

- **Browser launch** (`browser_launch.py`) — normal Playwright launch, with
  an automatic fallback to a directly-spawned Chrome process over CDP if
  Playwright's own launcher fails for environment reasons.
- **Persistent profiles** (`session_manager.py` + per-platform
  `*_profile_dir` settings) — platforms requiring login reuse a
  warmed-up, already-authenticated Chrome user-data directory instead of
  signing in on every run.
- **Anti-bot/CAPTCHA handling** — two composable layers:
  - `access_challenge.py` classifies page text/status into `CAPTCHA` /
    `RATE_LIMITED` / `ACCESS_DENIED` / `NORMAL`.
  - `challenge_resolution.py` decides what to do about it: a CAPTCHA in
    headless mode is reported as `VERIFICATION_REQUIRED` immediately
    (never blindly retried); in headed mode it waits for a human to clear
    it; rate-limit/access-denied responses get bounded, jittered
    exponential backoff before giving up permanently.
- **US proxy routing** (`net_routing.py`) — platforms requiring a US exit
  IP (Walmart, Best Buy) route through a configured US proxy, with IP/
  country validation and retry-with-backoff before a route is abandoned.
- **Rate limiting** (`perf.py`) — a shared `RateLimiter` with randomized
  inter-request delays and a "slow down" escape hatch a platform can
  trigger after being throttled.
- **Cross-platform helpers** (`common.py`) — country-name normalization,
  date parsing, cross-platform "same model" grouping keys for price
  comparisons (never used to merge records), the shared
  model-relevance/accessory-exclusion filter, coupon/exchange-adjusted
  price calculation, and confidence-scored review-to-variant matching.

---

## 7. Data model & storage

### Identifiers

- All ids use **UUIDv7** with platform-coded prefixes
  (`app/core/identifiers.py`): e.g. `_id = ali_mnt_019a…`.
- Re-scraping the same review/post reuses its existing id (deduped by
  `platform` + `source.source_item_id`), so repeated runs update records
  instead of duplicating them.
- `tenant.tenant_id` / `tenant.project_id` are platform-independent,
  provisioned once (via `ProvisioningRepository`) and reused across every
  run; if unresolvable, the job errors rather than using a placeholder.
- `tenant.report_scope_ids` are calendar-quarter scope tags (e.g.
  `TND_Q2_FY27`) derived from the review's date, used to scope later
  reporting.

### MongoDB connection model (`app/storage/database.py`)

One Motor client **per live asyncio event loop**, keyed by the loop object
itself (because Celery can run tasks on different event loops over a
process's lifetime, and a Motor client is bound to whichever loop created
it). Atlas (`mongodb+srv://`) connections auto-supply a CA bundle for
Windows TLS. A one-time `event=mongo_connect host=... db=...` log line on
first connect makes a misconfigured database name visible in logs.

### Collections

| Collection | Written by | Contents |
|---|---|---|
| `jobs` | `JobRepository` | One doc per scrape job: status lifecycle, request, result metadata |
| `records` | `RecordRepository` | The full normalized `SocialMentionRecord` for every scraped item |
| `products` | `CollectionsRepository` | One doc per product, upserted across runs |
| `retailers` | `CollectionsRepository` | One doc per retailer/seller |
| `reviews` | `CollectionsRepository` | One doc per e-commerce review |
| `youtube_videos` / `youtube_comments` | `CollectionsRepository` | YouTube-specific per-item docs |
| `social_users` | `CollectionsRepository` | Social-platform author/profile docs |
| `provisioning` | `ProvisioningRepository` | The single tenant/project id pair |
| `report_review_sentiments` | `ReviewSentimentRepository` | Sentiment/aspects/complaints per review or post/comment, written both at scrape time and at report time |
| `report_summaries`, `report_insights`, `report_artifacts`, `reports` | Reporting repositories | See §8 |

### Local-only mode

If `settings.use_mongodb=False`, job documents and tenant/project
provisioning fall back to atomic file-backed storage
(`app/storage/local_state.py`) under `settings.jobs_dir`, so the API and
workers remain fully functional without MongoDB — only local JSON/Excel/CSV
export is produced (`app/storage/local_storage.py`).

### Incremental storage and resume

Opt-in per adapter (`supports_incremental`; today: Amazon only). Each
product is bulk-upserted as soon as it finishes scraping, in background
batches, with a crash-safe `.partial.jsonl` kept alongside the export until
the job completes cleanly. A re-run skips a product already present in
`products` and updated within `resume_completed_within_hours` (default
24h); an interrupted product is simply re-scraped, and reviews upsert on
their unique key so retries never duplicate data.

---

## 8. Reporting & analytics subsystem

Generates PDF/Excel analytics reports — with LLM-written narrative
sections when an LLM provider is configured, and a deterministic
metrics-only narrator when it isn't.

### 8.1 Flow: report request → artifacts

1. **Summary** — `POST /reports/summaries` (or implicitly, as part of
   report creation) builds a `ReportSummary` from a filter set
   (tenant/project/platform/brand/category/date-range). It's reused
   (`settings.report_reuse_summaries`) if an identical filter+data
   snapshot was already computed, via a hash key.
2. **Data fetch + classification** (`ReportDataService`) — reads the
   `reviews` collection, joins brand/category from `products`, classifies
   sentiment and extracts aspects/complaints (lexicon-based), and upserts
   into `report_review_sentiments`.
3. **Analytics** (`ReportSummaryService`) — runs all 7 analytics modules in
   pure Python (never via the LLM) and persists one `ReportSummary` doc.
4. **Report creation** — `POST /reports` returns **`202`** immediately with
   `status=PENDING`, and dispatches the actual generation either as an
   in-process `asyncio.Task` (inline executor) or a Celery task
   (`reporting.run_report`). Every stage checkpoints its own status onto
   the `reports` doc, so a Celery retry resumes rather than redoing
   finished work.
5. **Insight generation** (`InsightService`) — for each report section,
   tries the configured LLM provider chain; any failure or a
   schema-validation rejection falls through to the deterministic narrator.
   Every output is validated (`response_validator`) against the section's
   Pydantic schema and checked that every cited metric/evidence id actually
   exists in the summary — unsupported claims are kept but flagged, never
   silently fabricated.
6. **Artifact generation** — a chart generator (Matplotlib) feeds a PDF
   generator (ReportLab) and an Excel generator (openpyxl), both offloaded
   to a thread. Only file metadata (path/size/type) is stored in Mongo —
   binaries live on disk and are streamed back via the download endpoints.
7. Final status: `COMPLETED`, `PARTIALLY_COMPLETED` (one artifact format
   failed), or `FAILED` (e.g. zero reviews matched the filters).

### 8.2 Analytics modules (`app/reporting/analytics/`)

| Module | Computes |
|---|---|
| `kpi_calculator` | Data coverage, data quality, overall sentiment summary (net sentiment, average rating) |
| `brand_analytics` | Per-brand mention volume, share-of-voice, net sentiment, top themes |
| `competitor_analytics` | Cross-brand comparisons (share-of-voice vs. sentiment leader/laggard) |
| `complaint_analytics` | Negative/mixed review complaint-category breakdown |
| `risk_detection` | Themes that are simultaneously growing, majority-negative, and above a minimum volume |
| `sentiment_analytics` | Per-platform and per-product (top 25) sentiment/rating breakdowns |
| `topic_analytics` | Per-theme mention counts and sentiment distribution |
| `trend_analytics` | Monthly/quarterly volume and sentiment trends with MoM/QoQ growth |

### 8.3 LLM provider architecture

`settings.llm_provider` selects among `fallback | ollama | gemini |
openrouter`. **`"fallback"` means no LLM at all** — the deterministic
narrator composes every section's text purely from already-computed
metrics, so a report is always produced even with zero LLM configured, and
nothing is invented. When a real provider is configured, OpenRouter is
automatically appended as a secondary fallback (if an API key is set and
it isn't already primary) before falling through to the deterministic
narrator — one automatic cross-vendor retry. Prompts
(`app/reporting/prompts/*.txt`) are combined with a shared set of
non-negotiable analyst rules (context is the only source of truth, never
invent numbers, state sample-size caveats) and the target output schema,
asking the LLM for structured JSON that's then independently validated.

### 8.4 Reporting API (`app/reporting/api/routes.py`, prefix `/reports`)

| Method | Path | Purpose |
|---|---|---|
| POST | `/summaries` | Create or reuse a summary from filters |
| GET | `/summaries/{id}` | Fetch a stored summary |
| GET | `/config-schema` | Enumerate valid summary/report types, sections, formats, LLM providers |
| POST | `` | Create + dispatch a report (202) |
| GET | `` | List reports |
| GET | `/{id}` | Get one report's status |
| GET | `/{id}/insights` | List generated insights |
| GET | `/{id}/metrics` | Full metric breakdown behind a report |
| POST | `/{id}/regenerate` | Reset and redispatch a report |
| GET | `/{id}/download/pdf` | Stream the PDF artifact |
| GET | `/{id}/download/excel` | Stream the Excel artifact |

---

## 9. Operations: backup, restore, and reliability

MongoDB is self-hosted (Docker Compose, `mongo:7.0`) with a full backup
system, live and scheduled via Celery Beat:

- **Daily backup** (`ops.run_scheduled_backup`) — runs `mongodump` inside
  the Mongo container, then **verifies** the result three ways: a gzip
  integrity check, a `mongorestore --dryRun`, and a full scratch-database
  restore with a per-collection document-count comparison against the
  source — reported as `success`, `verify_failed`, or `failed`, never just
  "exit code 0".
- **Daily retention cleanup** (`ops.run_retention_cleanup`) — prunes old
  verified backups per a daily/weekly/monthly retention policy.
- **Disk monitoring** (`ops.check_disk_usage`, every 30 min) — warns when
  disk usage crosses a configured threshold.
- All runs are mutually excluded by a Redis-backed lock (backup and
  restore can never run concurrently) and logged to an ops-runs
  collection.
- **On-demand admin tools** (`python -m app.tools.X`): `run_backup`,
  `run_restore` (defaults to a scratch database; overwriting the live
  database requires explicit `--overwrite-live --confirm` and runs a
  safety backup first), `db_inventory` (read-only count/index audit for
  any given Mongo URI), `export_db_to_excel` (dump everything to one
  workbook), `audit_generated_review_ids` (find reviews using an older,
  weaker generated-id scheme).

---

## 10. Deployment

`docker-compose.yml` defines two services:

- **`mongo`** — pinned `mongo:7.0`, bind-mounted data directory, auth
  enabled, bound to `0.0.0.0:<configured port>` (a deliberate, documented
  choice to skip a VPN layer — auth-compensated, port moved off the
  default to dodge opportunistic scanning), healthchecked, resource-capped.
- **`redis`** — `redis:7-alpine`, bound to `127.0.0.1` only, append-only
  persistence.

Running the app:

```bash
docker compose up -d                    # Redis + MongoDB
uvicorn app.main:app --reload           # API
celery -A app.workers.celery_app worker --loglevel=info   # scrape/report jobs
celery -A app.workers.celery_app beat                      # scheduled backups/retention/disk checks
```

For quick local testing without Celery/Redis at all, set
`job_executor=inline` — jobs then run in-process via asyncio.

---

## 11. Known operational notes

- **Best Buy** and **Walmart** are currently blocked by external anti-bot
  measures (an Akamai block on Best Buy product pages; an IP-reputation
  block on Walmart's search page) — confirmed not to be code defects, just
  the current network environment lacking a genuine US residential IP.
- **Instagram/Twitter post and comment content** doesn't yet reach a
  dedicated per-item Mongo collection the way e-commerce reviews or
  YouTube videos/comments do — it's addressed for reporting purposes via
  the scrape-time sentiment sync, but a future per-post/comment collection
  is a tracked architectural improvement (see
  `docs/SOCIAL_PLATFORM_AUDIT_2026-12-15.md`).
- Two full read-only code audits (social platforms and e-commerce
  platforms) with prioritized findings and a tracking spreadsheet exist
  under `docs/` for anyone picking up fix work.
