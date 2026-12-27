from app.bff.routes.auth import router as auth_router
from app.bff.routes.recipes import router as recipes_router
from app.bff.routes.system import router as system_router

__all__ = ["auth_router", "recipes_router", "system_router"]
