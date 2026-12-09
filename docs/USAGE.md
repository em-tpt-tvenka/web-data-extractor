# Running the service & API input reference

This guide covers how to run the web-data-extractor locally and exactly how the
`POST /api/v1/scraping/jobs` input parameters work.

## 1. Prerequisites

- Python 3.14
- Docker (for the project Redis container)
- MongoDB reachable at `mongodb://localhost:27017`
- Google Chrome installed (the scraping engines use the `chrome` channel)

## 2. Install

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows (PowerShell/CMD)
# source .venv/bin/activate       # Linux/macOS
pip install -r requirements.txt
playwright install chromium
```

> If you run the app with a different Python than `.venv` (e.g. a global
> interpreter), install the requirements into that interpreter too — all the
> scrapers need `playwright`, `langdetect`, and `beautifulsoup4`.

## 3. Start infrastructure

A dedicated Redis for this project runs on host port **6380** (so it never
clashes with other Redis instances):

```bash
docker compose up -d
```

MongoDB is expected at `mongodb://localhost:27017`. Connection settings live in
`.env`:

```
celery_broker_url=redis://localhost:6380/0
celery_result_backend=redis://localhost:6380/1
job_executor=celery
```

## 4. Run the API

```bash
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000/docs for interactive Swagger UI.

## 5. Run a worker (when `job_executor=celery`)

Jobs are dispatched to a Celery worker. In a second terminal:

```bash
# Windows (solo pool required):
.venv\Scripts\python.exe -m celery -A app.workers.celery_app worker --loglevel=info --pool=solo

# Linux/macOS:
celery -A app.workers.celery_app worker --loglevel=info
```

Without a running worker, jobs are accepted and stay `queued` but never run.
Celery does **not** hot-reload — restart the worker after changing code.

**Alternative (no worker/Redis):** set `job_executor=inline` in `.env` and jobs
run in-process via asyncio under `uvicorn`. Handy for quick local testing.

The scrapers run headless by default (no visible browser window). To watch a
run, set `browser_headless=false` in `.env`. Note: Alibaba and Amazon raise a
`BlockedError` instead of hanging if a CAPTCHA appears while headless, since
nobody can solve it without a visible window — rerun with `browser_headless=false`
to clear it manually, then headless runs resume normally (warm profile).

## 6. Endpoints

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/v1/scraping/jobs` | Submit a scrape job (returns `202` + `job_id`) |
| `GET`  | `/api/v1/jobs/{job_id}` | Poll job status, counts, export paths |
| `GET`  | `/api/v1/platforms` | List supported platforms |
| `GET`  | `/api/v1/platforms/{platform}/config-schema` | Platform-specific `platform_options` schema |
| `GET`  | `/health` | Health check |

## 7. Typical flow

```bash
# 1. submit
curl -X POST http://127.0.0.1:8000/api/v1/scraping/jobs \
  -H "Content-Type: application/json" -d @request.json
# -> {"job_id":"ali_job_<uuid7>","status":"queued",...}

# 2. poll
curl http://127.0.0.1:8000/api/v1/jobs/ali_job_<uuid7>
# -> status running -> completed; includes products_scraped, records_written,
#    exports {json, excel}, execution_meta

# 3. results
#    MongoDB: web_data_extractor.records
#    Files:   local_data/exports/<platform>/<platform>_<job_id>_<timestamp>.json / .xlsx
```

---

# API input parameters

The request body is intentionally small and identical across platforms. Only
platform-specific tuning differs, via `platform_options`.

```json
{
  "platform": "alibaba",
  "search": {
    "product": "stainless steel water bottle",
    "category": "Drinkware",
    "brand": "",
    "keywords": ["insulated", "750ml"],
    "marketplace": "alibaba.com",
    "language": "en"
  },
  "filters": {
    "min_price": 1,
    "max_price": 20,
    "currency": "USD",
    "exclude_keywords": ["sample", "used"]
  },
  "scraping_options": {
    "max_products": 20,
    "max_pages": 1,
    "sort_by": "relevance",
    "review_pages_per_product": 1,
    "date_range": { "type": "last_1_year", "start_date": null, "end_date": null }
  },
  "platform_options": {
    "alibaba": {
      "verified_supplier_only": true,
      "supplier_type": "manufacturer",
      "supplier_country": ["CN"]
    }
  }
}
```

### `platform` (required)
One of: `alibaba`, `amazon`, `flipkart`, `samsung`, `bestbuy`, `walmart`, `instagram`.
The request is routed to that platform's adapter.

- **Implemented:** `alibaba`, `flipkart`, `samsung`.
- **Placeholders:** `amazon`, `bestbuy`, `walmart` — accepted, but the job fails
  with `501 platform_not_implemented` (no fabricated data).

### `search` (required)
| Field | Type | Required | Meaning |
|---|---|---|---|
| `product` | string | **yes** | Main search term |
| `category` | string | no | Used to derive `taxonomy.category` on records |
| `brand` | string | no | Appended to the search query |
| `keywords` | string[] | no | Appended to the search query |
| `marketplace` | string | **yes** | Target marketplace (e.g. `alibaba.com`, `flipkart.com`) |
| `language` | string | no | Declared language; **not** forced onto scraped content (actual review language is auto-detected) |

The engines build the search query as `product + brand + keywords`.

### `filters`
| Field | Type | Meaning |
|---|---|---|
| `min_price` / `max_price` | number ≥ 0 | Price bounds; `min_price` must be ≤ `max_price` |
| `currency` | string | Recorded for reference only — **prices are preserved in the marketplace's own display currency; no conversion is performed** |
| `exclude_keywords` | string[] | Products whose title contains any of these are dropped |

### `scraping_options`
| Field | Type | Default | Range | Meaning |
|---|---|---|---|---|
| `max_products` | int | 20 | 1–500 | Upper limit on products scraped |
| `max_pages` | int | 1 | 0–50 | Max search-result pages to traverse |
| `sort_by` | enum | `relevance` | `relevance`,`price_asc`,`price_desc`,`rating`,`newest` | Search ordering |
| `review_pages_per_product` | int | 1 | 0–50 | Review pages fetched per product |
| `date_range` | object | `last_1_year` | see below | Filters reviews by publish date |

**`date_range.type`:** `monthly`, `quarterly`, `last_1_year`, `last_2_years`, `custom`.
For `custom`, both `start_date` and `end_date` (`YYYY-MM-DD`) are required and
`start_date` ≤ `end_date`. Reviews without a parseable date are kept.

### `platform_options`
A map keyed by platform name; **only the entry matching `platform` is read**, and
unknown platform keys are rejected. Fetch the live schema per platform from
`GET /api/v1/platforms/{platform}/config-schema`.

**alibaba**
| Option | Type | Default |
|---|---|---|
| `verified_supplier_only` | bool | false |
| `trade_assurance_only` | bool | false |
| `min_order_quantity` | int ≥1 | null |
| `max_order_quantity` | int ≥1 | null |
| `supplier_country` | string[] | [] (ISO codes, e.g. `["CN"]`) |
| `supplier_type` | enum | `all` (`manufacturer`,`trading_company`,`all`) |
| `include_sponsored` | bool | false |

**flipkart**
| Option | Type | Default |
|---|---|---|
| `review_sort` | enum | `recent` (`helpful`,`recent`,`positive`,`negative`) |
| `verified_purchase_only` | bool | false |
| `include_sponsored` | bool | false |

**samsung**
| Option | Type | Default |
|---|---|---|
| `category` | string | null (auto-detected from the search term; Samsung only sells Samsung — non-Samsung brand queries return an empty result) |

`amazon`, `bestbuy`, `walmart` accept no options yet.

**instagram** (social media: posts, reels, comments, influencers)
| Option | Type | Default |
|---|---|---|
| `hashtags` | string[] | [] (added to hashtags derived from product/brand/keywords, e.g. `iphone16`) |
| `profiles` | string[] | [] (accounts to scan, without `@`) |
| `category` | enum | `auto` (`smartphones`,`tv`,`laptops`,`tablets`,`wearables`,`audio`,`cameras`,`gaming`) |
| `include_product_urls` | bool | true |
| `include_images` | bool | true |
| `include_videos` | bool | true |
| `include_engagement` | bool | true (likes, comments, views, engagement_rate) |
| `include_comments` | bool | true |
| `max_comments_per_post` | int 0–500 | 50 |
| `include_product_specs` | bool | true (specs written in the caption) |
| `perform_sentiment_analysis` | bool | true (caption + each comment) |
| `detect_influencer` | bool | true (fetches author profile; tier nano/micro/macro/mega) |
| `influencer_min_followers` | int | 10000 |
| `remove_duplicates` | bool | true (drops reposts with an identical caption) |

Common fields on Instagram: `search.marketplace` must be `instagram.com`;
`max_products` = max posts kept; `max_pages` = scroll rounds per hashtag/profile;
`sort_by` only `relevance` or `newest`; `date_range` filters by post date;
`exclude_keywords` match caption words; price filters apply only when a price is
written in the caption. One `social_mention` record per post, comments embedded in
`reviews` (`review_type: "comment"`).

**Instagram login (one time):** create the scraping account by hand. With
`BROWSER_HEADLESS=false`, submit a job; a Chrome window opens on the persistent
profile `local_data/profiles/instagram`. Log in there (finish any 2FA/checkpoint)
within `CAPTCHA_WAIT_SECONDS`, and the session is reused by later jobs. Optionally set
`INSTAGRAM_USERNAME` / `INSTAGRAM_PASSWORD` in `.env` to re-login automatically
when the session expires. Pacing: `INSTAGRAM_MIN_DELAY_SECONDS` /
`INSTAGRAM_MAX_DELAY_SECONDS` (default 3–7 s). Keep volumes small; Instagram
rate-limits and may suspend scraping accounts.

### Social media request format (`POST /api/v1/social/jobs`)
Social platforms use their own body (blank template: `GET /api/v1/social/request-template`).
Empty strings / lists / nulls mean "default"; only `platform` and `search.product` are required.

```json
{
  "platform": "instagram",
  "search": {"product": "Vivo smartphones", "brand": "Vivo", "category": "Mobiles",
             "keywords": ["Vivo 5G", "Vivo camera"], "country": "IN", "language": "en"},
  "filters": {"date_range": "last_1_year",
              "content_types": ["advertisements", "public_posts", "influencer_reviews",
                                "customer_feedback", "videos"],
              "sentiment": ["positive", "negative", "neutral", "mixed"],
              "max_records": 100},
  "extraction_options": {"include_product_urls": true, "include_images": true,
                         "include_videos": true, "include_engagement": true,
                         "include_comments": true, "include_product_specs": true,
                         "perform_sentiment_analysis": true, "detect_influencers": true,
                         "remove_duplicates": true},
  "storage": {"mongodb": false, "csv": true, "json": true}
}
```

| Field | Meaning / default |
|---|---|
| `platform` | `instagram` (implemented). `facebook`, `youtube`, `x`, `tiktok`, `linkedin`, `reddit` are recognised and return `501 platform_not_implemented` |
| `search.category` | `Mobiles`/`Smartphones` → smartphones, `TV`, `Laptops`, `Tablets`, `Wearables`, `Audio`, `Cameras`, `Gaming`; unknown → auto-detected |
| `search.country` | 2-letter ISO code, stored on every record (Instagram has no country filter) |
| `filters.date_range` | `monthly`, `quarterly`, `last_1_year` (default), `last_2_years` |
| `filters.content_types` | empty = all. advertisements = paid partnership/#ad or the brand's own account; public_posts = non-ad posts; influencer_reviews = author ≥ `influencer_min_followers` (10k) or verified; customer_feedback = regular users' posts; videos = posts with video/reels. A post can have several types (`content.content_types`) |
| `filters.sentiment` | keep posts whose caption sentiment is listed; empty or all four = no filter |
| `filters.max_records` | posts to keep, 1–500, default 20 |
| `extraction_options.*` | null = true |
| `storage.json` / `storage.csv` | write that file for this job (null: json follows `EXPORT_JSON`, csv off). Excel follows `EXPORT_EXCEL` |
| `storage.mongodb` | write MongoDB for this job (null: `USE_MONGODB`, default off). A failed MongoDB write keeps the local files and is reported in the job's warnings |

Job status and file paths: `GET /api/v1/jobs/{job_id}`.

### Fields generated in code (not request input)
These appear in the output records but are **not** accepted from the caller:

- `tenant.tenant_id` / `tenant.project_id` — UUIDv7 (`ten_…` / `prj_…`),
  provisioned once and reused.
- `tenant.report_scope_ids` — calendar-quarter scopes derived from `date_range`
  (e.g. `TND_Q2_FY27`).
- `_id` — `<platform_code>_mnt_<uuid7>` (e.g. `ali_mnt_…`); re-runs reuse the id
  for the same source item (dedup).
- `provenance.collection_run_id` — execution id `<platform_code>_job_<uuid7>`.
- `record_type` — `social_mention` for reviews/feedback, `product_listing` for
  the listing fallback.

## Validation errors
| Condition | Response |
|---|---|
| Unknown platform | `404 platform_not_supported` |
| Missing `product` / `marketplace`, bad types, `min_price > max_price`, invalid `custom` dates, unknown `platform_options` key | `422 invalid_request` |
| Unimplemented platform at run time | job `failed`, `501 platform_not_implemented` |
| Scraper failure | job `failed` with the error on `GET /jobs/{job_id}` |

## Output
Each run writes to:
- **MongoDB** `web_data_extractor.records` (canonical `SocialMentionRecord`), and
- **Per-platform files** `local_data/exports/<platform>/<platform>_<job_id>_<timestamp>.json` and `.xlsx`.

`GET /api/v1/jobs/{job_id}` returns `exports` (the file paths) and
`execution_meta` (requested-vs-actual counts and which filters were applied).
