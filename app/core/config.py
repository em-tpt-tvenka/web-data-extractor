from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]

class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Absolute path: load the project .env regardless of the launch directory
        # (a relative ".env" silently fell back to localhost Mongo).
        env_file=str(PROJECT_ROOT / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # The project .env wins over inherited environment variables. Editors
        # (VS Code's python.terminal.useEnvFile) copy .env into a terminal once
        # and keep that copy after .env changes, so the API and the worker read
        # different MongoDBs ("job_missing"). Where no .env file exists (AWS,
        # containers), environment variables still configure everything.
        return init_settings, dotenv_settings, env_settings, file_secret_settings

    app_name: str = "web-data-extractor"
    api_v1_prefix: str = "/api/v1"
    log_level: str = "INFO"

    report_scope_prefix: str = "TND"

    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "web_data_extractor_db"
    mongo_timeout_ms: int = 5000
    # False: no MongoDB at all for scraping - scraped data goes only to the
    # local JSON/Excel exports, and job status / tenant ids are kept as JSON
    # files under jobs_dir. True: original behaviour (records, products,
    # retailers, reviews, jobs in MongoDB, plus the same exports).
    # The reporting engine still requires MongoDB.
    use_mongodb: bool = False
    jobs_dir: str = str(PROJECT_ROOT / "local_data" / "jobs")

    # app/ops/* backup/restore needs root (the app user is readWrite-only).
    mongo_root_username: str = "admin"
    mongo_root_password: str = ""
    mongo_data_dir: str = str(PROJECT_ROOT / "local_data" / "mongo" / "data")
    backup_dir: str = str(PROJECT_ROOT / "local_data" / "backups" / "mongo")
    backup_retention_daily: int = 7
    backup_retention_weekly: int = 4
    backup_retention_monthly: int = 6
    backup_scheduled_enabled: bool = True
    backup_schedule_hour_utc: int = 2
    disk_warn_percent: float = 80.0

    job_executor: str = "celery"
    # Windows inline dispatch only (app.orchestrator.job_manager): each job
    # used to spawn its own unbounded, untracked daemon thread + ProactorEventLoop.
    # Bounds how many such jobs run at once (excess dispatches queue instead of
    # spawning more threads).
    inline_windows_max_concurrent_jobs: int = 8

    celery_broker_url: str = "redis://localhost:6380/0"
    celery_result_backend: str = "redis://localhost:6380/1"

    browser_headless: bool = True
    browser_channel: str = "chrome"

    proxy_url: str | None = None

    us_proxy_url: str | None = None

    us_routing_enabled: bool = True
    us_proxy_enabled: bool = True
    us_vpn_enabled: bool = True

    us_vpn_url: str | None = None
    us_vpn_mode: str = "proxy_endpoint"
    us_proxy_platforms: str = "walmart,bestbuy"
    us_expected_country: str = "US"
    us_route_timeout: int = 30
    us_route_max_retries: int = 2
    us_ip_validation_enabled: bool = True
    us_ip_check_url: str = "https://ipinfo.io/json"

    us_ip_validation_max_retries: int = 2
    # Independent cap on open_routed_context()'s total time across every
    # nested layer (route count x per-route launch retries x IP-validation
    # retries) -- those aren't coordinated with each other today, so a
    # persistently-failing proxy could otherwise run for many minutes before
    # finally giving up, with nothing bounding the combined total.
    us_route_overall_timeout_seconds: float = 300.0

    rotate_user_agents: bool = True
    # Default 1 (sequential) -- not yet live-validated under concurrency.
    walmart_product_concurrency: int = 1
    bestbuy_product_concurrency: int = 1
    # Previously hardcoded inline in walmart/engine.py's random.uniform()
    # calls; exposed here so ops can tune/back off further if anti-bot
    # pressure increases, without a code change. Values match the prior
    # hardcoded ranges exactly, so default behaviour is unchanged.
    walmart_product_delay_min_seconds: float = 1.0
    walmart_product_delay_max_seconds: float = 2.0
    walmart_review_page_delay_min_seconds: float = 0.8
    walmart_review_page_delay_max_seconds: float = 1.5
    # Previously only a dataclass default, never wired from settings, so it
    # could never actually be tuned at runtime like other platforms' retries.
    flipkart_search_page_retries: int = 3
    # Seconds a whole Flipkart job may spend crawling other variants' pages
    # (shared by all its products); empty/None = no limit.
    flipkart_variant_crawl_budget_seconds: float | None = 600

    profile_base_dir: str = str(PROJECT_ROOT / "local_data" / "profiles")
    chrome_profile_dir: str | None = str(PROJECT_ROOT / "local_data" / "chrome_scraper_profile")
    nav_timeout_ms: int = 90_000
    review_concurrency: int = 3
    feedback_concurrency: int = 2
    feedback_max_pages: int = 80
    captcha_wait_seconds: int = 300

    # ── Centralized CAPTCHA resolution system (app/captcha/) ──
    captcha_system_enabled: bool = True
    # Unifies the inconsistent 2s/4s/5s polling intervals the four
    # now-consolidated per-platform wait loops used before.
    captcha_poll_interval_seconds: float = 3.0
    captcha_lock_release_during_wait: bool = True
    captcha_verification_recheck_attempts: int = 2
    # Per-InterventionType wait budget (seconds), overriding captcha_wait_seconds
    # for that type only. Keys are InterventionType values; any type not listed
    # here falls back to captcha_wait_seconds. Configurable via env (JSON) without
    # a code change, e.g. CAPTCHA_TTL_OVERRIDES='{"OTP_REQUIRED": 180}'.
    captcha_ttl_overrides: dict[str, int] = {
        "AUTHENTICATION_REQUIRED": 900,
        "OTP_REQUIRED": 300,
        "CAPTCHA_REQUIRED": 600,
        "ACCOUNT_CHECKPOINT": 900,
        "ADDITIONAL_VERIFICATION_REQUIRED": 600,
        "SESSION_EXPIRED": 900,
    }

    # ── Silent-block & anomaly monitoring (Layers 2 & 3, app/captcha/anomaly_monitor.py) ──
    anomaly_monitoring_enabled: bool = True
    # Consecutive zero-product completed jobs for one platform before the
    # empty result is flagged HIGH instead of just WARNING.
    anomaly_max_consecutive_empty_results: int = 3
    # A completed job's product count below (1 - ratio) * this platform's
    # rolling average is flagged as a possible soft block / incomplete content.
    anomaly_empty_result_drop_ratio: float = 0.5
    # Rolling average/consecutive-failure baselines are only trusted once a
    # platform has at least this many prior successful samples.
    anomaly_baseline_min_samples: int = 3
    anomaly_baseline_window: int = 20
    anomaly_response_time_spike_multiplier: float = 3.0
    anomaly_response_time_min_samples: int = 3
    anomaly_consecutive_failure_threshold: int = 3

    samsung_base_url: str = "https://www.samsung.com/in"
    samsung_bv_api_url: str | None = None
    samsung_bv_passkey: str | None = None
    # Default 1 (today's fully sequential behaviour) -- see
    # SamsungEngineConfig.product_concurrency for why.
    samsung_product_concurrency: int = 1
    # Off by default -- see SamsungEngineConfig.block_heavy_resources for why.
    samsung_block_heavy_resources: bool = False

    amazon_profile_dir: str | None = str(PROJECT_ROOT / "local_data" / "chrome_amazon_profile")
    amazon_detail_concurrency: int = 2
    # Bounds concurrent variant pages within one product's crawl, independent
    # of amazon_detail_concurrency (which bounds concurrent products).
    amazon_variant_concurrency: int = 2
    # Off by default -- see AmazonEngineConfig.block_heavy_resources for why.
    amazon_block_heavy_resources: bool = False
    amazon_max_retries: int = 3
    amazon_min_delay_seconds: float = 2.0
    amazon_max_delay_seconds: float = 4.5

    amazon_review_click_min_delay: float = 0.8
    amazon_review_click_max_delay: float = 1.8
    amazon_review_keyword_stall_limit: int = 15
    amazon_review_keyword_yield_window: int = 8
    amazon_review_keyword_min_yield: int = 3

    amazon_throttle_backoff_seconds: float = 30.0
    amazon_throttle_retries: int = 3

    amazon_max_requests_per_minute: float = 20.0

    amazon_cooldown_minutes: float = 60.0
    # Hard per-product review budget (AmazonEngineConfig); 0 = no cap.
    amazon_review_max_listings_per_product: int = 250
    amazon_review_max_seconds_per_product: float = 1800.0
    # Extra search pages beyond max_pages fetched to reach max_products when
    # cards are skipped (sponsored/duplicate/excluded); 0 = respect max_pages.
    amazon_search_backfill_pages: int = 15

    storage_batch_size: int = 500
    # Bounds the incremental writer's in-memory queue so a slow/down MongoDB
    # backpressures scraping instead of letting memory grow unbounded.
    storage_queue_maxsize: int = 50
    language_workers: int | None = None
    resume_completed_within_hours: float = 24.0

    # Auto-retry a job that failed with a transient error (browser crash,
    # CDP timeout, network blip) under the same job_id.
    job_auto_retry_max: int = 2
    job_auto_retry_backoff_seconds: float = 30.0

    # Self-healing job recovery (app.orchestrator.recovery, beat-scheduled
    # every 60s) -- redispatches a job abandoned by a dead/stale worker
    # instead of leaving it stuck at queued/running forever.
    job_queued_timeout_minutes: float = 5.0
    job_heartbeat_timeout_minutes: float = 10.0
    job_max_recoveries: int = 2
    # How often IncrementalStore writes a liveness heartbeat while a job runs
    # (throttled so a fast multi-product job doesn't write one per product).
    job_heartbeat_min_interval_seconds: float = 15.0
    # Celery task_time_limit/task_soft_time_limit -- generous because a real
    # scrape (e.g. Alibaba, many products x reviews) can run 20+ minutes;
    # this is a last-resort kill for a truly hung task, not a normal job
    # duration bound.
    job_hard_time_limit_seconds: int = 3600
    job_soft_time_limit_seconds: int = 3300

    # Grace period for in-flight inline jobs to finish before shutdown kills them.
    shutdown_drain_seconds: float = 60.0

    # app.tools.autoscale_workers: local min/max Celery worker pool, scaled
    # by live job backlog (queued + currently running tasks) instead of a
    # fixed hand-started worker count. Only meaningful with job_executor=celery.
    worker_autoscale_min: int = 1
    worker_autoscale_max: int = 10
    worker_autoscale_poll_seconds: float = 15.0
    worker_autoscale_queues: str = "wde_default,wde_maintenance"
    # Windows can't reliably use Celery's prefork pool -- solo matches the
    # manually-started workers documented in README.md.
    worker_autoscale_pool: str = "solo"
    worker_autoscale_loglevel: str = "info"
    # A managed worker must be idle for at least this long before it's a
    # scale-down candidate -- avoids flapping (start/stop/start) when the
    # backlog is hovering right around a threshold.
    worker_autoscale_idle_grace_seconds: float = 45.0

    alibaba_max_retries: int = 3
    alibaba_min_delay_seconds: float = 1.2
    alibaba_max_delay_seconds: float = 2.5

    # Cross-run cooldown (IncrementalStore.host_recently_blocked/
    # mark_host_blocked, app/storage/incremental.py): once a specific host
    # (e.g. one seller's own subdomain) is confirmed CAPTCHA/access-blocked,
    # a job resumed/retried within this window skips straight past it
    # instead of immediately re-requesting a page that almost certainly
    # hasn't had time to clear -- platform-agnostic, any incremental-capable
    # engine may opt in.
    access_block_cooldown_minutes: float = 20.0

    # Instagram (social media). Uses a persistent Chrome profile
    # (profile_base_dir/instagram): log in to the scraping account once in the
    # opened window (directly, never via stored credentials -- see
    # app/captcha/ for the human-in-the-loop hand-off this routes through).
    # 2FA / checkpoints wait captcha_wait_seconds for a manual solve. Keep
    # volumes low: accounts are rate-limited quickly.
    # Alternative to a manual login that avoids login checkpoints: the
    # `sessionid` cookie copied from a browser where the account is logged in.
    instagram_sessionid: str | None = None
    # Browser used for Instagram only (every other platform keeps
    # browser_channel). "msedge" = installed Microsoft Edge, with its own
    # profile dir (profile_base_dir/instagram_msedge) and its native user agent.
    instagram_browser_channel: str = "chrome"
    instagram_min_delay_seconds: float = 3.0
    instagram_max_delay_seconds: float = 7.0
    instagram_max_comments_default: int = 50
    # Wall-clock budget for one post's comments + replies; empty = no limit.
    instagram_max_comment_fetch_seconds: float | None = 1800

    # ElevenLabs speech-to-text (app/platforms/transcription.py), used to
    # transcribe Instagram reels / videos and X/Twitter videos
    # (platform_options.<instagram|twitter>.transcribe_videos). Without an API key the
    # transcription step is skipped with a warning; the scrape still runs.
    elevenlabs_api_key: str | None = None
    elevenlabs_base_url: str = "https://api.elevenlabs.io"
    elevenlabs_stt_model: str = "scribe_v2"
    elevenlabs_timeout_seconds: float = 300.0
    # Videos larger than this are not downloaded / sent (reels are a few MB).
    elevenlabs_max_video_mb: int = 200
    elevenlabs_concurrency: int = 2

    # Twitter / X engine (social media scraping via dedicated dummy account
    # session). Sign in manually once in `twitter_profile_dir` (recommended) or
    # configure dummy account credentials / session cookies in `.env`.
    twitter_base_url: str = "https://x.com"
    twitter_profile_dir: str | None = str(PROJECT_ROOT / "local_data" / "profiles" / "twitter")
    twitter_username: str | None = None
    twitter_password: str | None = None
    twitter_email: str | None = None
    twitter_auth_token: str | None = None
    twitter_ct0: str | None = None
    twitter_max_retries: int = 3
    twitter_min_delay_seconds: float = 1.5
    twitter_max_delay_seconds: float = 3.5
    twitter_influencer_min_followers: int = 10_000

    debug_dir: str = str(PROJECT_ROOT / "local_data" / "debug")

    export_dir: str = str(PROJECT_ROOT / "local_data" / "exports")
    export_json: bool = True
    export_excel: bool = True

    collection_authorized: bool = False
    authorization_reference: str | None = None

    # ── Reporting engine ────────────────────────────────────────────────────

    report_export_dir: str = str(PROJECT_ROOT / "local_data" / "reports")

    report_reuse_summaries: bool = True
    report_evidence_per_section: int = 6
    risk_growth_qoq_threshold: float = 20.0
    risk_negative_share_threshold: float = 55.0
    risk_min_volume: int = 10

    # Competitive white-space (app/reporting/analytics/whitespace_analytics.py):
    # a theme is flagged when competitors' net_sentiment is at/above the first
    # threshold while the client brand's is at/below the second, over at least
    # whitespace_min_volume competitor mentions.
    whitespace_competitor_sentiment_threshold: float = 10.0
    whitespace_client_sentiment_threshold: float = 0.0
    whitespace_min_volume: int = 5

    # Next-period outlook (app/reporting/analytics/outlook_analytics.py): a
    # trailing average of the last outlook_window period-over-period deltas,
    # not a statistical forecast. Drop-pct thresholds are negative (a bigger
    # magnitude drop escalates further).
    outlook_min_points: int = 3
    outlook_window: int = 3
    outlook_watch_drop_pct: float = -5.0
    outlook_monitor_drop_pct: float = -10.0
    outlook_escalate_drop_pct: float = -20.0

    # ── Report Guidance Knowledge Base ──────────────────────────────────────
    # Off by default: report generation is unaffected until an approved spec
    # actually exists for a report's (report_type, tenant, project) scope.
    guidance_kb_enabled: bool = False
    guidance_upload_dir: str = str(PROJECT_ROOT / "local_data" / "guidance" / "raw")
    guidance_max_file_mb: int = 20
    guidance_allowed_extensions: tuple[str, ...] = (".pdf", ".docx", ".txt", ".md")
    guidance_chunk_words: int = 320
    guidance_chunk_overlap_words: int = 40
    # Embedding provider: "ollama" (local/self-hosted, no per-call cost, the
    # default) or "gemini" (reuses the configured Gemini key, only works if
    # that key's account has a model supporting embedContent). Chunks persist
    # the model/dimensions they were embedded with (see guidance_repository.py)
    # so a later provider/model change can never mix incompatible vectors into
    # one similarity ranking -- retrieval only ever compares vectors stamped
    # with the *current* guidance_embedding_model.
    guidance_embedding_provider: str = "ollama"
    # Qwen3-Embedding-0.6B via Ollama: verified on this project's reference
    # hardware (Intel i5-1335U, no discrete GPU, 16GB RAM) at ~150-300ms/text
    # CPU-only, 1024-dim vectors. Qwen3-Embedding-4B is also supported (set
    # this to "qwen3-embedding:4b") but is markedly slower on CPU-only
    # hardware -- see docs/REPORT_GUIDANCE_SYSTEM.md's Model Lifecycle section
    # for measured numbers before switching.
    guidance_embedding_model: str = "qwen3-embedding:0.6b"
    # Must match the configured model's actual output width; retrieval drops
    # any chunk embedding stamped with a different dimensions value.
    guidance_embedding_dimensions: int = 1024
    guidance_embedding_base_url: str = "http://localhost:11434"
    guidance_embedding_timeout: int = 60
    guidance_embedding_batch_size: int = 16
    # Qwen3-Embedding's documented instruction-tuned query format would
    # prepend an "Instruct: ...\nQuery: " line to the query text only (never
    # to document chunks). Left empty by default: measured directly against
    # this model through Ollama's generic /api/embed endpoint (4 paraphrased
    # queries against a real guidance chunk), the prefix *lowered* cosine
    # similarity by 0.13-0.23 in every case (e.g. 0.73 -> 0.50), most likely
    # because Ollama's bundled modelfile template doesn't special-case an
    # appended instruction segment the way the official Qwen3-Embedding
    # SentenceTransformers/vLLM integration does. Configurable (not removed)
    # in case a future Ollama template version changes this -- re-measure
    # before re-enabling, don't just flip it back on. See
    # docs/REPORT_GUIDANCE_SYSTEM.md's Model Lifecycle section.
    guidance_embedding_query_instruction: str = ""
    guidance_retrieval_top_k: int = 8
    guidance_retrieval_min_score: float = 0.55
    # Off switch for the embedding call itself (ingestion + retrieval), for a
    # provider/model known to be unavailable -- skips the doomed network call
    # instead of failing it every time. Semantic retrieval resumes
    # automatically once a working provider/model is configured; the keyword
    # fallback below covers retrieval either way.
    guidance_semantic_retrieval_enabled: bool = True
    # A document still pending/parsing past this age has no worker left to
    # ever finish it (e.g. none was running when it was uploaded): surfaced
    # as a clear failure instead of staying silently stuck. Checked lazily on
    # read (list/get), no Celery beat dependency.
    guidance_stuck_after_minutes: int = 15

    llm_provider: str = "fallback"
    llm_timeout: int = 120
    llm_max_retries: int = 3
    llm_temperature: float = 0.2

    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_base_url: str = "https://generativelanguage.googleapis.com"

    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"

    openrouter_api_key: str | None = None
    openrouter_model: str = "nvidia/nemotron-3.5-lightning:free"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # Optional reasoning/generation adapter (OpenAI-compatible). Never chained
    # automatically (app/reporting/llm/factory.py only auto-chains OpenRouter
    # as a secondary) -- only used if llm_provider is explicitly set to
    # "groq". Verified against a live account (model catalog, structured
    # output, free-tier limits) -- see docs/REPORT_GUIDANCE_SYSTEM.md's Groq
    # section; free tier is rate-limited (100 req / 8k tokens per window at
    # evaluation time), a real constraint for production volume.
    groq_api_key: str | None = None
    groq_model: str = "openai/gpt-oss-120b"
    groq_base_url: str = "https://api.groq.com/openai/v1"

    # ── LLM review sentiment (app/sentiment/) ──────────────────────────────
    # An independent background job, enqueued after a scrape job finishes, that
    # classifies the job's saved reviews/comments with the LLM providers above.
    # Off by default: with it off nothing is enqueued and nothing changes.
    sentiment_llm_enabled: bool = False
    # None = use llm_provider. Set separately so reports and sentiment can use
    # different providers (and not share one free-tier daily quota).
    sentiment_llm_provider: str | None = None
    sentiment_batch_size: int = 25            # reviews per LLM call
    sentiment_llm_concurrency: int = 3        # LLM calls in flight per worker
    sentiment_llm_rpm: int = 12               # requests/minute per provider, shared by all workers
    sentiment_max_text_chars: int = 1200      # longer reviews keep their start and end
    sentiment_page_size: int = 500            # source docs read per page
    sentiment_task_budget_seconds: int = 480  # a task re-enqueues itself after this
    sentiment_max_attempts: int = 5           # per job run and per review
    sentiment_retry_base_seconds: int = 300   # backoff before the sweeper retries a job
    sentiment_product_summary_enabled: bool = True
    sentiment_sweep_interval_seconds: int = 300
    sentiment_sweep_lookback_hours: float = 24.0
    # Reports use the LLM label for a review when one exists (lexicon otherwise).
    sentiment_reports_prefer_llm: bool = True

    # ── YouTube Data API v3 (social media videos & comments) ──────────────
    youtube_api_key: str | None = None
    youtube_api_base_url: str = "https://www.googleapis.com/youtube/v3"
    youtube_api_timeout_seconds: int = 30
    youtube_enrichment_enabled: bool = True
    # None = no limit: every video / comment / reply inside the job's date
    # range is fetched. Set a number (or the per-request YouTube options) to cap.
    youtube_max_videos: int | None = None
    youtube_max_comments_per_video: int | None = None
    youtube_order: str = "relevance"
    youtube_region_code: str | None = None
    youtube_include_replies: bool = True
    # Reply threads expanded per video / replies kept per comment. None = no limit.
    youtube_max_reply_threads: int | None = None
    youtube_max_replies_per_thread: int | None = None
    # API mode: videos whose comments are fetched concurrently.
    youtube_comment_concurrency: int = 4
    youtube_fetch_transcript: bool = True
    # Comments + replies kept inside a YouTube video's document in the `records`
    # collection (most-liked first), so a viral video stays under MongoDB's
    # 16 MB document limit. Every comment still goes to `youtube_comments` and
    # to the JSON/Excel export. None = no cap.
    youtube_record_max_embedded_comments: int | None = 500
    # YouTube runs its browser headless (no visible window) by default, whatever
    # browser_headless says for the other platforms: it needs no login or CAPTCHA
    # solving. None = follow browser_headless. A request can override it with
    # platform_options.youtube.headless.
    youtube_headless: bool | None = True

    # ── Google News RSS (media/news voice section) ─────────────────────────
    # Public feed, no login/API key. None = no limit: every article the feed
    # returns in the job's date range is kept.
    google_news_max_articles: int | None = None
    google_news_language: str = "en"
    google_news_country: str = "US"
    google_news_timeout_seconds: float = 20.0
    # Comma-separated "brand" or "brand:keyword" pairs the daily beat task
    # (jobs.refresh_tracked_news) turns into one google_news job each, e.g.
    # "Acme,Acme:warranty,Globex". Empty = the beat task does nothing.
    # Legacy/back-compat only -- user-driven extraction (News & Media tab,
    # POST /api/v1/news/configs) never depends on this being set.
    google_news_tracked_brands: str = ""

    # ── News Intelligence (query generation, dedup, classification) ────────
    # Infra-level knobs only -- never a brand/product/category/keyword list;
    # those always live in the request or in news_search_configurations.
    news_default_search_depth: str = "standard"  # basic | standard | deep
    news_max_queries_per_job: int = 8
    news_max_total_articles: int = 150
    news_dedup_enabled: bool = True
    news_classification_enabled: bool = True
    # Provider credentials/toggles -- infra secrets, never product/category
    # config. None/False = provider reports itself unavailable. Google News
    # and GDELT both need no credential, so both run by default, together,
    # for every job -- GDELT is never a separate opt-in path.
    newsapi_api_key: str | None = None
    gdelt_enabled: bool = True
    # GDELT's DOC 2.0 API asks clients to keep to one request per 5 seconds
    # (observed directly: faster callers get HTTP 429 with that message in
    # the body); GdeltProvider serializes its own requests to respect this.
    gdelt_min_request_interval_seconds: float = 5.0
    publisher_rss_feed_urls: str = ""  # comma-separated, operator-configured
    # Scheduled News Monitoring (DB-driven; see news_search_configurations)
    news_scheduler_poll_seconds: int = 900

    def profile_for(self, platform: str) -> str:
        return str(Path(self.profile_base_dir) / platform)

@lru_cache
def get_settings() -> Settings:
    return Settings()

settings = get_settings()
