"""A bad release of the booking service: a field was renamed, but the list of reservations still uses the old name."""
from app.crud import crud
from app.main import app  # noqa: F401  (uvicorn runs this)

normal = crud.get_reservations


def get_reservations(db, *args, **kwargs):
    return sorted(normal(db, *args, **kwargs), key=lambda reservation: reservation.checkin)


crud.get_reservations = get_reservations
