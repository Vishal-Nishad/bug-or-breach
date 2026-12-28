"""A saved booking and its messages belong together: both exist, or neither. And no broker can make a booking fail."""
import json

import pytest
from sqlalchemy import select

from app.models.models import OutboxMessage
from app.worker import celery_app
from tests.helpers import future


@pytest.fixture
def waiting(db_session):
    """The messages that still have to be sent, the oldest first."""
    return lambda: list(db_session.scalars(select(OutboxMessage).order_by(OutboxMessage.position)))


def test_a_booking_is_saved_when_rabbitmq_is_down(client, sample_reservation_data, monkeypatch):
    """Bug 6: the guest got an error, but the room was taken by their own booking."""
    def refuse(*args, **kwargs):
        raise ConnectionError("RabbitMQ is down")

    monkeypatch.setattr(celery_app, "send_task", refuse)
    assert client.post("/api/v1/reservations/", json=sample_reservation_data).status_code == 200


def test_a_booking_leaves_an_email_and_an_event(client, sample_reservation_data, waiting):
    booking = client.post("/api/v1/reservations/", json=sample_reservation_data).json()
    email, event = sorted(waiting(), key=lambda m: m.destination != "emails")

    assert email.destination == "emails"
    assert email.body["to_email"] == "test@example.com"
    assert email.body["context"]["reservation_id"] == booking["id"]
    assert email.body["context"]["check_in_date"] == sample_reservation_data["check_in_date"]

    assert (event.destination, event.key) == ("bookings.events", str(booking["id"]))
    assert event.body["id"] == str(event.id)  # a receiver uses it to ignore repeats
    assert event.body["type"] == "bugorbreach.booking.created.v1"
    assert event.body["data"] == {
        "reservation_id": booking["id"], "status": "active", "app_version": "v1", **sample_reservation_data}


def test_the_event_has_no_names_or_addresses(client, sample_reservation_data, waiting):
    """Kafka keeps the events for weeks, so only IDs may be in them."""
    client.post("/api/v1/reservations/", json=sample_reservation_data)
    event = next(m for m in waiting() if m.destination == "bookings.events")
    assert "example.com" not in json.dumps(event.body) and "Test Guest" not in json.dumps(event.body)


def test_a_moved_booking_leaves_an_event_but_no_email(client, sample_reservation_data, waiting):
    booking = client.post("/api/v1/reservations/", json=sample_reservation_data).json()
    before = len(waiting())
    assert client.put(f"/api/v1/reservations/{booking['id']}", json={"check_out_date": future(35)}).status_code == 200
    new, = waiting()[before:]
    assert (new.destination, new.key) == ("bookings.events", str(booking["id"]))
    assert new.body["type"] == "bugorbreach.booking.changed.v1"
    assert new.body["data"]["check_out_date"] == future(35)


def test_a_refused_booking_leaves_no_message(client, sample_reservation_data, waiting):
    client.post("/api/v1/reservations/", json=sample_reservation_data)
    before = len(waiting())
    assert client.post("/api/v1/reservations/", json=sample_reservation_data).status_code == 409
    assert client.post("/api/v1/reservations/", json={**sample_reservation_data, "unit_id": 999999}).status_code == 404
    assert len(waiting()) == before
