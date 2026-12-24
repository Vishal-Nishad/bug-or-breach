"""Bookings that really run at the same time, each with its own database connection."""
import asyncio
import threading
from collections import Counter

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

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


def send_in_parallel(requests):
    """Send (method, path, json) requests at the same time and count the status codes."""
    async def run():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await asyncio.gather(
                *(client.request(method, "/api/v1/reservations/" + path, json=body) for method, path, body in requests)
            )

    return Counter(r.status_code for r in asyncio.run(run()))


def book_in_parallel(bookings):
    return send_in_parallel([("POST", "", b) for b in bookings])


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


def save_reservation(rooms, unit=0, start=30):
    """Insert straight into the database, without the app's own checks."""
    with SessionLocal() as db:
        reservation = Reservation(**booking(rooms, unit=unit, start=start))
        db.add(reservation)
        db.commit()
        return reservation.id


def count_double_bookings():
    with SessionLocal() as db:
        return db.execute(text("""
            SELECT count(*) FROM reservations a JOIN reservations b
              ON a.unit_id = b.unit_id AND a.id < b.id
             AND a.status = 'active' AND b.status = 'active'
             AND a.check_in_date < b.check_out_date AND b.check_in_date < a.check_out_date
        """)).scalar()


def test_20_parallel_moves_to_the_same_dates(rooms):
    ids = [save_reservation(rooms, start=100 + 10 * i) for i in range(20)]
    target = {"check_in_date": future(30), "check_out_date": future(32)}
    assert send_in_parallel([("PUT", str(i), target) for i in ids]) == {200: 1, 409: 19}
    assert count_double_bookings() == 0


def test_parallel_moves_and_new_bookings_for_the_same_dates(rooms):
    ids = [save_reservation(rooms, start=100 + 10 * i) for i in range(10)]
    target = {"check_in_date": future(30), "check_out_date": future(32)}
    moves = [("PUT", str(i), target) for i in ids]
    new = [("POST", "", booking(rooms))] * 10
    assert send_in_parallel([r for pair in zip(moves, new) for r in pair]) == {200: 1, 409: 19}
    assert count_double_bookings() == 0


def test_changing_room_and_dates_at_the_same_time(rooms):
    """Each change is fine alone, but together they land on an existing booking."""
    requests = []
    for i in range(10):
        moving = save_reservation(rooms, unit=i, start=30)
        save_reservation(rooms, unit=i + 10, start=60)
        requests.append(("PUT", str(moving), {"unit_id": rooms["unit_ids"][i + 10]}))
        requests.append(("PUT", str(moving), {"check_in_date": future(60), "check_out_date": future(62)}))
    assert send_in_parallel(requests) == {200: 10, 409: 10}
    assert count_double_bookings() == 0


def test_the_database_itself_refuses_a_double_booking(rooms):
    save_reservation(rooms, start=30)
    with pytest.raises(IntegrityError, match="no_double_booking"):
        save_reservation(rooms, start=31)


def test_the_database_allows_a_guest_to_arrive_when_another_leaves(rooms):
    save_reservation(rooms, start=30)
    save_reservation(rooms, start=32)
    assert count_reservations() == 2
