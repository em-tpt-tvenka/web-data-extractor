# E-Commerce Platform Scraper Audit — 2026-12-15

Read-only audit of all six e-commerce scrapers (Alibaba, Amazon, Flipkart,
Samsung, Best Buy, Walmart). The shared orchestrator/storage/networking layer
was already covered by the social-platform audit
(`docs/SOCIAL_PLATFORM_AUDIT_2026-12-15.md`) and was not re-audited in depth
here — each pass focused on how that platform's own code uses the shared
layer. Six focused passes were run in parallel; findings below are organized
by platform and ranked by severity. No code was changed as part of this
audit.

**Nothing in this document has been implemented. Fixes start only after
explicit approval.**

Two already-diagnosed external anti-bot blocks (Best Buy's Akamai block on
product-detail pages, Walmart's IP-reputation block at the search-page level)
are **not** re-flagged below as new findings — both forks were told in
advance and instead audited how gracefully the code around those blocks
behaves.

---

## Cross-cutting themes (read this first)

1. **Weak/fallback review-dedup keys are the single most repeated bug class.**
   Nearly every platform falls back to a composite key of
   `(reviewer_name, rating, text_prefix, date)` or similar when no native
   review ID is available — and nearly every platform has the same failure
   mode: generic reviewer names ("Amazon Customer"), short/common review
   bodies, and relative/missing dates collide and one of two distinct reviews
   is silently dropped. Seen independently in Alibaba (#A-H2), Amazon
   (#AZ-H2), Flipkart (#F-C1), Best Buy (#B-H2, #B-M1), and Walmart (#W-M2).
   This is systemic, not platform-specific — worth a shared dedup-key
   strategy/utility rather than six independent fixes.
2. **Rate limiting is inconsistently real.** Alibaba's `review_concurrency`/
   `feedback_concurrency` settings don't actually parallelize anything (one
   global lock), and its highest-volume API loop has no throttle at all
   (#A-C1). Walmart's delays are hardcoded, not configurable (#W-L3). Amazon's
   per-product review collection has no wall-clock/request ceiling (#AZ-H1).
   Each platform reinvents pacing slightly differently with slightly
   different gaps.
3. **Anti-bot/block detection is sometimes conflated with ordinary failure.**
   Samsung's `BlockedError` is caught by the same generic handler as a normal
   per-product failure, so a blocked session keeps burning requests instead of
   aborting (#S-H1). Amazon's `BrowserClosedError` wording doesn't match the
   orchestrator's non-retryable-error markers, so a user's deliberate
   "close the browser to escape a CAPTCHA" action gets auto-retried anyway
   (#AZ-C1). Walmart's review-pagination path doesn't hand off to manual
   solving the way its search/product paths do (#W-H3).
4. **Unverified/fragile scraping paths exist quietly alongside tested ones.**
   Walmart's variant/manufacturer/delivery/warranty/seller-info parsing was
   written against third-party documentation, never confirmed against a live
   payload, and fails silently to empty values with no distinguishing signal
   (#W-H2) — compounded by a confirmed dead field (`variant_details` is read
   but never written, #W-H1), suggesting it was copied from Flipkart's mapper
   without being wired up for Walmart.
5. **Resource-leak and concurrency-race bugs recur in slightly different
   shapes.** Flipkart leaks an orphaned Chromium process in non-persistent-
   profile launch mode (#F-C2). Best Buy's per-product request-count stat
   races under concurrency (#B-H1). Amazon's cooldown file has no locking and
   can race under concurrent same-marketplace jobs (#AZ-H3).
6. **The same merge/dead-code pattern already found in the social-platform
   audit shows up here too.** Samsung's `collection_splitter.py` docstring
   still lists it under the wrong review-storage model (#S-H2) — same class
   of stale-reference bug as the already-found duplicate blocks in
   `record.py`. Flipkart has a fully dead `debug_dir` config field (#F-L1).

---

## CRITICAL

| # | Platform | Finding |
|---|----------|---------|
| A-C1 | Alibaba | `_collect_all_feedback` (`engine.py:744-781`) drives store-feedback pagination via `page.context.request.fetch(...)` directly, bypassing the shared `_throttle()` gate every other navigation path uses. Can fire up to 200 requests back-to-back with zero pacing — the single highest-request-volume path in the platform and the most likely trigger for an IP block/CAPTCHA storm. |
| AZ-C1 | Amazon | `BrowserClosedError("browser was closed")` (`engine.py:88-89,428-429,1046-1049`) doesn't match the orchestrator's `_NON_RETRYABLE_MARKERS` (`app/orchestrator/engine.py:36-44`), which only recognizes `"browser window was closed"`. When a user manually closes Chrome to escape a CAPTCHA/anti-bot situation — the documented recovery path — the job auto-retries anyway instead of respecting that deliberate stop. |
| AZ-C2 | Amazon | Rate-limit cooldown (`_cooldown_file()`, `engine.py:224-225`) is keyed only by `profile_dir`, which is shared across all Amazon marketplaces. A throttle hit on `amazon.in` writes a cooldown that then blocks an unrelated `amazon.com` run for up to `cooldown_minutes` (default 60), even though the marketplaces are independent sessions from Amazon's perspective. |
| F-C1 | Flipkart | Review dedup key (`parsing.py:492-495`, `review_key`) is `(reviewer_name, rating, title, text[:80], posted_relative, helpful_count)` — no real unique ID and no full-text hash. Flipkart reviews commonly have generic titles, short near-identical bodies, and relative dates, so two genuinely different reviews can collide and one is silently discarded, undercounting `reviews_extracted` with no visible error. |
| F-C2 | Flipkart | Browser-process leak in fresh (non-persistent-profile) launch mode (`engine.py:148-162,204-213`): `browser_ = await pw.chromium.launch(...)` is a local variable inside `_do_launch()`'s closure, never assigned to the outer `browser`. The `finally` block's `browser.close()` never fires in this mode — only `ctx.close()` runs, which does not close the parent `Browser` process. Every fresh-context job run leaks an orphaned Chromium process. |

## HIGH

| # | Platform | Finding |
|---|----------|---------|
| A-H1 | Alibaba | `review_concurrency`/`feedback_concurrency` are effectively illusory — `_throttle()` (`engine.py:483-490`) is one shared, process-wide `asyncio.Lock`, so raising these settings adds idle workers waiting on the same gate, not additional navigation throughput. |
| A-H2 | Alibaba | Fallback feedback dedup key (`_item_key`, `engine.py:260-265`) truncates sorted JSON to 200 chars when no native id exists — can both collide across distinct reviews and fail to match the same review re-served with shifted field order. |
| A-H3 | Alibaba | Supplier "Verified" status (`_detail_verification`, `engine.py:460-468`) is derived purely from the paid "Gold Plus Supplier" membership flag, not Alibaba's actual verification program — can mislabel suppliers and feed incorrectly into `verified_supplier_only` filtering. |
| AZ-H1 | Amazon | `_collect_review_pages` (`engine.py:630-778`) has no wall-clock or total-request cap per product — only a stall heuristic. A product with thousands of evenly-distributed reviews can monopolize shared rate limiters for an unpredictable duration. |
| AZ-H2 | Amazon | Fallback review dedup key (`review_key()`, `parsing.py:991-995`) is `(reviewer_name, rating, title, text[:80], posted_date)` — many reviewers share the generic display name "Amazon Customer", so distinct reviews with the same rating/date/opening text silently collapse via `merge_reviews`. |
| AZ-H3 | Amazon | Cooldown file read/write (`engine.py:227-250`) has no file lock or atomic write — concurrent jobs sharing a profile_dir can race, and a torn read is swallowed by a broad `except Exception: return None`, silently discarding the cooldown check. |
| F-H1 | Flipkart | `_load_search_page`/`_search` (`engine.py:230-298`) only retries on exception or an explicit `blocked` classification. A markup change causing a legitimate-looking empty result (`[]`, not blocked) halts pagination entirely with only an INFO log, indistinguishable from "no results exist." |
| F-H2 | Flipkart | Rating fallback regex (`_build_ratings`, `engine.py:604-611`) runs against the entire page's inner text, unscoped to a rating widget — can match an unrelated "X.Y ... N" pattern elsewhere on the page (EMI rate, spec value) as `average_rating`/`total_ratings`. |
| F-H3 | Flipkart | Review-media attachment (`attach_review_media`, `parsing.py:737-774`) matches cards to reviews via substring match on normalized reviewer name + snippet — can mis-assign photos/videos to the wrong reviewer, especially as matching degrades once reviews are claimed. |
| F-H4 | Flipkart | Resume-skip (`_already_completed`, `engine.py:107-120`) skips a product because *some* earlier run stored it, regardless of whether that run's price/keyword filters match the current run — mirrors the same tradeoff already known on Amazon. |
| S-H1 | Samsung | `_scrape_one` (`engine.py:184-204`) catches `BlockedError` with the same generic `except Exception` used for ordinary per-product failures, so once a session is genuinely blocked, the engine keeps iterating every remaining target through the same blocked session instead of aborting — wasted/compounding requests and a result that looks like "0 reviews found" rather than "blocked." |
| S-H2 | Samsung | `app/processing/collection_splitter.py`'s `_review_doc_from_record` docstring still lists Samsung among platforms using that storage model; Samsung's `mapper.build_records()` always returns an embedded-reviews listing record, so it's always routed through `_review_doc_from_embedded` instead — the cross-file reference is wrong and could mislead future work (including this audit's own originating instructions). |
| B-H1 | Best Buy | `requests_before = self.requests_sent` (`engine.py:310,317`) is captured before the concurrency semaphore gate, so under `product_concurrency > 1` a concurrently-running sibling product can mutate the shared counter between snapshot and completion — `scrape_stats.requests` gets misattributed across products. |
| B-H2 | Best Buy | Review dedup key mismatch between sources (`parsing.py:223-232`, `engine.py:529-538`): JSON-LD reviews may use a real `identifier`, but DOM-scraped reviews always have `review_id: None` and use the composite fallback — the same review read from both sources never matches, so `merge_reviews` keeps both as distinct entries, inflating counts. |
| W-H1 | Walmart | `variant_details` is read by `_aggregate_availability()`/`commercial()` (`mapper.py:145-153,167-176`) but never written anywhere — only `"variants"` is populated. The "partially_available" multi-variant status and real variant-price-range logic can never fire; looks fully implemented but silently no-ops on every run. |
| W-H2 | Walmart | Large portions of detail parsing (`parsing.py:274-463`: variants, manufacturer, delivery, warranty, seller info) are sourced from third-party scraper documentation, never confirmed against a live Walmart payload (acknowledged in comments, since the proxy was down during development) — all fail silently to `{}`/`None` with no distinguishing "path guessed wrong" signal. |
| W-H3 | Walmart | `_scrape_reviews` (`engine.py:319-320`) doesn't call `_wait_manual_solve` the way `_search`/`_scrape_product` do when blocked — it just `break`s. A CAPTCHA mid-review-pagination silently truncates remaining review pages, indistinguishable in logs from "no more reviews." |

## MEDIUM

| # | Platform | Finding |
|---|----------|---------|
| A-M1 | Alibaba | Reverse-engineered review/feedback API endpoints (`engine.py:163-333`) are paired with the zero-throttle issue in A-C1 — the combination is the platform's single largest anti-bot/ToS exposure. |
| A-M2 | Alibaba | Tab-detection scan uses unscoped `div`/`span`/`a` locators before a 300-element truncation (`engine.py:~1251-1268`) — `.all()` still enumerates the full DOM before the Python-side slice applies. |
| A-M3 | Alibaba | Tab-detection loop (`engine.py:1256-1268`) breaks on the first selector tier yielding any match across six tiers from `[role="tab"]` down to bare `div` — can silently lock onto the wrong "tabs" on markup drift with no warning logged. |
| AZ-M1 | Amazon | Full browser DOM scraping instead of Amazon's Product Advertising API is presumably an accepted tradeoff (PA-API lacks reviews) but is an implicit, undocumented risk and the source of most parsing fragility. |
| AZ-M2 | Amazon | `_SEARCH_BACKFILL_CAP` (`engine.py:1110-1113`) forces `page_limit = max(cfg.max_pages, 15)` — a caller requesting `max_pages=1` can still trigger up to 15 search page fetches with no visibility into the effective count. |
| AZ-M3 | Amazon | `star_count`/`keyword_count` (`engine.py:698-704`) rescan the entire `found` dict and recompile a regex on every call inside the keyword loop — compounds the unbounded iteration risk in AZ-H1. |
| AZ-M4 | Amazon | Variant detail pages intentionally skip re-scraping reviews, relying on free-text matching to the parent listing's reviews (`mapper.py:98-129`) — reviews that don't confidently match are silently marked "unknown" with no count surfaced in `review_summary`. |
| F-M1 | Flipkart | EMI-offers panel toggle (`_fill_emi_offers`, `engine.py:653-682`) has no guaranteed revert on a failed "view non-EMI offers" click — can leave the page in the toggled state for all subsequent live-DOM reads in `_scrape_product_page`. |
| F-M2 | Flipkart | Variant-crawl concurrency cap (`engine.py:501-514`) is checked only after a full `asyncio.gather` batch completes, so a wide frontier can overshoot `_VARIANT_MAX_TOTAL` within one batch before the cap is enforced. |
| F-M3 | Flipkart | `_passes_filters` is duplicated verbatim across `engine.py:380-397` and `adapter.py:104-124` (deliberate, per docstring) — still a divergence risk if one copy is edited without the other. |
| F-M4 | Flipkart | Price-range query params (`_search_url`, `engine.py:224-227`) use `int(min_price)`/`int(max_price)`, silently flooring fractional filter values and letting boundary products through or excluding them unexpectedly. |
| F-M5 | Flipkart | `_open_review_page` (`engine.py:898-915`) treats any exception identically to an in-flight login redirect, logging "redirected to login" even when the real cause (timeout, DNS blip) is unrelated — makes real-outage triage harder. |
| F-M6 | Flipkart | Text-based price fallback (`price_from_text`, `parsing.py:537-554`) takes the first qualifying number in a ±160-char scan window, not necessarily the one actually tied to the discount marker — reduced exposure since it's a fallback path only. |
| F-M7 | Flipkart | No job-level cap ties variant-crawl cost (`_VARIANT_MAX_TOTAL` = 24 extra navigations per product) to the overall scrape time/request budget — total page loads scale multiplicatively with `max_products` and no backoff. |
| S-M1 | Samsung | `_product_id()` (`parsing.py:~557`) falls back to the literal string `"UNKNOWN"` when all parsing fails — two different products hitting this path in the same run silently overwrite each other (Mongo `_id` keyed on `product_id`). |
| S-M2 | Samsung | No hard ceiling on sibling-variant fan-out (`_build_variant_details`/`_scrape_sibling_variant`) — concurrency is bounded but total SKU count isn't, unlike Bazaarvoice pagination's explicit 60-page ceiling elsewhere in the same engine. |
| S-M3 | Samsung | `_ProductContext.reviews()` (`mapper.py:369-393`) silently drops per-review mapping failures with a log warning only — unlike `reviews_outside_window`, dropped-review count isn't tracked/surfaced in `review_summary`, so true review volume can be under-reported invisibly. |
| B-M1 | Best Buy | Undated/textless reviews (common on Best Buy, acknowledged in its own `run_meta` notes) hash identically in the synthetic `source_item_id` fallback (`mapper.py:293-310`) — colliding anonymous reviews are silently dropped as duplicates. |
| B-M2 | Best Buy | `BestBuyOptions` (`options.py:1-13`) exposes no fields; `fetch_reviews=True` is hardcoded, and combined with the 150-click review-pagination safety cap, a caller cannot request a fast listing-only scrape. |
| B-M3 | Best Buy | Country-splash detection heuristic (`engine.py:443-454`) triggers on ordinary footer text containing "united states"+"canada"+"bestbuy" within 4000 chars — can false-positive on normal country-switcher footers, adding avoidable per-page latency. |
| W-M1 | Walmart | Marketplace seller detection (`mapper.py:112-115`) defaults to `retailer_id="RETAILER_WALMART"`/`"Walmart"` when both JSON and regex-text detection miss — genuine third-party marketplace listings can be silently misattributed as Walmart-direct with no low-confidence flag recorded. |
| W-M2 | Walmart | Review dedup fallback key `(reviewer_name, posted_date, text[:60])` (`engine.py:326`) — two distinct reviews from different users, same day, with similar short opening text (e.g. "Great product!") collide and one is silently dropped. |
| W-M3 | Walmart | `max_products <= 0` is implicitly treated as "unlimited" (`engine.py:139`), non-obvious from config and only indirectly bounded by `max_pages` — easy to misconfigure expecting literally zero products. |
| W-M4 | Walmart | Currency is hardcoded to `"USD"` (`engine.py:288`), never derived from the page — brittle if non-US Walmart domains/marketplaces are ever added, with no signal to catch a silent mismatch. |
| W-M5 | Walmart | `_next_data` (`engine.py:345-352`) returns `{}` with no log line when `script#__NEXT_DATA__` isn't found at all — indistinguishable from a genuinely empty-but-present payload, making "parsing failed" vs. "page had nothing" hard to tell apart from logs. |

## LOW

| # | Platform | Finding |
|---|----------|---------|
| A-L1 | Alibaba | `validate_request`'s currency check (`adapter.py:39-41`) accepts any 3-letter string as a valid ISO-4217 code — degrades gracefully downstream, but can silently disable price filtering for a mistyped currency. |
| AZ-L1 | Amazon | Review-page block (`ReviewPagesBlocked`, `engine.py:586-595`) writes the same full-session cooldown as a search/product throttle — more conservative than necessary, blocking all future scraping on a narrower signal. |
| AZ-L2 | Amazon | Brittle string/regex block/sign-in/not-found detection throughout `parsing.py` is already acknowledged in comments as fragile; compounds with AZ-H3/AZ-M1 but needs no new action beyond what's tracked. |
| F-L1 | Flipkart | `EngineConfig.debug_dir` (`engine.py:95`, passed from `adapter.py:100`) is threaded through but never read anywhere in `FlipkartEngine` — dead configuration. |
| F-L2 | Flipkart | `random_user_agent(UA)` is called independently up to three times across the launch closure and fallback path (`engine.py:157,162,167`) — a failed first attempt and its retry aren't guaranteed to use the same UA. |
| F-L3 | Flipkart | `_VARIANT_OPTION_CUT` regex is intentionally duplicated between `mapper.py:94` and `parsing.py:804` to avoid a circular import — still a maintenance-divergence risk. |
| F-L4 | Flipkart | Hardcoded confidence threshold `>= 0.999` (`mapper.py:156`) decides "verified" vs. "inferred" variant mapping with no named constant or explanatory comment. |
| F-L5 | Flipkart | `parse_spec_text` (`parsing.py:258-271`) breaks on the first line matching a stop-phrase (e.g. "trending", "about us") — a legitimate spec row containing such a phrase truncates the remaining spec block. |
| S-L1 | Samsung | `mapper._find()` (`mapper.py:71-76`) duplicates `parsing._flat_find()` (`parsing.py:964-969`) almost verbatim — should import and reuse instead. |
| S-L2 | Samsung | `SamsungOptions` (`options.py`) exposes only `category` — no per-job tuning for `variant_detail_concurrency`/`block_heavy_resources` etc., only global `.env` settings; consistent with other platforms, minor. |
| B-L1 | Best Buy | `/site/` discovery selector (`engine.py:33-56`) relies entirely on `extractSku()`'s regex not matching nav-chrome URLs as an implicit, unstated invariant rather than an explicit exclusion. |
| B-L2 | Best Buy | Exceptions logged without stack traces (`engine.py:325-327,586-587`) — only `str(exc)`, making it harder to distinguish parsing bugs from network/Akamai-style failures from logs alone. |
| B-L3 | Best Buy | No distinct log marker differentiates an Akamai-style network block from an ordinary timeout or dead URL in `_goto_retry` (`engine.py:685-694`) — doesn't need fixing to work around the block itself, just useful for triage. |
| W-L1 | Walmart | Broad `except Exception` in `_scrape_one` (`engine.py:162-164`) logs only the exception string, no stack trace. |
| W-L2 | Walmart | Search pagination (`engine.py:194-246`) has no `added == 0` early-break — a stuck/duplicate cursor page burns the full `max_pages` budget re-parsing already-seen items instead of detecting staleness. |
| W-L3 | Walmart | Rate-limiting delays are hardcoded (`engine.py:170,342`), not configurable like `review_sort`/`product_concurrency` — limits ops' ability to back off further under anti-bot pressure. |

---

## Suggested prioritization for a fix pass (pending your approval)

1. **The two confirmed resource-leak/race bugs with no design tradeoff
   attached** — Flipkart's orphaned-Chromium leak (F-C2) and Best Buy's
   request-count race (B-H1). Small, contained, unambiguous fixes.
2. **Block-vs-ordinary-failure conflation** (AZ-C1, S-H1, W-H3) — each is a
   clear behavior bug with an obvious fix (recognize the error / stop
   iterating / hand off to manual solve), independent of each other.
3. **The shared review-dedup-key weakness** (A-H2, AZ-H2, F-C1, B-H2, B-M1,
   W-M2) — worth deciding once whether to fix these six independently or
   build one shared, better dedup-key utility reused across platforms.
4. **Amazon's cooldown scoping** (AZ-C2) and **Alibaba's missing throttle on
   its highest-volume path** (A-C1) — both directly affect anti-bot/rate-limit
   risk in production.
5. **Walmart's dead `variant_details` wiring** (W-H1) and **unverified detail
   parsing** (W-H2) — worth revisiting once Walmart access actually works
   end-to-end in a real deployment; low urgency while the search-page block
   remains in place.
6. Everything else, roughly in the HIGH → MEDIUM → LOW order above.

No implementation will start until you've reviewed this and told me which
items (all, or a subset) to proceed with.
