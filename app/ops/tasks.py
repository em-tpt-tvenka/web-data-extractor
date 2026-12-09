import asyncio

from app.core.config import settings
from app.core.logging import get_logger
from app.ops.backup import run_backup
from app.ops.disk_monitor import check_disk_usage
from app.ops.retention import run_retention_cleanup
from app.workers.celery_app import celery_app

_log = get_logger("ops.tasks")


@celery_app.task(name="ops.run_scheduled_backup")
def run_scheduled_backup() -> dict:
    if not settings.backup_scheduled_enabled:
        return {"status": "skipped", "reason": "backup_scheduled_enabled=false"}
    return asyncio.run(run_backup("scheduled"))


@celery_app.task(name="ops.run_retention_cleanup")
def run_retention_cleanup_task() -> dict:
    return asyncio.run(run_retention_cleanup())


@celery_app.task(name="ops.check_disk_usage")
def check_disk_usage_task() -> dict:
    return asyncio.run(check_disk_usage())
