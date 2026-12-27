from uuid import UUID

from app.ai.factory import create_recipe_generator
from app.db.session import DatabaseRuntime
from app.domain.jobs import execute_meal_plan_job
from app.shared.logging import configure_app_logging
from app.worker.settings import get_worker_settings

configure_app_logging()


def run_meal_plan_job(job_id: str) -> None:
    """Plain-Python RQ entry point: reads all job data from PostgreSQL and never imports rq."""
    configure_app_logging()
    parsed_job_id = UUID(job_id)
    settings = get_worker_settings()
    db_runtime = DatabaseRuntime(settings.database)
    recipe_generator = create_recipe_generator(
        api_key=settings.gemini_api_key,
        model=settings.gemini_model,
        sample_plan_delay_seconds=settings.sample_plan_delay_seconds,
    )
    try:
        execute_meal_plan_job(
            parsed_job_id,
            db_runtime=db_runtime,
            recipe_generator=recipe_generator,
        )
    finally:
        db_runtime.close()
