from datetime import date, timedelta

from fastapi.testclient import TestClient

from app import logins
from app.models.models import Account

PASSWORD = "a good password"


def future(days: int) -> str:
    """A date relative to today, so the tests never expire."""
    return (date.today() + timedelta(days=days)).isoformat()


def sign_in(nobody: TestClient, email: str, password: str = PASSWORD) -> TestClient:
    """A client of its own that is signed in."""
    token = nobody.post("/api/v1/sessions/", json={"email": email, "password": password}).json()["token"]
    return TestClient(nobody.app, headers={"Authorization": f"Bearer {token}"})


def as_staff(db) -> dict[str, str]:
    """The headers of somebody who works here. Straight into the database, so it needs no slow password hash."""
    account = Account(email="reception@example.com", password_hash="no password", role=logins.STAFF)
    db.add(account)
    db.flush()
    token, _ = logins.start_session(db, account.id)
    db.commit()
    return {"Authorization": f"Bearer {token}"}
