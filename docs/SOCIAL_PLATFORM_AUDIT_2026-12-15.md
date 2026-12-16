# Social Media Platform Scraper Audit — 2026-12-15

Read-only audit of Instagram, Twitter/X, and YouTube scrapers plus the shared
infrastructure they depend on (orchestrator/job management, storage/DB layer,
networking/proxy/browser-launch). No code was changed as part of this audit.
Six focused passes were run in parallel; findings below are deduplicated and
ranked by severity across all of them.

**Nothing in this document has been implemented. Fixes start only after
explicit approval.**

---

## Cross-cutting themes (read this first)

1. **Social platforms are structurally second-class citizens in the storage
   layer.** Instagram and Twitter posts/comments never reach a dedicated,
   queryable collection the way e-commerce reviews or YouTube videos/comments
   do — they only exist nested inside each job's `records` documents. This is
   the single biggest architectural gap and is what made this session's
   `report_review_sentiments` gap possible in the first place; it will keep
   causing "why isn't X queryable/reportable" surprises until addressed.
2. **A recurring merge-artifact pattern.** Three separate, independently
   confirmed instances of leftover/duplicated code from the Twitter-platform
   merge were found this session: the Excel-export bug (already fixed), the
   stale login selector (already fixed), and now duplicate
   `SOCIAL_PLATFORMS`/`is_social_platform`/`to_mongo` blocks in
   `app/schemas/record.py`. This strongly suggests the merge commit needs a
   full diff review, not just one-off spot fixes.
3. **Rate-limit/delay configuration is inconsistently honored.** Instagram's
   fine-grained delay settings don't govern its highest-volume request path;
   Twitter's equivalent settings are defined but never read anywhere —
   pacing is hardcoded literals instead. Operators tuning these knobs today
   are tuning nothing.
4. **This session's own new code has real bugs**, found by the audit along
   with everything else: `app/reporting/services/review_sentiment_sync.py`
   has a non-deterministic fallback ID (causes duplicate rows to accumulate
   across re-scrapes instead of updating cleanly), blocks the event loop with
   CPU-bound classification, lets one malformed record discard an entire
   batch, and recomputes sentiment with the generic classifier instead of
   each platform's own (YouTube has a richer emoji/slang/Telugu/Hindi-aware
   classifier it should reuse instead of disagreeing with it).

---

## CRITICAL

| # | Area | Finding |
|---|------|---------|
| C1 | Instagram | `engine.py` fires an untracked `asyncio.ensure_future` task per HTTP response for the page's lifetime; comments are attributed via a single mutable `self._current` field. A response for post A's comments arriving after `_current` has moved to post B gets silently appended to the wrong post's `comments`. Real data-corruption path under ordinary network latency, not theoretical. |
| C2 | YouTube | Comments are embedded unbounded inside the single video document (`mapper.py`, `_nested_reviews`). `max_comments_per_video` defaults to unlimited and `include_replies` has no exposed cap. A popular video can produce a document exceeding MongoDB's 16MB limit, silently failing the write and discarding that video's data entirely — for exactly the highest-engagement videos most worth scraping. |
| C3 | YouTube | The `youtube_comments` collection (and its unique index) is permanently dead code — `split_records()` only creates one when `source_type == "youtube_comment"`, but the YouTube mapper never produces that source type; comments are always nested in the video record instead. Anything built later assuming per-comment Mongo documents gets zero rows with no error. |
| C4 | Orchestrator | `platform_locks.py` uses one `asyncio.Lock` per platform to serialize jobs sharing a persistent Chrome profile — but on Windows, `job_manager.py`'s inline dispatch spawns a **new OS thread with its own `ProactorEventLoop` for every job**. An `asyncio.Lock` is bound to whichever loop first awaits it, so a second concurrent job for the same platform (different thread/loop) either errors or fails to serialize at all. This defeats the exact guarantee the lock exists for — two concurrent Instagram/Twitter/YouTube jobs can race the same persistent browser profile. |
| C5 | Storage | Instagram/Twitter content never reaches any per-item collection at all (not even the pattern YouTube gets). `split_records()`'s `is_social_platform` branch only builds a social-user doc and (for YouTube only) video/comment docs, then `continue`s past all product/review handling. Confirmed consequence already hit this session: the reporting pipeline only reads the `reviews` collection, so Instagram/Twitter content was invisible to it until a bespoke sync was added this session. |
| C6 | Storage | Twitter's `to_mongo()` routes through a **fixed template** (`STANDARD_SOCIAL_RECORD` / `_project()`) that silently drops any field not explicitly listed — no warning, no log. The template's `content` and embedded-review blocks have no `sentiment`/`language` keys, so if Twitter's mapper ever sets those the way Instagram's does, they vanish with zero indication. Silent schema drift between platforms nominally sharing one record type. |

## HIGH

| # | Area | Finding |
|---|------|---------|
| H1 | Instagram | Configured `instagram_min_delay_seconds`/`max_delay_seconds` govern pacing between posts/scrolls, but the highest-volume loops (comment/reply pagination) use hardcoded `asyncio.sleep(random.uniform(...))` instead — the one knob meant to reduce rate-limit/checkpoint risk doesn't touch the part of the run most likely to trigger it. |
| H2 | Instagram | No wall-clock cap on comment pagination — only a 10,000-page count guard, which at realistic per-page latency is hours for one viral post. No elapsed-time budget exists at the engine level. |
| H3 | Twitter | `remove_duplicates` option is dead code — dedup happens unconditionally via a `seen_ids` set regardless of this flag's value, the opposite of its documented behavior ("Deduplicate repeated search cards by tweet ID" implies it's a real toggle). |
| H4 | Twitter | Commenter-profile enrichment is capped at 20 visits **for the entire job**, globally, not per-post. Past the cap, `author_location` is silently left unset for every subsequent commenter with no warning in `warnings`/`run_meta` — looks like "unavailable" rather than "we stopped collecting it." |
| H5 | Twitter | HTTP 403 is handled identically whether it means "tweet deleted/protected" or "the authenticated session/account itself was blocked." A suspended dummy account or IP-level block produces a pile of per-post "unavailable" warnings instead of one clear early failure. |
| H6 | YouTube | API-mode comment fetching only catches `YouTubeAPIError`; any other exception (e.g. malformed payload) propagates uncaught and discards every video already collected in that run. The Playwright fallback path is already resilient to this; the API path is not. |
| H7 | YouTube | Reply-expansion limits (`max_reply_threads`, `max_replies_per_thread`) exist in the engine but aren't exposed on `YouTubeOptions` or threaded through the adapter — no operational safety valve short of disabling replies entirely. |
| H8 | YouTube | Both API-mode comment fetches and Playwright-mode video scraping are fully sequential (`for video in videos: await ...`) despite each call being independent — wall-clock time scales linearly with video count for no correctness reason. |
| H9 | Orchestrator | `review_sentiment_sync.py`'s fallback ID for comments without a native `review_id` is positional (`f"{record_id}:{len(rows)}"`), not content-hashed. Unstable across re-scrapes (API page-order changes, retries), so re-running a scrape mints different synthetic IDs for the same comment — `report_review_sentiments` accumulates duplicate orphaned rows over time instead of updating cleanly. |
| H10 | Orchestrator | CPU-bound sentiment/aspect/complaint classification (regex/lexicon, run once per post and once per embedded comment/reply — up to thousands of times for a 5000-comment Twitter job) runs synchronously on the event loop, unlike `export_records` a few lines below which is explicitly offloaded via `asyncio.to_thread` for the same reason. |
| H11 | Orchestrator | Every job dispatch on Windows spawns a new, unbounded, untracked `daemon=True` OS thread — no concurrency cap, no pool. A burst of job creations has no limit on simultaneous browser automations/memory, and daemon threads can be killed mid-write with no cleanup on process exit. |
| H12 | Networking | Only Instagram launches through `net_routing.open_routed_context()` (retry-with-backoff, bounded IP-validation, guaranteed cleanup). Twitter and YouTube call the lower-level proxy helpers directly and get only one launch attempt + one CDP fallback — inconsistent reliability across the three platforms for no architectural reason. |
| H13 | Networking | `twitter_min_delay_seconds`/`twitter_max_delay_seconds`/`twitter_max_retries` are defined in config and documented but never read anywhere in the Twitter platform code — confirmed via full-repo grep. Every Twitter pacing delay is a hardcoded literal instead. |
| H14 | Networking | `parse_proxy_url` never validates that an authenticated `socks5://user:pass@...` URL is actually usable — Chromium cannot do authenticated SOCKS5 (a known, already-documented limitation elsewhere in this codebase). A misconfigured value fails at browser-launch time with an opaque Chromium error instead of a clear upfront validation message. |
| H15 | Storage | `record_repository.py` and `collections_repository.py` both issue one unbounded `bulk_write` for an entire job's worth of documents, with no chunking — unlike `ReviewSentimentRepository.upsert_many`, which already batches at 500. A multi-post Twitter job (up to 5000 comments/post) could reach tens of thousands of ops in a single call. |

## MEDIUM

| # | Area | Finding |
|---|------|---------|
| M1 | Instagram | Owner-caption-vs-comment dedup heuristic (`username == owner` + first-80-chars match) can wrongly drop a genuine owner follow-up comment that happens to start identically to the caption. |
| M2 | Instagram | Comment/reply dedup falls back to `(username, text)` when `comment_id` is missing — two distinct comments with identical text from the same user (common: repeated emoji reactions) silently collapse into one. |
| M3 | Instagram | 404 (permanently gone) and 429/5xx (transient) are handled identically — same blind retry-after-sleep, wasting a request + delay on permanently-missing resources and not backing off harder on real rate-limiting. |
| M4 | Instagram | `sessionid` cookie login hardcodes a 180-day expiry regardless of the session's real server-side validity, producing a late "session_cookie_rejected" failure instead of failing fast with a useful cause. |
| M5 | Twitter | `_gql_tweets`/`_gql_users` dicts accumulate every GraphQL node ever observed (including irrelevant sidebar/recommendation data) with no cap for the engine instance's lifetime — a real memory-footprint risk for large jobs, not a leak. |
| M6 | Twitter | GraphQL response flushing is fire-and-forget per response with only a 5s wait before giving up (observed live this session as repeated `twitter_graphql_flush_timeout` log lines); no cap on in-flight tasks, no cancellation of stalled ones. |
| M7 | Twitter | This session's new manual-login wait (`_wait_for_manual_auth`) doesn't poll `cancel_requested(job_id)` — a cancelled job stuck waiting on manual login won't actually stop until the full timeout elapses, unlike the codebase's stated cooperative-cancellation design elsewhere. |
| M8 | Twitter | Zero automated test coverage for `auth.py`'s login/credential/cookie/manual-wait state machine, 429/5xx retry behavior, or pagination-stall detection — exactly the areas this session found live bugs in (stale selector, unrecognized OTP wording). |
| M9 | YouTube | This session's new `review_sentiment_sync.py` recomputes sentiment with the generic lexicon classifier for YouTube comments too, disagreeing with the richer emoji/slang/Telugu/Hindi-aware classifier (`youtube/sentiment.py`) already used to populate the record itself — same comment can show two different sentiment labels depending which collection is read. |
| M10 | YouTube | Per-call `urllib.request` (via thread pool) instead of a shared `httpx.AsyncClient` — no connection pooling/keep-alive despite the rest of the codebase already depending on `httpx`. |
| M11 | Orchestrator | `result_aggregator.dedupe_products` only recognizes e-commerce raw-model field names (`product_id`/`item_id`) — it's a silent no-op for all three social platforms, which get no orchestrator-level dedup backstop beyond their own platform-specific logic. |
| M12 | Orchestrator | A single `try/except` wraps three independently-fallible writes (`records.upsert_many`, `_save_collections`, the new `_sync_review_sentiments`) under one `mongodb_write_failed` label — currently harmless since the latter two already swallow their own exceptions, but a latent trap if either is later changed to propagate. |
| M13 | Orchestrator | `review_sentiment_sync.py` catches exceptions only around the whole batch — one record with an unexpected shape (e.g. `entities` not a dict) raises uncaught inside the per-record helper and discards sentiment rows for every record in that job's batch, not just the offending one. |
| M14 | Orchestrator | Needs follow-up verification: `IncrementalStore._model_key` keys resume state on `product_id` (e-commerce shape) — if any social adapter opts into `supports_incremental`, posts without that field would collide under a literal `"None"` key. Not confirmed whether any social adapter currently opts in. |
| M15 | Networking | Retry budgets across layers (per-route launch retries × route count × IP-validation retries, then the orchestrator's own job-level retry) aren't coordinated — a persistently-failing proxy can make a single job take many minutes before finally failing. |
| M16 | Networking | `validate_context_country` treats "the IP-check service itself is down" identically to "the proxy delivered the wrong country" — after retries are exhausted, a third-party health-check outage looks indistinguishable in logs from a real bad proxy, and can abandon every US route for the wrong reason. |
| M17 | Storage | `BulkWriteError` handling logs only an error count and the first error message — the actual failing document IDs are discarded, making a production partial failure (e.g. a duplicate-key race) undiagnosable from logs alone. |
| M18 | Storage | Confirmed duplicate/dead code in `app/schemas/record.py` from the Twitter merge: `SOCIAL_PLATFORMS`/`SOCIAL_ONLY_FIELDS`/`is_social_platform` defined twice verbatim, `to_mongo()`'s Twitter branch duplicated (second copy permanently unreachable), `__all__` entries duplicated. Same pattern as the two bugs already found and fixed this session — signals the whole merge commit warrants a dedicated diff review. |

## LOW

| # | Area | Finding |
|---|------|---------|
| L1 | Instagram | Account username logged in plaintext at INFO level (`event=login_attempt user=...`) — not a secret, but an identifier worth masking if logs are broadly retained/shared. |
| L2 | Instagram | No explicit ceiling on in-memory candidate/profile accumulation tying it to `max_posts` — bounded in practice but not by design. |
| L3 | Instagram | Active anti-detection/stealth script (`navigator.webdriver` override, faked `window.chrome`) — operational risk note only, consistent with the detection-arms-race risk already surfaced this session for Twitter/BestBuy; no official-API fallback configured if Instagram tightens detection. |
| L4 | Twitter | No explicit cap on reply-chain parent-walk length (`_belongs_to_conversation`), unlike a sibling function in `mapper.py` that already has one for consistency. |
| L5 | Twitter | Video URL resolution relies on an undocumented, reverse-engineered token algorithm against a third-party CDN endpoint outside the authenticated GraphQL flow otherwise used exclusively — a single fragile point X could break without warning. |
| L6 | YouTube | DOM-fallback comment-scroll loop may stop early (stagnation threshold of 2) on slow-loading pages; fallback path only, limited impact. |
| L7 | YouTube | Relative-date parsing approximates months/years as fixed day counts (30/365) — can misplace a video by several days relative to a requested date-range boundary. |
| L8 | Orchestrator | Unlinked social posts get a synthetic `product_id` (the post's own ID) in `review_sentiment_sync.py` — pollutes any future per-product aggregation view with pseudo-products. |
| L9 | Networking | `NetworkRoute.US_VPN` is implemented identically to `US_PROXY` (just another proxy URL) with no doc/comment saying so — naming could mislead a future maintainer into assuming real system-level VPN behavior. |
| L10 | Networking | No redaction helper for exception text before logging — no active proxy-credential leak found, but no defense-in-depth either if a future Playwright version ever embeds the proxy string in an error message. |
| L11 | Storage | `$push`+`$slice` on `source_record_ids` can hold transient duplicate IDs before the cap trims them — cosmetic only, audit-trail field. |
| L12 | Storage | Generated-review-id hash (for platforms without native review IDs) has a theoretical collision surface — currently moot since social platforms never reach this code path (see C5), but would apply to any future platform in the same situation. |

---

## Suggested prioritization for a fix pass (pending your approval)

1. **This session's own new-code bugs** (H9, H10, H13-related M9, M13) — small, contained, no cross-team risk, directly caused by work done today.
2. **The three merge-artifact cleanups** (two already fixed; M18 remaining) — mechanical, low-risk, high-value.
3. **C1 (Instagram race), C4 (Windows lock), C6 (Twitter template drop)** — correctness bugs with concrete data-loss/corruption potential.
4. **C2/C3 (YouTube comment storage) and C5 (social reviews routing)** — larger architectural changes; worth discussing design direction (new collections vs. different read path) before implementation.
5. Everything else, roughly in the HIGH → MEDIUM → LOW order above.

No implementation will start until you've reviewed this and told me which items (all, or a subset) to proceed with.
