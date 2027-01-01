import json
import logging
import os

import pytest
from sqlalchemy.engine import make_url

# Point the app at test-only storage. This must run before anything from `app`
# is imported, because the app reads these settings at import time.
_test_url = os.getenv("TEST_DATABASE_URL")
if not _test_url:
    _app_url = make_url(os.getenv("DATABASE_URL", "postgresql://admin:admin@postgres:5432/reservations"))
    _test_url = _app_url.set(database="reservations_test").render_as_string(hide_password=False)
if "test" not in (make_url(_test_url).database or ""):
    raise RuntimeError("Tests delete all data, so the database name must contain 'test'")
os.environ["DATABASE_URL"] = _test_url
os.environ["REDIS_DB"] = os.getenv("TEST_REDIS_DB", "15")
os.environ["APP_VERSION"] = "v1"
os.environ.update(STAFF_EMAIL="staff@example.com", STAFF_PASSWORD="only for tests", LOGIN_HASH_KEY="only for tests")

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app import logins
from app.api import endpoints
from app.database.database import Base, engine
from app.logging_config import JsonFormatter
from app.main import app
from app.models.models import Guest, Unit
from app.utils.cache import redis_client
from app.worker import celery_app
from tests.helpers import PASSWORD, as_staff, future

TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(autouse=True)
def clean_redis():
    redis_client.flushdb()
    yield
    redis_client.flushdb()


@pytest.fixture(autouse=True)
def sent_tasks(monkeypatch):
    """Record email tasks instead of putting them in the real queue."""
    tasks = []
    monkeypatch.setattr(celery_app, "send_task", lambda name, args, task_id, **kw: tasks.append((name, args, task_id)))
    return tasks


@pytest.fixture(scope="session")
def db_engine():
    Base.metadata.create_all(bind=engine)
    yield engine
    Base.metadata.drop_all(bind=engine)

@pytest.fixture(scope="function")
def db_session(db_engine):
    connection = db_engine.connect()
    transaction = connection.begin()
    session = TestingSessionLocal(bind=connection)
    
    # Clean up all tables before each test
    for table in reversed(Base.metadata.sorted_tables):
        session.execute(table.delete())
    session.commit()
    
    yield session
    
    session.close()
    transaction.rollback()
    connection.close()

@pytest.fixture(scope="function")
def nobody(db_session, monkeypatch):
    """A client without a login. The endpoints open their own sessions. Here these use the connection of the test, so all of
    it is rolled back."""
    for module in (endpoints, logins):
        monkeypatch.setattr(module, "SessionLocal", sessionmaker(autocommit=False, autoflush=False, bind=db_session.get_bind()))
    with TestClient(app) as test_client:
        yield test_client

@pytest.fixture(scope="function")
def client(nobody, db_session):
    """A client that is signed in as staff, so it may do everything."""
    return TestClient(app, headers=as_staff(db_session))

@pytest.fixture
def sample_guest_data():
    return {
        "name": "Test Guest",
        "email": "test@example.com",
        "phone": "1234567890",
        "password": PASSWORD
    }

@pytest.fixture
def sample_unit_data():
    return {
        "name": "Test Unit",
        "description": "Test Description",
        "capacity": 2,
        "is_available": True
    }

@pytest.fixture
def sample_reservation_data(db_session, sample_guest_data, sample_unit_data):
    # Create guest
    guest = Guest(**{name: value for name, value in sample_guest_data.items() if name != "password"})
    db_session.add(guest)
    db_session.commit()
    db_session.refresh(guest)
    
    # Create unit
    unit = Unit(**sample_unit_data)
    db_session.add(unit)
    db_session.commit()
    db_session.refresh(unit)
    
    return {
        "guest_id": guest.id,
        "unit_id": unit.id,
        "check_in_date": future(30),
        "check_out_date": future(34)
    }

@pytest.fixture
def log_lines():
    """Collect what the app would print, one parsed JSON object per line."""
    lines = []

    class Collect(logging.Handler):
        def emit(self, record):
            lines.append(json.loads(self.format(record)))

    handler = Collect()
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("booking-api")
    logger.addHandler(handler)
    yield lines
    logger.removeHandler(handler)
