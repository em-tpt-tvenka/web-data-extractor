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
        "app.ops.tasks",
        "app.captcha.tasks",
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
}
