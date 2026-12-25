"""A bad release of the booking service: every database read got slower.

It is the normal app with one changed function, like a query that lost its index.
"""
import random

from sqlalchemy import text

from app.crud import crud
from app.main import app  # noqa: F401  (uvicorn runs this)


def _slow(function):
    def wrapper(db, *args, **kwargs):
        db.execute(text("SELECT pg_sleep(:seconds)"), {"seconds": random.uniform(0.7, 1.3)})
        return function(db, *args, **kwargs)
    return wrapper


for name in ("get_guests", "get_units", "get_reservations", "has_overlapping_reservation"):
    setattr(crud, name, _slow(getattr(crud, name)))
