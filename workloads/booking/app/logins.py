"""Who is asking: passwords, sessions, and an event for every try to log in.

A session is a random token. The database has only its hash, so a copy of the database opens no session. And a session ends
at once when its row is deleted. A signed token (JWT) could not be taken back.
Sessions are not in Redis, because then everybody would be logged out when Redis is down.
"""
import hashlib
import hmac
import logging
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app import outbox
from app.database.database import SessionLocal
from app.models.models import Account, LoginSession

logger = logging.getLogger("booking-api")

GUEST, STAFF = "guest", "staff"
SESSION_LIFE = timedelta(hours=12)
HASH_KEY = os.environ["LOGIN_HASH_KEY"].encode()

# The smallest settings for Argon2id that OWASP recommends. One check takes 19 MB of memory, and that is what makes it
# expensive to try many passwords. So it has 4 threads of its own. In the 40 threads of the requests, it needed 760 MB in a
# flood of logins, and Linux keeps this memory for each thread afterwards
_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_hashing = ThreadPoolExecutor(max_workers=4, thread_name_prefix="hashing")


@dataclass(frozen=True)
class Who:
    account_id: int
    guest_id: int | None  # nothing for staff
    is_staff: bool


# ---------- passwords ----------

def hash_password(password: str) -> str:
    return _hashing.submit(_hasher.hash, password).result()


def is_right(password_hash: str, password: str) -> bool:
    try:
        return _hashing.submit(_hasher.verify, password_hash, password).result()
    except VerifyMismatchError:
        return False


# For an email that nobody has. Without this work, the answer would come sooner and say that there is no such account
_nobody = hash_password(secrets.token_urlsafe(32))


# ---------- who is asking ----------

def signed_in(request: Request, sent: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))) -> Who:
    """For `Depends`. It gives the connection back before it returns, and returns only simple values."""
    if sent:
        with SessionLocal() as db:
            found = db.execute(select(Account.id, Account.guest_id, Account.role).join(LoginSession).where(
                LoginSession.token_hash == _token_hash(sent.credentials), Account.suspended_at.is_(None),
                LoginSession.expires_at > datetime.now(timezone.utc))).first()
        if found:
            request.state.account_id = found.id  # for the log line of this request
            return Who(account_id=found.id, guest_id=found.guest_id, is_staff=found.role == STAFF)
    raise HTTPException(status_code=401, detail="Please log in", headers={"WWW-Authenticate": "Bearer"})


def staff_only(who: Who = Depends(signed_in)) -> Who:
    if not who.is_staff:
        raise HTTPException(status_code=403, detail="Only staff can do this")
    return who


# ---------- log in and out ----------

def log_in(email: str, password: str, source: str) -> tuple[str, datetime, int | None] | None:
    """A new session as (token, end, ID of the guest), or nothing. No connection is kept during the slow check."""
    email = email.lower()
    with SessionLocal() as db:
        account = db.execute(select(Account.id, Account.guest_id, Account.password_hash, Account.suspended_at)
                             .where(Account.email == email)).first()
    # A suspended account gets the same answer as a wrong password, so an attacker does not learn that the password was right
    right = (is_right(account.password_hash if account else _nobody, password) and account is not None
             and account.suspended_at is None)
    with SessionLocal() as db:
        outbox.add_login_event(db, succeeded=right, account=pseudonym(email), account_id=account.id if account else None,
                               source=pseudonym(source))
        session = start_session(db, account.id) if right else None
        db.commit()
    return (*session, account.guest_id) if right else None


def start_session(db: Session, account_id: int) -> tuple[str, datetime]:
    token, now = secrets.token_urlsafe(32), datetime.now(timezone.utc)
    db.execute(delete(LoginSession).where(LoginSession.account_id == account_id, LoginSession.expires_at <= now))
    db.add(LoginSession(token_hash=_token_hash(token), account_id=account_id, expires_at=now + SESSION_LIFE))
    return token, now + SESSION_LIFE


def log_out(token: str) -> None:
    with SessionLocal() as db:
        db.execute(delete(LoginSession).where(LoginSession.token_hash == _token_hash(token)))
        db.commit()


def _token_hash(token: str) -> str:
    """No slow hash here: a token has 256 random bits, so nobody can guess it. A password can be guessed."""
    return hashlib.sha256(token.encode()).hexdigest()


# ---------- accounts ----------

def add_account(db: Session, email: str, password_hash: str, role: str, guest_id: int | None = None) -> bool:
    """False if this email has an account. The caller commits.

    `on conflict do nothing`, because Postgres writes a refused statement into its log with all values, also the hash."""
    return db.execute(insert(Account).values(email=email.lower(), password_hash=password_hash, role=role, guest_id=guest_id)
                      .on_conflict_do_nothing().returning(Account.id)).first() is not None


def add_staff(email: str, password: str) -> bool:
    password_hash = hash_password(password)
    with SessionLocal() as db:
        added = add_account(db, email, password_hash, STAFF)
        db.commit()
    return added


def suspend(account_id: int, undo: bool = False) -> bool:
    """Close an account and end its sessions at once, or open it again. False if there is no such account."""
    with SessionLocal() as db:
        found = db.execute(update(Account).where(Account.id == account_id)
                           .values(suspended_at=None if undo else datetime.now(timezone.utc))).rowcount
        db.execute(delete(LoginSession).where(LoginSession.account_id == account_id))
        db.commit()
    return bool(found)


def ensure_first_staff(email: str, password: str) -> None:
    """Somebody must be able to add the others. A new password in the settings ends the sessions with the old one."""
    if add_staff(email, password):
        return
    with SessionLocal() as db:
        account = db.scalars(select(Account).where(Account.email == email.lower())).one()
        if account.role != STAFF:
            logger.error("STAFF_EMAIL belongs to a guest, so this account stays a guest")
        elif not is_right(account.password_hash, password):
            db.execute(update(Account).where(Account.id == account.id).values(password_hash=hash_password(password)))
            db.execute(delete(LoginSession).where(LoginSession.account_id == account.id))
            db.commit()


# ---------- events ----------

def pseudonym(text: str) -> str:
    """Always the same for the same text, so tries can be counted, and nobody can read who or where it was.
    A plain hash would not do: there are so few network addresses that a computer can try them all."""
    return hmac.new(HASH_KEY, text.encode(), hashlib.sha256).hexdigest()[:16]
