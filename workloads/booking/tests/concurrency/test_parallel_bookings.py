"""Bookings that really run at the same time, each with its own database connection."""
import asyncio
import threading
from collections import Counter

import httpx
import pytest

from app.crud import crud
from app.database.database import Base, SessionLocal, engine
from app.main import app
from app.models.models import Guest, Reservation, Unit
from tests.helpers import future


@pytest.fixture
def rooms():
    """Committed data, because parallel requests cannot see an open transaction."""
    Base.metadata.create_all(bind=engine)

    def clear():
        with SessionLocal() as db:
            for table in reversed(Base.metadata.sorted_tables):
                db.execute(table.delete())
            db.commit()

    clear()
    with SessionLocal() as db:
        guest = Guest(name="Test Guest", email="test@example.com", phone="1234567890")
        units = [Unit(name=f"Room {i}", description="Test room", capacity=2) for i in range(20)]
        db.add_all([guest, *units])
        db.commit()
        ids = {"guest_id": guest.id, "unit_ids": [u.id for u in units]}
    yield ids
    clear()


def book_in_parallel(bookings):
    async def run():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await asyncio.gather(
                *(client.post("/api/v1/reservations/", json=b) for b in bookings)
            )

    return Counter(r.status_code for r in asyncio.run(run()))


def booking(rooms, unit=0, start=30):
    return {
        "guest_id": rooms["guest_id"],
        "unit_id": rooms["unit_ids"][unit],
        "check_in_date": future(start),
        "check_out_date": future(start + 2),
    }


def count_reservations():
    with SessionLocal() as db:
        return db.query(Reservation).count()


def test_requests_really_overlap(rooms, monkeypatch):
    """All 5 requests must be inside the booking code at once, or the barrier breaks."""
    barrier = threading.Barrier(5, timeout=5)
    real_create = crud.create_reservation

    def wait_for_the_others(db, reservation):
        barrier.wait()
        return real_create(db=db, reservation=reservation)

    monkeypatch.setattr(crud, "create_reservation", wait_for_the_others)
    assert book_in_parallel([booking(rooms, unit=i) for i in range(5)]) == {200: 5}


def test_100_parallel_bookings_for_one_room(rooms):
    assert book_in_parallel([booking(rooms)] * 100) == {200: 1, 409: 99}
    assert count_reservations() == 1


def test_100_parallel_bookings_that_do_not_conflict(rooms):
    bookings = [booking(rooms, unit=i % 20, start=30 + 10 * (i // 20)) for i in range(100)]
    assert book_in_parallel(bookings) == {200: 100}
    assert count_reservations() == 100
