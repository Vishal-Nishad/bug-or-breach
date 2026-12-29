import json
import os
import uuid

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import Auth
from app.controller import Controller
from app.main import build_app
from app.store import Store

URL = os.environ["TEST_DATABASE_URL"]
if "test" not in URL.rsplit("/", 1)[-1]:
    raise RuntimeError("Tests delete all data, so the database name must contain 'test'")

AGENT = {"Authorization": "Bearer agent-token"}


class FakeController:
    """Answers like the real one: it checks the version, and a repeated key gives the first answer again."""

    def __init__(self):
        self.v2_percent, self.version, self.replies, self.calls = 10, 7, {}, []
        self.problems = []  # answers to give first: an exception, or (code, text)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"v2_percent": self.v2_percent, "version": self.version})
        assert request.headers["Authorization"] == "Bearer controller-token"
        key, body = request.headers["Idempotency-Key"], json.loads(request.content)
        self.calls.append((request.url.path.rsplit("/", 1)[-1], key, body))
        problem = self.problems.pop(0) if self.problems else None
        if isinstance(problem, tuple):
            return httpx.Response(problem[0], json={"error": problem[1]})
        if key not in self.replies:
            if body["expected_version"] != self.version:
                return httpx.Response(409, json={"error": "the split changed since it was read"})
            self.v2_percent, self.version = body.get("v2_percent", 0), self.version + 1
            self.replies[key] = {"v2_percent": self.v2_percent, "version": self.version}
        if problem:
            raise problem  # it worked, but the answer got lost
        return httpx.Response(200, json=self.replies[key])


@pytest.fixture
def controller():
    return FakeController()


@pytest.fixture
def service(controller):
    """The real API with a real database. Only the controller is faked."""
    with psycopg.connect(URL, autocommit=True) as db:
        db.execute("DROP TABLE IF EXISTS history, proposals, outbox")
    app = build_app(Store(URL), Controller("http://controller", "controller-token",
                                           httpx.Client(transport=httpx.MockTransport(controller))),
                    Auth("agent-token", "vishal", "right-password"), background=False)
    with TestClient(app, base_url="http://localhost") as client:
        yield client


@pytest.fixture
def person(service):
    """A logged-in browser."""
    browser = TestClient(service.app, base_url="http://localhost")
    session = browser.post("/v1/session", json={"name": "vishal", "password": "right-password"}).json()
    browser.headers["X-CSRF-Token"] = session["csrf_token"]
    return browser


@pytest.fixture
def sql():
    with psycopg.connect(URL, autocommit=True) as db:
        yield db.execute


def proposal(action="rollback", cause="bad_release", component="booking-v2", **changes):
    return {
        "proposal_id": str(uuid.uuid4()), "alert": "Users say that booking is slow.",
        "diagnosis": {"root_cause": cause, "component": component, "confidence": "high", "action": action,
                      "evidence": [{"id": "ev_1", "claim": "v2 has a p95 of 2292 ms"}], "ruled_out": []},
        "evidence": [{"id": "ev_1", "tool": "compare_versions", "arguments": {"minutes": 3},
                      "result": {"versions": {"v2": {"now": {"p95_ms": 2292}}}}}],
        **changes,
    }


def send(service, body=None):
    reply = service.post("/v1/proposals", json=body or proposal(), headers=AGENT)
    assert reply.status_code == 201, reply.text
    return reply.json()


def decide(person, found, decision="approve", **extra):
    return person.post(f"/v1/proposals/{found['proposal_id']}/decision", json={"decision": decision, **extra})
