"""The list of investigations, in the agent's own database. LangGraph saves the state of each one in the same place."""
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

TABLES = """
CREATE TABLE IF NOT EXISTS investigations (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),  -- also the thread_id of LangGraph
    alert        text NOT NULL CHECK (length(alert) BETWEEN 1 AND 500),
    model        text NOT NULL,
    status       text NOT NULL DEFAULT 'queued'
                 CHECK (status IN ('queued', 'running', 'waiting', 'finished', 'failed')),
    tries        int NOT NULL DEFAULT 0,   -- how often it started again without reaching the next stop
    next_look_at timestamptz NOT NULL DEFAULT now(),
    created_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    report       jsonb,
    problem      text
);
CREATE TABLE IF NOT EXISTS steps (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    investigation_id uuid NOT NULL REFERENCES investigations (id),
    at               timestamptz NOT NULL DEFAULT clock_timestamp(),
    what             text NOT NULL
);
CREATE INDEX IF NOT EXISTS steps_investigation ON steps (investigation_id, id);
-- The address of its trace, so that every process adds to the same one. NULL: not traced
ALTER TABLE investigations ADD COLUMN IF NOT EXISTS trace_parent text;
"""


async def connect(url: str) -> AsyncConnection:
    # prepare_threshold=0 is what LangGraph's own code uses for its connection
    return await AsyncConnection.connect(url, autocommit=True, prepare_threshold=0, row_factory=dict_row,
                                         connect_timeout=5)


class Store:
    def __init__(self, db: AsyncConnection):
        self._db = db

    async def setup(self) -> None:
        await self._db.execute(TABLES, prepare=False)  # several commands cannot be prepared as one

    async def add(self, alert: str, model: str) -> str:
        return str((await self._one("INSERT INTO investigations (alert, model) VALUES (%s, %s) RETURNING id",
                                    alert, model))["id"])

    async def get(self, id: str) -> dict:
        return await self._one("SELECT * FROM investigations WHERE id = %s", id)

    async def newest(self, limit: int = 10) -> list[dict]:
        return await self._all("SELECT * FROM investigations ORDER BY created_at DESC LIMIT %s", limit)

    async def next(self) -> dict | None:
        """The one that has waited longest. Investigations that wait for a person do not block the others."""
        return await self._one("""SELECT * FROM investigations WHERE status IN ('queued', 'running', 'waiting')
                                  AND next_look_at <= now() ORDER BY next_look_at LIMIT 1""")

    async def begin(self, id: str) -> int:
        """Give the number of this try. It was still `running` only if the last try ended with a crash or an error."""
        return (await self._one("""UPDATE investigations SET status = 'running',
                                       tries = CASE WHEN status = 'running' THEN tries + 1 ELSE 1 END
                                   WHERE id = %s RETURNING tries""", id))["tries"]

    async def save_trace(self, id: str, trace_parent: str) -> None:
        await self._db.execute("UPDATE investigations SET trace_parent = %s WHERE id = %s", (trace_parent, id))

    async def wait(self, id: str, seconds: float) -> None:
        await self._db.execute("""UPDATE investigations SET status = 'waiting', problem = NULL,
                                  next_look_at = now() + make_interval(secs => %s) WHERE id = %s""", (seconds, id))

    async def try_later(self, id: str, problem: str, seconds: float) -> None:
        await self._db.execute("""UPDATE investigations SET problem = %s,
                                  next_look_at = now() + make_interval(secs => %s) WHERE id = %s""",
                               (problem, seconds, id))

    async def finish(self, id: str, report: dict) -> None:
        await self._db.execute("""UPDATE investigations SET status = 'finished', report = %s, problem = NULL,
                                  finished_at = now() WHERE id = %s""", (Jsonb(report), id))

    async def fail(self, id: str, problem: str) -> None:
        await self._db.execute("""UPDATE investigations SET status = 'failed', problem = %s, finished_at = now()
                                  WHERE id = %s""", (problem, id))

    async def add_step(self, id: str, what: str) -> None:
        await self._db.execute("INSERT INTO steps (investigation_id, what) VALUES (%s, %s)", (id, what))

    async def steps(self, id: str, after: int = 0) -> list[dict]:
        return await self._all("SELECT id, at, what FROM steps WHERE investigation_id = %s AND id > %s ORDER BY id",
                               id, after)

    async def _one(self, sql: str, *values):
        return await (await self._db.execute(sql, values)).fetchone()

    async def _all(self, sql: str, *values) -> list[dict]:
        return await (await self._db.execute(sql, values)).fetchall()
