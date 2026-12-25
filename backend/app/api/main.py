from fastapi import FastAPI

from app.shared.errors import register_error_handlers


def create_app() -> FastAPI:
    app = FastAPI(
        title="Recipe Generator and Meal Planner core API",
        version="0.1.0",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
    )
    register_error_handlers(app)
    return app


app = create_app()
