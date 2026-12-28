from fastapi.routing import APIRoute
from prometheus_client import Counter, Histogram, Gauge, start_http_server
from typing import Dict, Any

from app.version import VERSION

# API Metrics
REQUEST_COUNT = Counter(
    'reservation_api_requests_total',
    'Total number of API requests',
    ['method', 'endpoint', 'status', 'version']
)

REQUEST_LATENCY = Histogram(
    'reservation_api_request_latency_seconds',
    'API request latency in seconds',
    ['method', 'endpoint', 'version']
)

START_TIME = Gauge(
    'reservation_app_start_time_seconds',
    'When this version last started',
    ['version']
)
START_TIME.labels(version=VERSION).set_to_current_time()

# Cache Metrics
CACHE_HITS = Counter(
    'reservation_cache_hits_total',
    'Total number of cache hits',
    ['cache_type']
)

CACHE_MISSES = Counter(
    'reservation_cache_misses_total',
    'Total number of cache misses',
    ['cache_type']
)

# Database Metrics
DB_QUERY_TIME = Histogram(
    'reservation_db_query_time_seconds',
    'Database query execution time',
    ['query_type']
)

DB_CONNECTIONS = Gauge(
    'reservation_db_connections',
    'Number of active database connections'
)

# Email Metrics
EMAIL_SENT = Counter(
    'reservation_emails_sent_total',
    'Total number of emails sent',
    ['email_type', 'status']
)

EMAIL_ERRORS = Counter(
    'reservation_email_errors_total',
    'Total number of email sending errors',
    ['error_type']
)

# Celery Metrics
CELERY_TASKS = Counter(
    'reservation_celery_tasks_total',
    'Total number of Celery tasks',
    ['task_name', 'status']
)

CELERY_TASK_TIME = Histogram(
    'reservation_celery_task_time_seconds',
    'Celery task execution time',
    ['task_name']
)

# Start metrics server
def start_metrics_server(port: int = 8001):
    start_http_server(port)

def endpoint_name(scope: dict) -> str:
    """The route pattern, such as /reservations/{reservation_id}, not the real path.
    Otherwise every ID, and every address a bot tries, would become a new metric."""
    route = scope.get("route")
    return route.path if route else "unmatched"

def record_request(scope: dict, status: int, seconds: float) -> None:
    endpoint = endpoint_name(scope)
    REQUEST_COUNT.labels(method=scope["method"], endpoint=endpoint, status=status, version=VERSION).inc()
    REQUEST_LATENCY.labels(method=scope["method"], endpoint=endpoint, version=VERSION).observe(seconds)

def publish_zeros(routes) -> None:
    """Show every route's counters as 0 from the start. Without this, a counter first
    appears when the first error happens, and Prometheus cannot see it go from 0 to 1."""
    for route in routes:
        if not isinstance(route, APIRoute) or route.path == "/metrics":
            continue
        for method in route.methods:
            REQUEST_LATENCY.labels(method=method, endpoint=route.path, version=VERSION)
            for status in (200, 500):
                REQUEST_COUNT.labels(method=method, endpoint=route.path, status=status, version=VERSION)
