"""Bug 14: a user who leaves early must not look like a crash."""
import asyncio

from app.main import app


def test_a_user_who_leaves_before_the_body_arrives_is_not_a_crash(client, log_lines):
    """In a rush, the server is so late that the user is gone before the app reads what they sent."""
    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        pass

    path = "/api/v1/reservations/"
    asyncio.run(app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
                     "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
                     "headers": [(b"content-type", b"application/json"), (b"content-length", b"100")],
                     "client": ("test", 1), "server": ("test", 80)}, receive, send))
    assert [(line["level"], line["message"], line["status"]) for line in log_lines] == [("INFO", "request finished", 400)]
