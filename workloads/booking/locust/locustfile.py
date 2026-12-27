
from locust import HttpUser, task, between
from datetime import date, timedelta
from threading import Lock
from typing import Any
import logging
import os
import random

# ---------------------------------------------------------
# Configuration
# ---------------------------------------------------------

# /locust is mounted read-only in Docker.
# /tmp is writable inside the Locust container.
LOG_DIR = "/tmp/locust/logs"
os.makedirs(LOG_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler(
            f"{LOG_DIR}/locust_test.log",
            encoding="utf-8",
        ),
        logging.StreamHandler(),
    ],
)

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v1"

# Shared by users within a Locust process.
# Each Locust worker process has its own copy.
_setup_lock = Lock()
_setup_complete = False
_shared_guest_ids: list[int] = []
_shared_unit_ids: list[int] = []


def response_id(response) -> int | None:
    """Extract an integer ID from a successful API response."""
    try:
        data = response.json()
        value = data.get("id") if isinstance(data, dict) else None
        return int(value) if value is not None else None
    except (ValueError, TypeError, AttributeError):
        return None


class ReservationUser(HttpUser):
    host = "http://nginx:8080"  # through Nginx, so v1 and v2 both get traffic
    wait_time = between(1, 3)

    def on_start(self):
        """Prepare shared test data once per Locust worker process."""
        global _setup_complete

        with _setup_lock:
            if not _setup_complete:
                self._initialize_shared_data()
                _setup_complete = True

        # Each simulated user uses the data created by setup.
        self.guest_ids = list(_shared_guest_ids)
        self.unit_ids = list(_shared_unit_ids)

        if not self.guest_ids or not self.unit_ids:
            logger.warning(
                "No usable guests or units. "
                "Check the API payloads and endpoint responses."
            )

    def _initialize_shared_data(self):
        """Make sure the test units and guests exist, then remember their IDs."""
        units = {
            f"Locust Unit {i}": {
                "name": f"Locust Unit {i}",
                "description": f"Load-test unit {i}",
                "capacity": random.randint(2, 6),
            }
            for i in range(1, 6)
        }
        guests = {
            f"locust_guest_{i}@example.com": {
                "name": f"Locust Guest {i}",
                "email": f"locust_guest_{i}@example.com",
                "phone": f"700000{i:04d}",
            }
            for i in range(1, 11)
        }
        _shared_unit_ids.extend(self._find_or_create("units", "name", units))
        _shared_guest_ids.extend(self._find_or_create("guests", "email", guests))

        logger.info(
            "Test data ready: %s units, %s guests",
            len(_shared_unit_ids),
            len(_shared_guest_ids),
        )

    def _find_or_create(self, resource, key, wanted) -> list[int]:
        """Reuse what an earlier run created. `wanted` maps a unique name or email to its data."""
        missing = wanted.keys() - self._find_ids(resource, key, wanted).keys()
        for name in missing:
            with self.client.post(
                f"{API_PREFIX}/{resource}/",
                json=wanted[name],
                name=f"Setup: create {resource}",
                catch_response=True,
            ) as response:
                if response.status_code == 409:
                    response.success()  # another Locust worker was faster
        return list(self._find_ids(resource, key, wanted).values())

    def _find_ids(self, resource, key, wanted) -> dict[str, int]:
        """The IDs of the wanted rows that exist. The API returns 100 rows at a time."""
        found = {}
        skip = 0
        while len(found) < len(wanted):
            response = self.client.get(
                f"{API_PREFIX}/{resource}/?skip={skip}&limit=100",
                name=f"Setup: find {resource}",
            )
            rows = response.json() if response.ok else []
            found.update({row[key]: row["id"] for row in rows if row[key] in wanted})
            if len(rows) < 100:
                break
            skip += 100
        return found

    @task(3)
    def list_guests(self):
        """Exercise the guest-list endpoint."""
        self.client.get(
            f"{API_PREFIX}/guests/",
            name="GET guests",
        )

    @task(3)
    def list_units(self):
        """Exercise the unit-list endpoint."""
        self.client.get(
            f"{API_PREFIX}/units/",
            name="GET units",
        )

    @task(2)
    def create_reservation(self):
        """Create one reservation per task invocation."""
        if not self.guest_ids or not self.unit_ids:
            return

        guest_id = random.choice(self.guest_ids)
        unit_id = random.choice(self.unit_ids)

        # Bookings stay in the database between runs, so 5 rooms fill up. With a range of
        # 6 months, over 90% were refused, and with 10 years 42% in one long run.
        check_in_date = date.today() + timedelta(
            days=random.randint(10, 365_000)
        )
        check_out_date = check_in_date + timedelta(
            days=random.randint(1, 5)
        )

        payload = {
            "guest_id": guest_id,
            "unit_id": unit_id,
            "check_in_date": check_in_date.isoformat(),
            "check_out_date": check_out_date.isoformat(),
            "adults": random.randint(1, 4),
            "children": random.randint(0, 3),
        }

        with self.client.post(
            f"{API_PREFIX}/reservations/",
            json=payload,
            name="POST reservation",
            catch_response=True,
        ) as response:
            if response.status_code not in (200, 201):
                response.failure(
                    f"Reservation failed: "
                    f"{response.status_code} {response.text}"
                )
                return

            reservation_id = response_id(response)
            if reservation_id is None:
                response.failure(
                    "Reservation response did not contain an integer 'id'"
                )
                return

            logger.info(
                "Created reservation id=%s unit_id=%s guest_id=%s",
                reservation_id,
                unit_id,
                guest_id,
            )

    @task(2)
    def list_reservations(self):
        """Exercise the reservation-list endpoint."""
        self.client.get(
            f"{API_PREFIX}/reservations/",
            name="GET reservations",
        )


__all__ = ["ReservationUser"]
