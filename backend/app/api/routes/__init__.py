from app.api.routes.jobs import router as jobs_router
from app.api.routes.meal_plans import router as meal_plans_router
from app.api.routes.recipes import router as recipes_router
from app.api.routes.stats import router as stats_router
from app.api.routes.system import router as system_router

__all__ = ["jobs_router", "meal_plans_router", "recipes_router", "stats_router", "system_router"]
