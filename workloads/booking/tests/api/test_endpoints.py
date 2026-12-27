from celery.backends.base import DisabledBackend
from fastapi.testclient import TestClient

from app.main import app
from app.models.models import Reservation
from app.worker import celery_app
from tests.helpers import future

def test_create_guest(client, sample_guest_data):
    response = client.post("/api/v1/guests/", json=sample_guest_data)
    assert response.status_code == 200
    data = response.json()
    assert data["name"] == sample_guest_data["name"]
    assert data["email"] == sample_guest_data["email"]
    assert data["phone"] == sample_guest_data["phone"]

def test_get_guests(client, sample_guest_data):
    # Primero creamos un guest
    client.post("/api/v1/guests/", json=sample_guest_data)
    
    response = client.get("/api/v1/guests/")
    assert response.status_code == 200
    data = response.json()
    assert len(data) > 0
    assert data[0]["name"] == sample_guest_data["name"]

def test_create_unit(client, sample_unit_data):
    response = client.post("/api/v1/units/", json=sample_unit_data)
    assert response.status_code == 200
    data = response.json()
    assert data["name"] == sample_unit_data["name"]
    assert data["description"] == sample_unit_data["description"]
    assert data["capacity"] == sample_unit_data["capacity"]

def test_get_units(client, sample_unit_data):
    # Primero creamos una unit
    client.post("/api/v1/units/", json=sample_unit_data)
    
    response = client.get("/api/v1/units/")
    assert response.status_code == 200
    data = response.json()
    assert len(data) > 0
    assert data[0]["name"] == sample_unit_data["name"]

def test_create_reservation(client, sample_reservation_data):
    response = client.post("/api/v1/reservations/", json=sample_reservation_data)
    assert response.status_code == 200
    data = response.json()
    assert data["guest_id"] == sample_reservation_data["guest_id"]
    assert data["unit_id"] == sample_reservation_data["unit_id"]
    assert data["check_in_date"] == sample_reservation_data["check_in_date"]
    assert data["check_out_date"] == sample_reservation_data["check_out_date"]

def test_get_reservations(client, sample_reservation_data):
    # Primero creamos una reserva
    client.post("/api/v1/reservations/", json=sample_reservation_data)
    
    response = client.get("/api/v1/reservations/")
    assert response.status_code == 200
    data = response.json()
    assert len(data) > 0
    assert data[0]["guest_id"] == sample_reservation_data["guest_id"]

def test_update_reservation(client, sample_reservation_data):
    # Primero creamos una reserva
    response = client.post("/api/v1/reservations/", json=sample_reservation_data)
    reservation_id = response.json()["id"]
    
    # Actualizamos la reserva
    update_data = {
        "check_in_date": future(40),
        "check_out_date": future(45)
    }
    response = client.put(f"/api/v1/reservations/{reservation_id}", json=update_data)
    assert response.status_code == 200
    data = response.json()
    assert data["check_in_date"] == update_data["check_in_date"]
    assert data["check_out_date"] == update_data["check_out_date"]

def test_overlapping_reservation(client, sample_reservation_data):
    # Primero creamos una reserva
    response = client.post("/api/v1/reservations/", json=sample_reservation_data)
    assert response.status_code == 200, f"Failed to create first reservation: {response.json()}"
    
    # Verificamos que la reserva se creó correctamente
    data = response.json()
    assert data["guest_id"] == sample_reservation_data["guest_id"]
    assert data["unit_id"] == sample_reservation_data["unit_id"]
    assert data["check_in_date"] == sample_reservation_data["check_in_date"]
    assert data["check_out_date"] == sample_reservation_data["check_out_date"]
    
    # Intentamos crear una reserva que se solapa
    overlapping_data = {
        "guest_id": sample_reservation_data["guest_id"],
        "unit_id": sample_reservation_data["unit_id"],
        "check_in_date": future(32),
        "check_out_date": future(36)
    }
    response = client.post("/api/v1/reservations/", json=overlapping_data)
    assert response.status_code == 409
    body = response.json()
    assert body["success"] is False
    assert body["message"] == "Unit is already reserved for these dates"


def test_unknown_unit_returns_404(client, sample_reservation_data):
    response = client.post("/api/v1/reservations/", json={**sample_reservation_data, "unit_id": 999999})
    assert response.status_code == 404
    assert response.json()["message"] == "Unit not found"


def test_invalid_input_returns_422(client):
    response = client.post("/api/v1/guests/", json={"name": "A"})
    assert response.status_code == 422
    assert response.json()["error_type"] == "VALIDATION_ERROR"


def test_unexpected_error_returns_500_as_json(client, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("secret detail")

    monkeypatch.setattr("app.crud.crud.get_guests", broken)
    response = TestClient(app, raise_server_exceptions=False).get("/api/v1/guests/")
    assert response.status_code == 500
    assert response.json()["error_type"] == "INTERNAL_SERVER_ERROR"
    assert "secret detail" not in response.text


def test_booking_queues_one_confirmation_email(client, sample_reservation_data, sent_tasks):
    response = client.post("/api/v1/reservations/", json=sample_reservation_data)
    assert response.status_code == 200
    assert [name for name, _ in sent_tasks] == ["send_reservation_email"]


def test_task_results_are_not_stored():
    """With a result store in Redis, a booking hangs when Redis is down.

    Celery also reads CELERY_RESULT_BACKEND by itself, so this fails if it comes back in Compose.
    """
    assert isinstance(celery_app.backend, DisabledBackend)


def test_moving_onto_another_booking_returns_409(client, sample_reservation_data):
    client.post("/api/v1/reservations/", json=sample_reservation_data)
    other = {**sample_reservation_data, "check_in_date": future(60), "check_out_date": future(62)}
    other_id = client.post("/api/v1/reservations/", json=other).json()["id"]

    response = client.put(f"/api/v1/reservations/{other_id}", json={"check_in_date": future(32)})
    assert response.status_code == 409


def test_updating_an_unknown_reservation_returns_404(client):
    response = client.put("/api/v1/reservations/999999", json={"check_in_date": future(30)})
    assert response.status_code == 404


def test_update_cannot_put_check_in_after_check_out(client, sample_reservation_data):
    """Only one date is sent, so it must be checked against the saved one."""
    reservation_id = client.post("/api/v1/reservations/", json=sample_reservation_data).json()["id"]
    response = client.put(f"/api/v1/reservations/{reservation_id}", json={"check_in_date": future(50)})
    assert response.status_code == 400


def test_guest_can_arrive_on_the_day_another_leaves(client, sample_reservation_data):
    client.post("/api/v1/reservations/", json=sample_reservation_data)  # days 30 to 34
    after = {**sample_reservation_data, "check_in_date": future(34), "check_out_date": future(36)}
    before = {**sample_reservation_data, "check_in_date": future(28), "check_out_date": future(30)}
    assert client.post("/api/v1/reservations/", json=after).status_code == 200
    assert client.post("/api/v1/reservations/", json=before).status_code == 200


def test_sharing_one_night_is_still_refused(client, sample_reservation_data):
    client.post("/api/v1/reservations/", json=sample_reservation_data)  # last night is day 33
    last_night = {**sample_reservation_data, "check_in_date": future(33), "check_out_date": future(34)}
    assert client.post("/api/v1/reservations/", json=last_night).status_code == 409


def test_moving_to_the_day_another_guest_leaves(client, sample_reservation_data):
    client.post("/api/v1/reservations/", json=sample_reservation_data)
    other = {**sample_reservation_data, "check_in_date": future(60), "check_out_date": future(62)}
    other_id = client.post("/api/v1/reservations/", json=other).json()["id"]
    response = client.put(f"/api/v1/reservations/{other_id}", json={"check_in_date": future(34)})
    assert response.status_code == 200


def test_guest_with_an_existing_email_returns_409(client, sample_guest_data):
    client.post("/api/v1/guests/", json=sample_guest_data)
    response = client.post("/api/v1/guests/", json={**sample_guest_data, "name": "Someone Else"})
    assert response.status_code == 409
    assert response.json()["message"] == "A guest with this email already exists"


def test_unit_with_an_existing_name_returns_409(client, sample_unit_data):
    client.post("/api/v1/units/", json=sample_unit_data)
    response = client.post("/api/v1/units/", json={**sample_unit_data, "capacity": 4})
    assert response.status_code == 409
    assert response.json()["message"] == "A unit with this name already exists"


def save_booking(db_session, booking, check_in, check_out):
    """Insert straight into the database, because the API refuses dates in the past."""
    reservation = Reservation(**{**booking, "check_in_date": future(check_in), "check_out_date": future(check_out)})
    db_session.add(reservation)
    db_session.commit()
    return reservation.id


def test_old_bookings_can_still_be_listed(client, db_session, sample_reservation_data):
    old_id = save_booking(db_session, sample_reservation_data, -5, -2)
    response = client.get("/api/v1/reservations/")
    assert response.status_code == 200
    assert [r["id"] for r in response.json()] == [old_id]


def test_a_new_booking_in_the_past_is_refused(client, sample_reservation_data):
    past = {**sample_reservation_data, "check_in_date": future(-1), "check_out_date": future(2)}
    assert client.post("/api/v1/reservations/", json=past).status_code == 422


def test_a_guest_who_already_arrived_can_stay_longer(client, db_session, sample_reservation_data):
    stay_id = save_booking(db_session, sample_reservation_data, -1, 2)
    # The client may send the unchanged check-in date too
    body = {"check_in_date": future(-1), "check_out_date": future(4)}
    response = client.put(f"/api/v1/reservations/{stay_id}", json=body)
    assert response.status_code == 200
    assert response.json()["check_out_date"] == future(4)


def test_a_booking_cannot_be_moved_into_the_past(client, db_session, sample_reservation_data):
    booking_id = save_booking(db_session, sample_reservation_data, 30, 34)
    response = client.put(f"/api/v1/reservations/{booking_id}", json={"check_in_date": future(-3)})
    assert response.status_code == 400
    assert response.json()["message"] == "check_in_date cannot be in the past"
    db_session.expire_all()
    assert db_session.get(Reservation, booking_id).check_in_date.isoformat() == future(30)
