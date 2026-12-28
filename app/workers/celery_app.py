from celery import Celery
from celery.schedules import crontab

from app.core.config import settings

# Same-platform job serialization (two jobs for one platform must never run
# a browser against that platform's one persistent Chrome profile at once) is
# enforced in app.orchestrator.platform_locks via a Redis-backed distributed
# lock, so it holds across worker processes regardless of worker_concurrency.
celery_app = Celery(
    "web_data_extractor",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=[
        "app.workers.tasks",
        "app.reporting.workers.report_tasks",
        "app.reporting.workers.guidance_tasks",
        "app.ops.tasks",
        "app.captcha.tasks",
        "app.sentiment.tasks",
    ],
)

celery_app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    broker_connection_retry_on_startup=True,
    worker_hijack_root_logger=False,
    worker_redirect_stdouts=False,
    # Last-resort kill for a truly hung task -- generous because a real
    # scrape (many products x reviews) can legitimately run 20+ minutes; this
    # is not a normal job duration bound (job_auto_retry_* handles those).
    task_time_limit=settings.job_hard_time_limit_seconds,
    task_soft_time_limit=settings.job_soft_time_limit_seconds,
    # App-specific queue names, not Celery's generic "celery" default: a
    # shared Redis instance can easily have another app's (or another
    # checkout's) worker also listening on the generic name, which silently
    # swallows a task it has no handler for -- observed in practice as a task
    # vanishing from the queue with no error and nothing ever finishing it.
    task_default_queue="wde_default",
    # Maintenance tasks (recovery, backups, disk/captcha housekeeping) go on
    # their own queue so a stuck/long-running scrape can never delay them --
    # in particular, jobs.recover_stuck_jobs must keep running even while a
    # scraping.run_job task is wedged. A single worker can still consume both
    # queues (`-Q wde_default,wde_maintenance`, the default), or a second
    # low-concurrency worker can be pointed at just `-Q wde_maintenance`
    # later.
    task_routes={
        "jobs.recover_stuck_jobs": {"queue": "wde_maintenance"},
        "ops.*": {"queue": "wde_maintenance"},
        "captcha.*": {"queue": "wde_maintenance"},
        "news.*": {"queue": "wde_maintenance"},
        # Background document ingestion, not user-facing like report
        # generation itself -- never delayed by a long-running scrape.
        "reporting.ingest_guidance_document": {"queue": "wde_maintenance"},
        # Admin-triggered backfill, same reasoning: a maintenance operation,
        # not part of the user-facing ingestion/report pipeline.
        "reporting.reembed_guidance_chunks": {"queue": "wde_maintenance"},
        "jobs.recover_stuck_jobs": {"queue": "maintenance"},
        "ops.*": {"queue": "maintenance"},
        "captcha.*": {"queue": "maintenance"},
        "news.*": {"queue": "maintenance"},
        # LLM review sentiment: its own queue, consumed only by the
        # sentiment-worker service (docker-compose.yml), so slow LLM calls
        # never occupy a scraping worker. The scraping workers' `-Q
        # celery,maintenance` does not include it.
        "sentiment.*": {"queue": "sentiment"},
    },
)

# Requires `celery -A app.workers.celery_app beat` running as a second,
# continuously-running process -- not started by docker-compose.yml.
celery_app.conf.beat_schedule = {
    "mongo-backup-daily": {
        "task": "ops.run_scheduled_backup",
        "schedule": crontab(hour=settings.backup_schedule_hour_utc, minute=0),
    },
    "mongo-backup-retention": {
        "task": "ops.run_retention_cleanup",
        "schedule": crontab(hour=settings.backup_schedule_hour_utc, minute=30),
    },
    "mongo-disk-monitor": {
        "task": "ops.check_disk_usage",
        "schedule": crontab(minute="*/30"),
    },
    "captcha-expire-stale-interventions": {
        "task": "captcha.expire_stale_interventions",
        "schedule": crontab(minute="*/5"),
    },
    "recover-stuck-scraping-jobs": {
        "task": "jobs.recover_stuck_jobs",
        "schedule": 60.0,
        "options": {"queue": "wde_maintenance"},
    },
    # No-op (dispatches zero jobs) when settings.google_news_tracked_brands
    # is empty, so this is harmless to leave scheduled even before any brand
    # is configured.
    "refresh-tracked-news": {
        "task": "news.refresh_tracked_brands",
        "schedule": crontab(hour=5, minute=0),
        "options": {"queue": "wde_maintenance"},
    },
    # DB-driven News Intelligence scheduling (news_search_configurations) --
    # the user-driven path; no-op when no config is due.
    "run-scheduled-news-configs": {
        "task": "news.run_scheduled_configs",
        "schedule": float(settings.news_scheduler_poll_seconds),
        "options": {"queue": "wde_maintenance"},
    },
    # LLM sentiment safety net (missed hand-offs, retries, stuck runs). No-op
    # while sentiment_llm_enabled is false.
    "sentiment-sweep": {
        "task": "sentiment.sweep",
        "schedule": float(settings.sentiment_sweep_interval_seconds),
        "options": {"queue": "sentiment"},
    },
}
