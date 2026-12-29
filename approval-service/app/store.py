"""Proposals and their history, in the service's own database.

Each change of status is one UPDATE that works only from the status it expects. So if two people
click at the same moment, the database lets exactly one of them through.
"""
import hashlib
import json

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app import outbox

LEASE_SECONDS = 45  # longer than one try can take, so two tries of the same action do not overlap

TABLES = """
CREATE TABLE IF NOT EXISTS proposals (
    id             uuid PRIMARY KEY,
    status         text NOT NULL CHECK (status IN ('waiting', 'refused', 'expired', 'by_hand', 'acting',
                                                   'done', 'failed', 'outdated', 'not_known')),
    alert          text NOT NULL,
    diagnosis      jsonb NOT NULL,
    evidence       jsonb NOT NULL,
    request_hash   text NOT NULL,
    effect         text NOT NULL,
    target_percent int,              -- NULL: a person does the repair
    seen_version   int NOT NULL,     -- the traffic split that the proposal is about
    created_at     timestamptz NOT NULL DEFAULT now(),
    expires_at     timestamptz NOT NULL,
    decided_by     text,
    decided_at     timestamptz,
    reason         text,
    attempts       int NOT NULL DEFAULT 0,
    next_try_at    timestamptz,
    result         text,
    finished_at    timestamptz
);
CREATE TABLE IF NOT EXISTS history (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    proposal_id uuid NOT NULL REFERENCES proposals (id),
    at          timestamptz NOT NULL DEFAULT clock_timestamp(),
    status      text NOT NULL,
    by          text NOT NULL,
    note        text
);
CREATE INDEX IF NOT EXISTS history_proposal ON history (proposal_id, id);
-- What the agent measured after an approved action. NULL: it has not looked yet
ALTER TABLE proposals ADD COLUMN IF NOT EXISTS report jsonb;
-- The trace of the incident, so that an approved action appears in it. NULL: not traced
ALTER TABLE proposals ADD COLUMN IF NOT EXISTS trace_parent text;
"""


class DifferentProposal(Exception):
    """The ID was already used for something else."""


class Store:
    def __init__(self, url: str):
        self._pool = ConnectionPool(url, min_size=1, max_size=10, open=False, kwargs={"row_factory": dict_row})

    def open(self) -> None:
        self._pool.open(wait=True, timeout=30)
        with self._pool.connection() as db:
            db.execute(TABLES + outbox.TABLE)

    def close(self) -> None:
        self._pool.close()

    def create(self, new: dict, effect: str, target_percent: int | None, seen_version: int,
               minutes: int, trace_parent: str | None = None) -> tuple[dict, bool]:
        """Give (proposal, True), or (the saved one, False) when the agent sends it again."""
        with self._pool.connection() as db:
            row = db.execute(
                """INSERT INTO proposals (id, status, alert, diagnosis, evidence, request_hash, effect, target_percent,
                                          seen_version, expires_at, trace_parent)
                   VALUES (%s, 'waiting', %s, %s, %s, %s, %s, %s, %s, now() + make_interval(mins => %s), %s)
                   ON CONFLICT (id) DO NOTHING RETURNING *""",
                (new["proposal_id"], new["alert"], Jsonb(new["diagnosis"]), Jsonb(new["evidence"]), _hash(new),
                 effect, target_percent, seen_version, minutes, trace_parent)).fetchone()
            if row:
                _remember(db, row, "agent")
                outbox.add_event(db, row, "agent")
                return row, True
        saved = self.already_sent(new)
        assert saved is not None  # proposals are never deleted
        return saved, False

    def already_sent(self, new: dict) -> dict | None:
        saved = self.get(new["proposal_id"])
        if saved and saved["request_hash"] != _hash(new):
            raise DifferentProposal
        return saved

    def get(self, proposal_id) -> dict | None:
        with self._pool.connection() as db:
            return db.execute("SELECT * FROM proposals WHERE id = %s", (proposal_id,)).fetchone()

    def newest(self, limit: int = 50) -> list[dict]:
        with self._pool.connection() as db:
            return db.execute("SELECT * FROM proposals ORDER BY created_at DESC LIMIT %s", (limit,)).fetchall()

    def history(self, proposal_id) -> list[dict]:
        with self._pool.connection() as db:
            return db.execute("SELECT at, status, by, note FROM history WHERE proposal_id = %s ORDER BY id",
                              (proposal_id,)).fetchall()

    def decide(self, proposal_id, status: str, by: str, reason: str | None) -> dict | None:
        """Only the first decision on a waiting proposal works. None means: too late."""
        with self._pool.connection() as db:
            row = db.execute(
                """UPDATE proposals SET status = %(status)s, decided_by = %(by)s, decided_at = now(), reason = %(reason)s,
                       attempts = 1, next_try_at = now() + make_interval(secs => %(lease)s),
                       finished_at = CASE WHEN %(status)s = 'acting' THEN NULL ELSE now() END
                   WHERE id = %(id)s AND status = 'waiting' AND expires_at > now() RETURNING *""",
                {"id": proposal_id, "status": status, "by": by, "reason": reason, "lease": LEASE_SECONDS}).fetchone()
            if row:
                _remember(db, row, by, reason)
                outbox.add_event(db, row, "person")
            return row

    def finish(self, proposal_id, status: str, result: str) -> None:
        with self._pool.connection() as db:
            row = db.execute(
                """UPDATE proposals SET status = %s, result = %s, finished_at = now()
                   WHERE id = %s AND status = 'acting' RETURNING *""", (status, result, proposal_id)).fetchone()
            if row:
                _remember(db, row, "approval-service", result)
                outbox.add_event(db, row, "approval-service")

    def add_report(self, proposal_id, report: dict) -> dict | None:
        """Only for an approved action, and only one. The same report again is fine, because an answer can get lost."""
        with self._pool.connection() as db:
            return db.execute(
                """UPDATE proposals SET report = %(report)s
                   WHERE id = %(id)s AND status IN ('done', 'by_hand') AND coalesce(report, %(report)s) = %(report)s
                   RETURNING *""", {"id": proposal_id, "report": Jsonb(report)}).fetchone()

    def try_later(self, proposal_id, problem: str, seconds: int) -> None:
        with self._pool.connection() as db:
            row = db.execute(
                """UPDATE proposals SET result = %s, next_try_at = now() + make_interval(secs => %s)
                   WHERE id = %s AND status = 'acting' RETURNING *""", (problem, seconds, proposal_id)).fetchone()
            if row:
                _remember(db, row, "approval-service", problem)

    def take_unfinished(self) -> dict | None:
        """One approved action without an answer. This service may have stopped in the middle of it."""
        with self._pool.connection() as db:
            return db.execute(
                """UPDATE proposals SET attempts = attempts + 1, next_try_at = now() + make_interval(secs => %s)
                   WHERE id = (SELECT id FROM proposals WHERE status = 'acting' AND next_try_at <= now()
                               ORDER BY next_try_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *""",
                (LEASE_SECONDS,)).fetchone()

    def expire(self) -> None:
        with self._pool.connection() as db:
            for row in db.execute("""UPDATE proposals SET status = 'expired', finished_at = now()
                                     WHERE status = 'waiting' AND expires_at <= now() RETURNING *""").fetchall():
                _remember(db, row, "approval-service", "Nobody decided in time")
                outbox.add_event(db, row, "approval-service")


def _remember(db, row: dict, by: str, note: str | None = None) -> None:
    """In the same transaction as the change, so the history can never miss one."""
    db.execute("INSERT INTO history (proposal_id, status, by, note) VALUES (%s, %s, %s, %s)",
               (row["id"], row["status"], by, note))


def _hash(new: dict) -> str:
    return hashlib.sha256(json.dumps(new, sort_keys=True).encode()).hexdigest()
