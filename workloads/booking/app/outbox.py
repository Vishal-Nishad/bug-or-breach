"""Messages that must not get lost: the confirmation emails and the booking events.

A database and a message broker cannot commit together. So the message is saved in the same transaction as the booking,
and `relay.py` sends it afterwards. No request of a user ever waits for a broker.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.models.models import Guest, OutboxMessage, Reservation, Unit
from app.version import VERSION

EMAILS = "emails"             # RabbitMQ: a job that one worker does once
BOOKINGS = "bookings.events"  # Kafka: a history that many can read, and read again


def add_event(db: Session, what: str, reservation: Reservation) -> None:
    """`what` is created or changed. Only IDs, no names or addresses, because Kafka keeps the events for weeks.
    The format is in contracts/events.asyncapi.yaml."""
    id = uuid.uuid4()
    db.add(OutboxMessage(id=id, destination=BOOKINGS, key=str(reservation.id), body={
        "specversion": "1.0",
        "id": str(id),
        "source": "/booking",
        "type": f"bugorbreach.booking.{what}.v1",
        "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "datacontenttype": "application/json",
        "data": {
            "reservation_id": reservation.id,
            "guest_id": reservation.guest_id,
            "unit_id": reservation.unit_id,
            "check_in_date": reservation.check_in_date.isoformat(),
            "check_out_date": reservation.check_out_date.isoformat(),
            "status": reservation.status,
            "app_version": VERSION,
        },
    }))


def add_confirmation_email(db: Session, reservation: Reservation, guest: Guest, unit: Unit) -> None:
    db.add(OutboxMessage(destination=EMAILS, key=str(reservation.id), body={
        "to_email": guest.email,
        "subject": "Reservation Confirmation",
        "template_name": "reservation_confirmation",
        "context": {
            "guest_name": guest.name,
            "unit_name": unit.name,
            "check_in_date": reservation.check_in_date.isoformat(),
            "check_out_date": reservation.check_out_date.isoformat(),
            "reservation_id": reservation.id,
        },
    }))
