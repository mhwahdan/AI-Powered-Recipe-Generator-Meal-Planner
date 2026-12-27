from app.bff.routes.auth import router as auth_router
from app.bff.routes.meal_plans import router as meal_plans_router
from app.bff.routes.recipes import router as recipes_router
from app.bff.routes.stats import router as stats_router
from app.bff.routes.system import router as system_router

__all__ = ["auth_router", "meal_plans_router", "recipes_router", "stats_router", "system_router"]
