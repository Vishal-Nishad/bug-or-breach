"""The agent reads these logs and metrics, so their shape matters."""
import json
import logging
import time

import pytest
from prometheus_client import REGISTRY

from app.logging_config import JsonFormatter
from app.utils import cache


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


def requests_total(**labels):
    return REGISTRY.get_sample_value("reservation_api_requests_total", labels) or 0


def test_request_log_is_json_with_version_and_request_id(client, log_lines):
    client.get("/api/v1/guests/", headers={"X-Request-ID": "abc-123"})
    line = log_lines[-1]
    assert line["version"] == "v1"
    assert line["service"] == "booking"
    assert line["request_id"] == "abc-123"
    assert (line["method"], line["path"], line["status"]) == ("GET", "/api/v1/guests/", 200)
    assert line["duration_ms"] >= 0
    assert line["level"] == "INFO" and line["time"].endswith("+00:00")


def test_logs_written_deeper_in_the_app_keep_the_request_id(client, log_lines):
    client.get("/api/v1/units/", headers={"X-Request-ID": "deep-1"})
    cache_lines = [line for line in log_lines if "CACHE" in line["message"]]
    assert cache_lines and all(line["request_id"] == "deep-1" for line in cache_lines)


def test_a_crash_is_logged_as_one_line_with_the_error(client, log_lines, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("line one\nline two")

    monkeypatch.setattr("app.crud.crud.get_guests", broken)
    with pytest.raises(RuntimeError):
        client.get("/api/v1/guests/")
    error = [line for line in log_lines if line["level"] == "ERROR"][-1]
    assert error["status"] == 500
    assert "RuntimeError: line one" in error["exception"]


def test_user_text_cannot_fake_a_log_line():
    record = logging.LogRecord("x", logging.INFO, "f", 1, 'hi\n{"level": "ERROR"}', None, None)
    assert "\n" not in JsonFormatter().format(record)


def test_metrics_have_a_version_and_group_ids_together(client):
    labels = dict(method="PUT", endpoint="/api/v1/reservations/{reservation_id}", status="404", version="v1")
    before = requests_total(**labels)
    client.put("/api/v1/reservations/999998", json={"unit_id": 1})
    client.put("/api/v1/reservations/999999", json={"unit_id": 1})
    assert requests_total(**labels) == before + 2


def test_unknown_paths_share_one_metric(client):
    labels = dict(method="GET", endpoint="unmatched", status="404", version="v1")
    before = requests_total(**labels)
    client.get("/wp-admin")
    client.get("/another-guess")
    assert requests_total(**labels) == before + 2


def test_prometheus_reading_metrics_is_not_counted_as_traffic(client, log_lines):
    body = client.get("/metrics").text
    assert client.get("/metrics").status_code == 200
    assert 'endpoint="/metrics"' not in body
    assert log_lines == []


def test_redis_errors_are_visible_in_the_log(client, log_lines, monkeypatch):
    def refuse(*args, **kwargs):
        raise cache.RedisError("connection refused")

    monkeypatch.setattr(cache.redis_client, "get", refuse)
    assert client.get("/api/v1/units/").status_code == 200
    warnings = [line for line in log_lines if line["level"] == "WARNING"]
    assert "connection refused" in warnings[0]["message"] and warnings[0]["request_id"]


def test_error_counters_exist_before_the_first_error():
    """Otherwise Prometheus misses the first errors and reports 0."""
    for method, endpoint in [("POST", "/api/v1/reservations/"), ("PUT", "/api/v1/reservations/{reservation_id}")]:
        labels = dict(method=method, endpoint=endpoint, status="500", version="v1")
        assert REGISTRY.get_sample_value("reservation_api_requests_total", labels) is not None


def test_start_time_shows_when_a_version_was_released():
    started = REGISTRY.get_sample_value("reservation_app_start_time_seconds", {"version": "v1"})
    assert 0 < time.time() - started < 600
