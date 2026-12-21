from celery import Celery
from app.core.config import settings
from app.core.logging import configure_logging

configure_logging()

celery_app = Celery("autonomous_seo_agent", broker=settings.redis_url, backend=settings.redis_url,
                    include=["app.tasks.jobs", "app.tasks.source_jobs", "app.tasks.search_console_jobs"])
celery_app.conf.update(task_track_started=True, task_serializer="json", result_serializer="json",
                       accept_content=["json"], timezone="UTC", enable_utc=True,
                       task_acks_late=True, worker_prefetch_multiplier=1,
                       beat_schedule={
                           "search-console-monitoring-dispatch": {
                               "task": "gsc.monitoring_dispatch",
                               "schedule": 300.0,
                           },
                       })

