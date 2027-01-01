"""One log line and one count for every request.

Plain ASGI, and not `@app.middleware("http")`. That one raises "No response returned" when a user leaves before the app
has read the request. In a rush this looked like hundreds of crashes, and nothing was broken.
"""
import logging
import time
import uuid

from starlette.datastructures import Headers, MutableHeaders

from app.logging_config import request_id_var
from app.metrics import record_request

logger = logging.getLogger("booking-api")


class RequestRecorder:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        # Prometheus reads /metrics every few seconds. That is not user traffic
        if scope["type"] != "http" or scope["path"] == "/metrics":
            await self.app(scope, receive, send)
            return

        start = time.perf_counter()
        # Nginx may send an ID. Every log line of this request has it, also deep in the code
        request_id = Headers(scope=scope).get("x-request-id") or str(uuid.uuid4())
        request_id_var.set(request_id)
        scope.setdefault("state", {})["request_id"] = request_id
        status = 500  # until the answer starts

        async def send_with_id(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        def record(level: int, what: str, **more) -> None:
            seconds = time.perf_counter() - start
            record_request(scope, status, seconds)
            # Who asked, and how many guests or bookings they got to see. Somebody who copies everything is found with it
            who = {name: scope["state"][name] for name in ("account_id", "records") if name in scope["state"]}
            logger.log(level, what, extra={"method": scope["method"], "path": scope["path"], "status": status,
                                           "duration_ms": round(seconds * 1000, 2), **who}, **more)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception:
            record(logging.ERROR, "request crashed", exc_info=True)
            raise
        record(logging.INFO, "request finished")
