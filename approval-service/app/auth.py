"""Who is asking? The agent has a token, and a person has a login. The two can never be mixed up."""
import hmac
import secrets
import threading
import time

from fastapi import HTTPException, Request

COOKIE = "approval_session"
SESSION_SECONDS = 8 * 3600
MAX_WRONG_PASSWORDS = 5  # a minute


def same(sent: str, right: str) -> bool:
    """Compare in constant time. An empty secret never matches, so a missing setting opens nothing."""
    return bool(right) and hmac.compare_digest(sent.encode(), right.encode())


class Auth:
    """Sessions live in memory: a restart logs everybody out, and a logout really ends the session."""

    def __init__(self, agent_token: str, name: str, password: str, secure_cookie: bool = False):
        self._agent_token, self._name, self._password = agent_token, name, password
        self.secure_cookie = secure_cookie
        self._sessions: dict[str, dict] = {}
        self._wrong: list[float] = []
        self._lock = threading.Lock()

    # ---------- the agent ----------

    def is_agent(self, request: Request) -> bool:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        return scheme.lower() == "bearer" and same(token, self._agent_token)

    def agent(self, request: Request) -> None:
        if not self.is_agent(request):
            raise HTTPException(401, "The agent's token is needed.")

    # ---------- a person ----------

    def log_in(self, name: str, password: str) -> tuple[str, dict]:
        now = time.monotonic()
        with self._lock:
            self._wrong = [t for t in self._wrong if now - t < 60]
            if len(self._wrong) >= MAX_WRONG_PASSWORDS:
                raise HTTPException(429, "Too many wrong passwords. Wait one minute.")
            right_name, right_password = same(name, self._name), same(password, self._password)
            if not (right_name and right_password):  # the answer does not say which one was wrong
                self._wrong.append(now)
                raise HTTPException(401, "Wrong name or password.")
            self._sessions = {k: s for k, s in self._sessions.items() if s["ends"] > now}
            key = secrets.token_urlsafe(32)
            self._sessions[key] = {"name": self._name, "csrf_token": secrets.token_urlsafe(32),
                                   "ends": now + SESSION_SECONDS}
            return key, self._sessions[key]

    def person(self, request: Request) -> dict:
        session = self._sessions.get(request.cookies.get(COOKIE, ""))
        if session is None or session["ends"] <= time.monotonic():
            raise HTTPException(401, "Please log in.")
        return session

    def person_who_clicked(self, request: Request) -> dict:
        """For everything that changes something. The browser sends the cookie by itself, also for a page
        of another program on this computer. Only our own page can read the CSRF token."""
        session = self.person(request)
        if not same(request.headers.get("X-CSRF-Token", ""), session["csrf_token"]):
            raise HTTPException(403, "The CSRF token is missing or wrong.")
        return session

    def person_or_agent(self, request: Request) -> None:
        if not self.is_agent(request):
            self.person(request)

    def log_out(self, request: Request) -> None:
        self._sessions.pop(request.cookies.get(COOKIE, ""), None)
