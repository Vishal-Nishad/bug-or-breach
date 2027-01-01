"""Bookings that really run at the same time, each with its own database connection."""
import asyncio
import threading
import time
from collections import Counter
from contextlib import contextmanager

import httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError

from app import logins
from app.crud import crud
from app.database.database import Base, SessionLocal, engine
from app.main import app
from app.models.models import Account, Guest, Reservation, Unit
from app.utils.cache import redis_client
from tests.helpers import PASSWORD, as_staff, future


staff = {}  # the headers of somebody who may do everything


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
        staff.update(as_staff(db))
    yield ids
    clear()


def send_in_parallel(requests, resource="reservations"):
    """Send (method, path, json) requests at the same time and count the status codes. A fourth part is headers."""
    async def run():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=staff) as client:
            return await asyncio.gather(
                *(client.request(method, f"/api/v1/{resource}/{path}", json=body, headers=dict(*headers))
                  for method, path, body, *headers in requests)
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


def test_20_parallel_guests_with_the_same_email(rooms):
    """Checking first and saving after would let several requests pass the check together."""
    guest = {"name": "New Guest", "email": "new@example.com", "phone": "1234567890", "password": PASSWORD}
    assert send_in_parallel([("POST", "", guest)] * 20, resource="guests") == {200: 1, 409: 19}


def test_20_parallel_units_with_the_same_name(rooms):
    unit = {"name": "New Room", "description": "Test room", "capacity": 2}
    assert send_in_parallel([("POST", "", unit)] * 20, resource="units") == {200: 1, 409: 19}


# ---------- a rush: many more requests than threads (40) and database connections (15) ----------

def rooms_and_dates():
    """100 bookings that do not conflict."""
    return [{"unit": i % 20, "start": 30 + 10 * (i // 20)} for i in range(100)]


def sessions():
    """100 people who are signed in. Each one can log out only once."""
    with SessionLocal() as db:
        account = db.query(Account).first().id
        tokens = [logins.start_session(db, account)[0] for _ in range(100)]
        db.commit()
    return [{"Authorization": f"Bearer {token}"} for token in tokens]


# 100 requests for each endpoint. None is refused, and none is answered from the cache
RUSHES = {
    "GET /guests/": lambda rooms: [("GET", "", None)] * 100,
    "POST /guests/": lambda rooms: [
        ("POST", "", {"name": "New Guest", "email": f"new{i}@example.com", "phone": "1234567890", "password": PASSWORD})
        for i in range(100)],
    "POST /sessions/": lambda rooms: [("POST", "", {"email": "new@example.com", "password": PASSWORD})] * 100,
    "DELETE /sessions/": lambda rooms: [("DELETE", "", None, headers) for headers in sessions()],
    "POST /staff/": lambda rooms: [("POST", "", {"email": f"new{i}@example.com", "password": PASSWORD}) for i in range(100)],
    "GET /units/": lambda rooms: [("GET", f"?limit={i + 1}", None) for i in range(100)],
    "POST /units/": lambda rooms: [
        ("POST", "", {"name": f"New Room {i}", "description": "Test room", "capacity": 2}) for i in range(100)],
    "GET /reservations/": lambda rooms: [("GET", "", None)] * 100,
    "POST /reservations/": lambda rooms: [("POST", "", booking(rooms, **where)) for where in rooms_and_dates()],
    "PUT /reservations/{reservation_id}": lambda rooms: [
        ("PUT", str(save_reservation(rooms, **where)), {"check_out_date": future(where["start"] + 5)})
        for where in rooms_and_dates()],
}


@contextmanager
def slow_database(monkeypatch):
    """Every query takes 50 ms, as in a rush. And a thread waits only 10 seconds for a connection, not 30, so a failed test
    ends sooner. With 3 seconds the test failed by chance on a busy machine."""
    def wait(*_):
        time.sleep(0.05)

    monkeypatch.setattr(engine.pool, "_timeout", 10)
    event.listen(engine, "after_cursor_execute", wait)
    try:
        yield
    finally:
        event.remove(engine, "after_cursor_execute", wait)


@pytest.mark.parametrize("endpoint", RUSHES)
def test_a_rush_does_not_lock_the_app(rooms, monkeypatch, endpoint):
    """No request may wait for a thread while it keeps a connection. Then nobody can go on."""
    requests = RUSHES[endpoint](rooms)
    if endpoint == "POST /sessions/":
        logins.add_staff("new@example.com", PASSWORD)
    with slow_database(monkeypatch):
        assert send_in_parallel(requests, resource=endpoint.split("/")[1]) == {204 if "DELETE" in endpoint else 200: 100}


def test_no_connection_is_kept_while_the_app_asks_redis(rooms, monkeypatch):
    """With Redis down, each of these calls takes seconds. 15 requests would then use up all connections."""
    kept, ask_redis = [], redis_client.execute_command

    def look_first(*args, **options):
        kept.append((args[0], engine.pool.checkedout()))
        return ask_redis(*args, **options)

    monkeypatch.setattr(redis_client, "execute_command", look_first)
    with TestClient(app, headers=staff) as client:
        book = [client.post("/api/v1/reservations/", json=booking(rooms), headers={"Idempotency-Key": key}) for key in "ab"]
        read = client.get("/api/v1/units/")
        new_room = client.post("/api/v1/units/", json={"name": "New Room", "description": "Test room", "capacity": 2})
    assert [r.status_code for r in (*book, read, new_room)] == [200, 409, 200, 200]
    assert {command for command, _ in kept} >= {"GET", "SET", "SETEX", "KEYS", "DEL"}
    assert [command for command, connections in kept if connections] == []


def test_every_endpoint_is_tested_in_a_rush():
    endpoints = {f"{method} {route.path.removeprefix('/api/v1')}" for route in app.routes
                 if isinstance(route, APIRoute) and route.path.startswith("/api/") for method in route.methods}
    assert endpoints == set(RUSHES)
