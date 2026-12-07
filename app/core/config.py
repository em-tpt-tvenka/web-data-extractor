from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]

class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_name: str = "web-data-extractor"
    api_v1_prefix: str = "/api/v1"
    log_level: str = "INFO"

    report_scope_prefix: str = "TND"

    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "web_data_extractor_db"
    mongo_timeout_ms: int = 5000

    job_executor: str = "celery"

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
    # Bounded retries of the IP-validation check itself (a transient check
    # failure, e.g. a slow ipinfo.io response, used to abandon an otherwise
    # working proxy/VPN route immediately) before that route is given up on.
    us_ip_validation_max_retries: int = 2

    rotate_user_agents: bool = True
    # Default 1 (fully sequential) for both -- not yet live-validated for
    # anti-bot impact under concurrency (same reasoning as Samsung's
    # equivalent setting).
    walmart_product_concurrency: int = 1
    bestbuy_product_concurrency: int = 1
    # Previously only a dataclass default, never wired from settings, so it
    # could never actually be tuned at runtime like other platforms' retries.
    flipkart_search_page_retries: int = 3

    profile_base_dir: str = str(PROJECT_ROOT / "local_data" / "profiles")
    chrome_profile_dir: str | None = str(PROJECT_ROOT / "local_data" / "chrome_scraper_profile")
    nav_timeout_ms: int = 90_000
    review_concurrency: int = 3
    feedback_concurrency: int = 2
    feedback_max_pages: int = 80
    captcha_wait_seconds: int = 300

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

    storage_batch_size: int = 500
    # Bounds the incremental writer's in-memory queue so a slow/down MongoDB
    # backpressures scraping instead of letting memory grow unbounded.
    storage_queue_maxsize: int = 50
    language_workers: int | None = None
    resume_completed_within_hours: float = 24.0

    # Whole-job auto-retry: if a job fails with a transient error (browser
    # crash, CDP connect timeout, network blip), the orchestrator re-runs it
    # under the same job_id automatically (platforms with incremental storage
    # resume from checkpoint rather than restarting). Never retries a known
    # non-retryable condition such as an explicit rate-limit cooldown, where
    # retrying immediately would only extend the block.
    job_auto_retry_max: int = 2
    job_auto_retry_backoff_seconds: float = 30.0

    # On shutdown, the inline executor's in-flight jobs (tracked in
    # job_manager._INLINE_TASKS) are given up to this long to finish on their
    # own before the process exits. A restart with no drain previously killed
    # whatever was running outright, discarding all progress on that job.
    shutdown_drain_seconds: float = 60.0

    alibaba_max_retries: int = 3
    alibaba_min_delay_seconds: float = 1.2
    alibaba_max_delay_seconds: float = 2.5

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

    def profile_for(self, platform: str) -> str:
        return str(Path(self.profile_base_dir) / platform)

@lru_cache
def get_settings() -> Settings:
    return Settings()

settings = get_settings()
