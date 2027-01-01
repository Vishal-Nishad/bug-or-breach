"""Bug 4: anyone could read all guests. Now the app asks who you are, and gives you only what is yours."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select, text, update

from app import logins, suspend
from app.main import app
from app.models.models import Account, LoginSession, OutboxMessage, Reservation, Unit
from tests.helpers import PASSWORD, future, sign_in

# Everybody may look at the rooms, make an account and log in. Everything else needs a login
PUBLIC = {("GET", "/api/v1/units/"), ("POST", "/api/v1/guests/"), ("POST", "/api/v1/sessions/")}

ENDPOINTS = sorted((method, route.path) for route in app.routes
                   if isinstance(route, APIRoute) and route.path.startswith("/api/") for method in route.methods)


@pytest.fixture
def guests(nobody):
    """Two guests with an account. Each one is a client of its own, which is signed in."""
    def register(name):
        guest = {"name": name, "email": f"{name.lower()}@example.com", "phone": "1234567890", "password": PASSWORD}
        id = nobody.post("/api/v1/guests/", json=guest).json()["id"]
        return id, sign_in(nobody, guest["email"])
    return register("Alice"), register("Bob")


@pytest.fixture
def room(db_session):
    unit = Unit(name="Room", description="Test room", capacity=2)
    db_session.add(unit)
    db_session.commit()
    return unit.id


def stay(guest_id, room, start=30):
    return {"guest_id": guest_id, "unit_id": room, "check_in_date": future(start), "check_out_date": future(start + 2)}


# ---------- without a login ----------

@pytest.mark.parametrize("method, path", [e for e in ENDPOINTS if e not in PUBLIC])
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic YTpi"}])
def test_every_other_endpoint_needs_a_login(nobody, method, path, headers):
    """It goes through all endpoints that exist, so a new one cannot be forgotten."""
    response = nobody.request(method, path.replace("{reservation_id}", "1"), headers=headers, json={})
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.json()["message"] == "Please log in"


def test_everybody_can_look_at_the_rooms(nobody, room):
    assert [u["id"] for u in nobody.get("/api/v1/units/").json()] == [room]


# ---------- a guest ----------

def test_a_guest_sees_only_themselves(guests):
    (alice, as_alice), (bob, as_bob) = guests
    assert [g["id"] for g in as_alice.get("/api/v1/guests/").json()] == [alice]
    assert [g["id"] for g in as_bob.get("/api/v1/guests/").json()] == [bob]


def test_a_guest_sees_only_their_own_bookings(guests, room):
    (alice, as_alice), (bob, as_bob) = guests
    booked = as_alice.post("/api/v1/reservations/", json=stay(alice, room)).json()
    assert as_alice.get("/api/v1/reservations/").json() == [booked]
    assert as_bob.get("/api/v1/reservations/").json() == []


def test_a_guest_cannot_change_the_booking_of_another(guests, room, db_session):
    """The answer is the same as for a booking that does not exist. So nobody can find out which IDs are real."""
    (alice, as_alice), (bob, as_bob) = guests
    booked = as_alice.post("/api/v1/reservations/", json=stay(alice, room)).json()["id"]
    answers = [as_bob.put(f"/api/v1/reservations/{id}", json={"check_out_date": future(40)}) for id in (booked, 999999)]
    assert [(a.status_code, a.json()["message"]) for a in answers] == [(404, "Reservation not found")] * 2
    db_session.expire_all()
    assert db_session.get(Reservation, booked).check_out_date.isoformat() == future(32)


def test_a_guest_cannot_book_for_another(guests, room, db_session):
    (alice, as_alice), (bob, as_bob) = guests
    assert as_bob.post("/api/v1/reservations/", json=stay(alice, room)).status_code == 403
    assert db_session.query(Reservation).count() == 0


def test_a_guest_cannot_give_a_booking_to_another(guests, room):
    (alice, as_alice), (bob, _) = guests
    booked = as_alice.post("/api/v1/reservations/", json=stay(alice, room)).json()["id"]
    assert as_alice.put(f"/api/v1/reservations/{booked}", json={"guest_id": bob}).status_code == 403
    assert as_alice.put(f"/api/v1/reservations/{booked}", json={"guest_id": alice}).status_code == 200


@pytest.mark.parametrize("path, body", [
    ("units", {"name": "New Room", "description": "Test room", "capacity": 2}),
    ("staff", {"email": "me@example.com", "password": PASSWORD}),
])
def test_only_staff_can_add_rooms_and_staff(guests, client, path, body):
    (_, as_alice), _ = guests
    assert as_alice.post(f"/api/v1/{path}/", json=body).status_code == 403
    assert client.post(f"/api/v1/{path}/", json=body).status_code == 200


def test_a_guest_cannot_get_the_receipt_of_another(guests, room):
    """The key for a safe repeat comes from the client. With the same key, Bob got the saved answer for Alice."""
    (alice, as_alice), (bob, as_bob) = guests
    key = {"Idempotency-Key": "1"}
    hers = as_alice.post("/api/v1/reservations/", json=stay(alice, room), headers=key).json()
    his = as_bob.post("/api/v1/reservations/", json=stay(bob, room, start=60), headers=key).json()
    assert (hers["guest_id"], his["guest_id"]) == (alice, bob)
    assert as_alice.post("/api/v1/reservations/", json=stay(alice, room), headers=key).json() == hers


# ---------- staff ----------

def test_staff_see_everybody(client, guests, room):
    (alice, as_alice), (bob, _) = guests
    booked = as_alice.post("/api/v1/reservations/", json=stay(alice, room)).json()
    assert [g["id"] for g in client.get("/api/v1/guests/").json()] == [alice, bob]
    assert client.get("/api/v1/reservations/").json() == [booked]


@pytest.mark.parametrize("path", ["guests", "units", "reservations"])
@pytest.mark.parametrize("page", ["limit=101", "limit=0", "limit=-1", "skip=-1", "limit=1000000"])
def test_nobody_gets_everything_at_once(client, path, page):
    """One request returned 500 guests. And a negative number gave HTTP 500."""
    assert client.get(f"/api/v1/{path}/?{page}").status_code == 422


def test_the_pages_have_every_row_once(client, room, db_session):
    """Without an order, Postgres may show a row on two pages and another one never. It really moves changed rows."""
    guest = client.post("/api/v1/guests/", json={"name": "Test Guest", "email": "test@example.com", "phone": "1234567890",
                                                 "password": PASSWORD}).json()["id"]
    ids = [client.post("/api/v1/reservations/", json=stay(guest, room, start=30 + 10 * i)).json()["id"] for i in range(6)]
    client.put(f"/api/v1/reservations/{ids[0]}", json={"check_out_date": future(33)})
    pages = [client.get(f"/api/v1/reservations/?skip={skip}&limit=2").json() for skip in (0, 2, 4)]
    assert [r["id"] for page in pages for r in page] == ids


# ---------- passwords and sessions ----------

def test_the_answer_does_not_say_what_was_wrong(nobody, guests, monkeypatch):
    """The same words, and the same work, so that the time does not say it either."""
    checked = []
    check = logins.is_right
    monkeypatch.setattr(logins, "is_right", lambda *args: checked.append(args[0]) or check(*args))
    answers = [nobody.post("/api/v1/sessions/", json={"email": email, "password": "wrong password"})
               for email in ("alice@example.com", "nobody@example.com")]
    assert [(a.status_code, a.json()["message"]) for a in answers] == [(401, "The email or the password is wrong")] * 2
    assert len(checked) == 2 and all(hash.startswith("$argon2id$") for hash in checked)


def test_big_and_small_letters_in_the_email_do_not_matter(nobody, guests):
    assert nobody.post("/api/v1/sessions/", json={"email": "ALICE@example.com", "password": PASSWORD}).status_code == 200
    again = {"name": "Not Alice", "email": "Alice@Example.com", "phone": "1234567890", "password": PASSWORD}
    assert nobody.post("/api/v1/guests/", json=again).status_code == 409


def test_a_short_password_is_refused(nobody):
    guest = {"name": "Alice", "email": "alice@example.com", "phone": "1234567890", "password": "12345678901"}
    response = nobody.post("/api/v1/guests/", json=guest)
    assert response.status_code == 422 and "12345678901" not in response.text


def test_after_the_logout_the_token_is_worth_nothing(nobody, guests):
    (_, as_alice), _ = guests
    elsewhere = sign_in(nobody, "alice@example.com")
    assert as_alice.delete("/api/v1/sessions/").status_code == 204
    assert as_alice.get("/api/v1/guests/").status_code == 401
    assert elsewhere.get("/api/v1/guests/").status_code == 200  # her phone stays logged in


def test_a_session_ends_after_some_hours(guests, nobody, db_session):
    (_, as_alice), _ = guests
    db_session.execute(update(LoginSession).values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    db_session.commit()
    assert as_alice.get("/api/v1/guests/").status_code == 401
    sign_in(nobody, "alice@example.com")  # this also removes her old one
    assert len(db_session.scalars(select(LoginSession)).all()) == 2


def test_the_database_has_no_password_and_no_token(guests, db_session):
    (_, as_alice), _ = guests
    saved = " ".join(str(row) for table in ("accounts", "sessions", "guests", "outbox")
                     for row in db_session.execute(text(f"SELECT * FROM {table}")))
    assert PASSWORD not in saved
    assert as_alice.headers["Authorization"].removeprefix("Bearer ") not in saved


def test_the_log_has_no_password_no_token_and_no_email(guests, nobody, log_lines, monkeypatch):
    nobody.post("/api/v1/sessions/", json={"email": "alice@example.com", "password": "wrong password"})
    as_alice = sign_in(nobody, "alice@example.com")

    def broken(*args, **kwargs):
        raise RuntimeError("broken")
    monkeypatch.setattr("app.logins.start_session", broken)
    with pytest.raises(RuntimeError):
        sign_in(nobody, "alice@example.com")
    log = json.dumps(log_lines)
    assert "broken" in log
    for secret in (PASSWORD, "wrong password", "alice@example.com", as_alice.headers["Authorization"][7:], "$argon2id$"):
        assert secret not in log


def test_an_error_of_the_database_does_not_show_the_values(db_session):
    """SQLAlchemy writes all values of a failed statement into its error, and the error goes into the log."""
    with pytest.raises(Exception) as error:
        db_session.execute(text("INSERT INTO accounts (email, password_hash) VALUES (:email, :hash)"),
                           {"email": "alice@example.com", "hash": "$argon2id$secret"})
    assert "[SQL parameters hidden" in str(error.value) and "secret" not in str(error.value).split("DETAIL")[0]


# ---------- the first person of the staff comes from the settings ----------

FIRST = "boss@example.com"


def test_the_first_staff_account_comes_from_the_settings(nobody, db_session):
    for _ in range(2):  # every start of the app does it
        logins.ensure_first_staff(FIRST, PASSWORD)
    assert [(a.email, a.role) for a in db_session.scalars(select(Account))] == [(FIRST, "staff")]
    assert sign_in(nobody, FIRST).get("/api/v1/guests/").status_code == 200


def test_a_new_password_in_the_settings_ends_the_old_sessions(nobody, db_session):
    logins.ensure_first_staff(FIRST, PASSWORD)
    old = sign_in(nobody, FIRST)
    logins.ensure_first_staff(FIRST, "another good password")
    assert old.get("/api/v1/guests/").status_code == 401
    assert nobody.post("/api/v1/sessions/", json={"email": FIRST, "password": PASSWORD}).status_code == 401
    assert sign_in(nobody, FIRST, "another good password").get("/api/v1/guests/").status_code == 200


def test_a_guest_does_not_become_staff_because_of_the_settings(nobody, guests):
    logins.ensure_first_staff("alice@example.com", "another good password")
    as_alice = sign_in(nobody, "alice@example.com")
    assert len(as_alice.get("/api/v1/guests/").json()) == 1


def test_an_account_without_a_guest_cannot_be_a_guest_account(db_session):
    """Otherwise a mistake in the code could make an account that sees everything."""
    with pytest.raises(Exception, match="guest_or_staff"):
        db_session.add(Account(email="x@example.com", role="guest", password_hash="x"))
        db_session.commit()


# ---------- events: security.logins ----------

@pytest.fixture
def login_events(db_session):
    return lambda: [m for m in db_session.scalars(select(OutboxMessage).order_by(OutboxMessage.position))
                    if m.destination == "security.logins"]


def test_every_try_to_log_in_leaves_an_event(nobody, guests, login_events, db_session):
    before = len(login_events())
    for email, password in [("alice@example.com", "wrong password"), ("Alice@example.com", PASSWORD), ("x@example.com", "wrong password")]:
        nobody.post("/api/v1/sessions/", json={"email": email, "password": password}, headers={"X-Real-IP": "198.18.0.7"})
    events = login_events()[before:]
    wrong, right, unknown = (e.body["data"] for e in events)
    assert [e.body["type"] for e in events] == ["bugorbreach.login.attempted.v1"] * 3
    assert [d["outcome"] for d in (wrong, right, unknown)] == ["failed", "succeeded", "failed"]
    assert {d["app_version"] for d in (wrong, right, unknown)} == {"v1"}
    # The same person and the same address can be recognized, also without knowing who and where
    assert wrong["account"] == right["account"] != unknown["account"]
    assert wrong["source"] == right["source"] == unknown["source"]
    alice = db_session.scalars(select(Account.id).where(Account.email == "alice@example.com")).one()
    assert (wrong["account_id"], right["account_id"], "account_id" in unknown) == (alice, alice, False)
    assert [e.key for e in events] == [d["account"] for d in (wrong, right, unknown)]  # the tries for one account stay in order


def test_a_login_event_has_no_email_and_no_address(nobody, guests, login_events):
    nobody.post("/api/v1/sessions/", json={"email": "alice@example.com", "password": PASSWORD},
                headers={"X-Real-IP": "198.18.0.7"})
    saved = json.dumps([e.body for e in login_events()])
    assert "example.com" not in saved and "198.18" not in saved and PASSWORD not in saved


def test_the_hash_in_an_event_needs_our_key(monkeypatch):
    """There are only 4 billion addresses, so without a key anybody could try them all and find the right one."""
    ours = logins.pseudonym("198.18.0.7")
    monkeypatch.setattr(logins, "HASH_KEY", b"another key")
    assert logins.pseudonym("198.18.0.7") != ours


# ---------- who read how much ----------

def test_the_log_says_who_read_how_many_records(client, guests, room, log_lines):
    (alice, as_alice), _ = guests
    as_alice.post("/api/v1/reservations/", json=stay(alice, room))
    del log_lines[:]
    for who, path in ((client, "guests"), (client, "reservations"), (as_alice, "guests"), (as_alice, "units")):
        assert who.get(f"/api/v1/{path}/").status_code == 200
    lines = [(line["path"].split("/")[3], line.get("account_id"), line.get("records")) for line in log_lines if "path" in line]
    staff, hers = lines[0][1], lines[2][1]
    assert lines == [("guests", staff, 2), ("reservations", staff, 1), ("guests", hers, 1), ("units", None, None)]
    assert staff != hers and "alice" not in json.dumps(log_lines).lower()


# ---------- closing an account ----------

def test_a_closed_account_is_out_at_once_and_can_come_back(nobody, guests, db_session, capsys, monkeypatch):
    (alice, as_alice), (_, as_bob) = guests
    account = db_session.scalars(select(Account.id).where(Account.guest_id == alice)).one()

    def run(*arguments):
        monkeypatch.setattr("sys.argv", ["suspend", *map(str, arguments)])
        suspend.main()
        return capsys.readouterr().out
    assert "closed" in run(account)
    assert as_alice.get("/api/v1/guests/").status_code == 401 and as_bob.get("/api/v1/guests/").status_code == 200
    right, wrong = (nobody.post("/api/v1/sessions/", json={"email": "alice@example.com", "password": p}) for p in (PASSWORD, "wrong"))
    # An attacker does not learn that the password was right
    assert right.status_code == wrong.status_code == 401 and right.json()["message"] == wrong.json()["message"]
    outcome = db_session.scalars(select(OutboxMessage).where(OutboxMessage.destination == "security.logins")).all()
    assert [m.body["data"]["outcome"] for m in outcome[-2:]] == ["failed", "failed"]

    assert "open again" in run(account, "--undo")
    assert as_alice.get("/api/v1/guests/").status_code == 401  # the old session stays closed
    assert sign_in(nobody, "alice@example.com").get("/api/v1/guests/").status_code == 200


def test_closing_an_account_that_does_not_exist_is_an_error(nobody, monkeypatch):
    monkeypatch.setattr("sys.argv", ["suspend", "999999"])
    with pytest.raises(SystemExit, match="no account 999999"):
        suspend.main()
