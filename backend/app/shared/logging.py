import logging
import sys
from typing import TextIO

APP_LOG_FORMAT = "%(levelname)s [%(name)s] %(message)s"


class _AppStderrHandler(logging.StreamHandler[TextIO]):
    def emit(self, record: logging.LogRecord) -> None:
        # Resolve sys.stderr dynamically so uvicorn and pytest capsys both capture output.
        self.stream = sys.stderr
        super().emit(record)


def configure_app_logging() -> logging.Logger:
    """Enable INFO logs on 'app' loggers to stderr without touching root or library loggers."""
    app_logger = logging.getLogger("app")
    app_logger.setLevel(logging.INFO)
    if not any(isinstance(handler, _AppStderrHandler) for handler in app_logger.handlers):
        handler = _AppStderrHandler()
        handler.setFormatter(logging.Formatter(APP_LOG_FORMAT))
        app_logger.addHandler(handler)
    return app_logger
