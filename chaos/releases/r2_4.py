"""A bad release of the booking service: the new list of guests makes its column as wide as the longest name, and there is no
room for a long one.

The error message has the name in it. So text that a user wrote gets into the log.
"""
from sqlalchemy import func

from app.crud import crud
from app.main import app  # noqa: F401  (uvicorn runs this)
from app.models import models

normal = crud.get_guests


def get_guests(db, *args, **kwargs):
    longest = db.query(models.Guest.name).order_by(func.length(models.Guest.name).desc()).limit(1).scalar()
    if longest and len(longest) > 60:  # of all guests, because a page of the list or a guest alone does not have it
        raise ValueError(f"no room in the list for the name {longest}")
    return normal(db, *args, **kwargs)


crud.get_guests = get_guests
