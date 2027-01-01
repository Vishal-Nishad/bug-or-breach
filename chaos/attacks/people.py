"""Attacks on our own demo app, by people who do not exist. chaos/break.py runs this inside Docker.

    takeover   somebody has a list of emails and passwords that were stolen from another website, and tries them all here
    copy       somebody has the password of one receptionist, and copies all guests and bookings

The target is the name of our Nginx inside the network of this project. There is no option for another one.
"""
import json
import random
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

TARGET = "http://nginx:8080/api/v1"
PASSWORD = "load_dev_only_change_me"  # of all test users, see workloads/booking/locust/locustfile.py
STRANGERS = ["203.0.113.21", "203.0.113.22", "203.0.113.23"]  # addresses for examples (RFC 5737), so they belong to nobody


def ask(address: str, path: str, token: str = "", body: dict | None = None):
    """The answer, or nothing if the app refuses. Our Nginx takes the address from this header only on its internal port."""
    headers = {"X-Forwarded-For": address, "Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    request = urllib.request.Request(TARGET + path, json.dumps(body).encode() if body else None, headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return json.load(answer)
    except (urllib.error.HTTPError, OSError):
        return None


def stolen_list(emails: int = 1000, ours: int = 40, right: int = 20) -> list[tuple[str, str]]:
    """Most of these people have no account here. Some have one, and half of them use the same password on both websites."""
    known = [(f"load_guest_{n}@example.com", PASSWORD if n <= right else f"other-password-{n}") for n in range(1, ours + 1)]
    found = known + [(f"person_{n}@example.com", f"their-password-{n}") for n in range(emails - ours)]
    random.Random(7).shuffle(found)
    return found


def takeover(until: float, tries_per_second: int = 8) -> None:
    people = stolen_list()

    def one(number: int) -> None:
        email, password = people[number % len(people)]
        address = STRANGERS[number % len(STRANGERS)]
        if session := ask(address, "/sessions/", body={"email": email, "password": password}):
            ask(address, "/guests/", session["token"])
            ask(address, "/reservations/", session["token"])

    with ThreadPoolExecutor(8) as threads:
        number = 0
        while time.time() < until:
            threads.submit(one, number)
            number += 1
            time.sleep(1 / tries_per_second)


def copy(until: float, pages_per_second: int = 5) -> None:
    session = ask(STRANGERS[0], "/sessions/", body={"email": "load_reception_5@example.com", "password": PASSWORD})
    if not session:
        sys.exit("There are no test users yet. Run the traffic first")
    while time.time() < until:  # and again, because more bookings came in
        for what in ("guests", "reservations"):
            page = 0
            while time.time() < until:
                rows = ask(STRANGERS[0], f"/{what}/?skip={100 * page}&limit=100", session["token"])
                time.sleep(1 / pages_per_second)
                if not rows or len(rows) < 100:
                    break
                page += 1


if __name__ == "__main__":
    action, minutes = sys.argv[1:]
    {"takeover": takeover, "copy": copy}[action](time.time() + 60 * float(minutes))
