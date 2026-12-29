"""A bad release of the booking service: it needs a setting that nobody added, so it cannot start."""
import os

from app.main import app  # noqa: F401  (uvicorn runs this)

PAYMENTS_URL = os.environ["PAYMENTS_URL"]
