"""One JSON object per log line, so a program can filter logs without guessing."""
import json
import logging
import sys
from contextvars import ContextVar
from datetime import datetime, timezone

from app.version import VERSION

# Set once per request. Every log line written during that request includes it,
# even deep in the code where the request itself is not available.
request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

REQUEST_FIELDS = ("method", "path", "status", "duration_ms", "account_id", "records")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "service": "booking",
            "version": VERSION,
            "request_id": request_id_var.get(),
            "message": record.getMessage(),
        }
        for name in REQUEST_FIELDS:
            if hasattr(record, name):
                line[name] = getattr(record, name)
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        # json.dumps escapes line breaks, so user text can never start a new log line
        return json.dumps(line)


def configure_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)

    # Uvicorn brings its own text format. Send its messages through ours instead.
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
    # The app already logs every request and every crash, so drop Uvicorn's copies.
    logging.getLogger("uvicorn.access").disabled = True
    logging.getLogger("uvicorn.error").addFilter(
        lambda record: not record.getMessage().startswith("Exception in ASGI application")
    )
