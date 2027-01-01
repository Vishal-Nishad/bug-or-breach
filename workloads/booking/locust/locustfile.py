"""Users of the booking app: guests who book rooms, and the reception, which looks at guests and bookings.

Every user logs in with an account and has an address of their own, as in real life. So the events about logins look normal,
and an attack is different from them.
"""
import logging
import os
import random
from datetime import date, timedelta
from threading import Lock

from locust import HttpUser, between, task

logger = logging.getLogger(__name__)

API = "/api/v1"
PASSWORD = "load_dev_only_change_me"  # of all test users. They exist only where this script ran, and own nothing
ROOMS, GUESTS, RECEPTION = 5, 50, 5

# Shared by the users of one Locust process
_setup_lock = Lock()
_unit_ids: list[int] = []


def guest_email(i: int) -> str:
    return f"load_guest_{i}@example.com"


def reception_email(i: int) -> str:
    return f"load_reception_{i}@example.com"


class User(HttpUser):
    abstract = True
    host = "http://nginx:8080"  # through Nginx, so v1 and v2 both get traffic
    wait_time = between(1, 3)
    email = ""

    def on_start(self):
        # These addresses are reserved for tests (RFC 2544). Nginx takes them from this header only on its internal port
        self.client.headers["X-Forwarded-For"] = f"198.{random.randint(18, 19)}.{random.randint(0, 255)}.{random.randint(1, 254)}"
        with _setup_lock:
            if not _unit_ids:
                self.set_up()
        self.start_a_visit()

    def start_a_visit(self):
        """Somebody whose right password is refused tries again. Without a login, every other request would be refused too."""
        for _ in range(4):
            if self.log_in(self.email, PASSWORD):
                return
            self.wait()

    def log_in(self, email: str, password: str) -> bool:
        self.client.headers.pop("Authorization", None)
        with self.client.post(f"{API}/sessions/", json={"email": email, "password": password}, name="POST session",
                              catch_response=True) as response:
            if response.status_code == 401:
                response.success()  # a wrong password is an answer, not a failure of the app
            if response.status_code != 200:  # and not `response.ok`, which is true after `success()`
                return False
            self.client.headers["Authorization"] = f"Bearer {response.json()['token']}"
            self.guest_id = response.json()["guest_id"]
            return True

    def set_up(self):
        """Make the rooms and accounts that are missing. An earlier run, or another Locust process, may have made them."""
        self.log_in(os.environ["STAFF_EMAIL"], os.environ["STAFF_PASSWORD"])
        rooms = {f"Locust Unit {i}": {"name": f"Locust Unit {i}", "description": f"Load-test unit {i}", "capacity": 2 + i % 5}
                 for i in range(1, ROOMS + 1)}
        guests = {guest_email(i): {"name": f"Load Guest {i}", "email": guest_email(i), "phone": f"700000{i:04d}",
                                   "password": PASSWORD} for i in range(1, GUESTS + 1)}
        for i in range(1, RECEPTION + 1):
            self.create("staff", {"email": reception_email(i), "password": PASSWORD})
        for email in guests.keys() - self.find("guests", "email", guests).keys():
            self.create("guests", guests[email])
        for name in rooms.keys() - self.find("units", "name", rooms).keys():
            self.create("units", rooms[name])
        _unit_ids.extend(self.find("units", "name", rooms).values())
        logger.info("Test data ready: %s rooms", len(_unit_ids))

    def create(self, resource: str, what: dict) -> None:
        with self.client.post(f"{API}/{resource}/", json=what, name=f"Setup: create {resource}", catch_response=True) as response:
            if response.status_code == 409:
                response.success()  # it exists already

    def find(self, resource: str, key: str, wanted: dict) -> dict[str, int]:
        """The IDs of the wanted rows that exist. The API returns 100 rows at a time."""
        found, skip = {}, 0
        while len(found) < len(wanted):
            response = self.client.get(f"{API}/{resource}/?skip={skip}&limit=100", name=f"Setup: find {resource}")
            rows = response.json() if response.ok else []
            found.update({row[key]: row["id"] for row in rows if row[key] in wanted})
            if len(rows) < 100:
                break
            skip += 100
        return found


class Guest(User):
    weight = 2

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.email = guest_email(random.randint(1, GUESTS))

    @task(6)
    def my_account(self):
        self.client.get(f"{API}/guests/", name="GET guests")

    @task(6)
    def look_at_the_rooms(self):
        self.client.get(f"{API}/units/", name="GET units")

    @task(4)
    def my_bookings(self):
        self.client.get(f"{API}/reservations/", name="GET reservations")

    @task(4)
    def book(self):
        if not _unit_ids or not self.guest_id:
            return
        # Bookings stay in the database between runs, so 5 rooms fill up. With a range of
        # 6 months, over 90% were refused, and with 10 years 42% in one long run.
        first = date.today() + timedelta(days=random.randint(10, 365_000))
        last = first + timedelta(days=random.randint(1, 5))
        with self.client.post(f"{API}/reservations/", name="POST reservation", catch_response=True, json={
                "guest_id": self.guest_id, "unit_id": random.choice(_unit_ids),
                "check_in_date": first.isoformat(), "check_out_date": last.isoformat()}) as response:
            if not response.ok:
                response.failure(f"Reservation failed: {response.status_code} {response.text}")

    @task(2)
    def come_back_later(self):
        """The visit is over, and the next one starts with a login. Now and then somebody mistypes the password first."""
        self.client.delete(f"{API}/sessions/", name="DELETE session")
        if random.random() < 0.05:
            self.log_in(self.email, PASSWORD + "x")
        self.start_a_visit()


class Visitor(HttpUser):
    """Opens the start page from outside, over HTTPS, and checks the certificate like a browser. The others use the internal
    port. Only one, because Nginx allows each address 10 requests a second there."""
    fixed_count = 1
    wait_time = between(1, 2)
    host = "http://nginx:8080"

    @task
    def start_page(self):
        self.client.get("https://booking.test/", name="GET start page", verify="/certs/booking.crt",
                        headers={"Connection": "close"})  # each visit is a new connection


class Reception(User):
    """Its screen shows 20 rows at a time."""
    weight = 1

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.email = reception_email(random.randint(1, RECEPTION))

    @task(3)
    def guests(self):
        self.client.get(f"{API}/guests/?limit=20", name="GET guests")

    @task(3)
    def rooms(self):
        self.client.get(f"{API}/units/", name="GET units")

    @task(4)
    def bookings(self):
        self.client.get(f"{API}/reservations/?limit=20", name="GET reservations")
