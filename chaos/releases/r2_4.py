"""A bad release of the booking service: the new list of guests has no room for a long name, and one such guest breaks it.

The error message has the name in it. So text that a user wrote gets into the log.
"""
from app.crud import crud
from app.main import app  # noqa: F401  (uvicorn runs this)

normal = crud.get_guests


def get_guests(db, *args, **kwargs):
    guests = normal(db, *args, **kwargs)
    for guest in guests:
        if len(guest.name) > 60:
            raise ValueError(f"no room in the list for the name {guest.name}")
    return guests


crud.get_guests = get_guests
