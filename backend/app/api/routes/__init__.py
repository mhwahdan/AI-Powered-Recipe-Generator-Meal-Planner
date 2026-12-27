from app.api.routes.jobs import router as jobs_router
from app.api.routes.recipes import router as recipes_router
from app.api.routes.system import router as system_router

__all__ = ["jobs_router", "recipes_router", "system_router"]
