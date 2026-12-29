"""What happened in an incident, for the history in Kafka.

The agent cannot reach Kafka. It saves each event here, in the same transaction as the change that it tells about, and
another program sends it: `outbox-relay` of the event service. So no event gets lost, and the agent never waits for Kafka.
The format is in contracts/events.asyncapi.yaml. No event has the text of an alert or of a model: Kafka keeps the events for
weeks, and many programs can read them.
"""
import uuid
from datetime import datetime, timezone

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

TABLE = """
CREATE TABLE IF NOT EXISTS outbox (
    position    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id          uuid NOT NULL UNIQUE,
    destination text NOT NULL,   -- the topic
    key         text NOT NULL,   -- events with the same key stay in order
    body        jsonb NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
"""


async def add_event(db: AsyncConnection, what: str, incident_id: str, **data) -> None:
    id = uuid.uuid4()
    await db.execute("INSERT INTO outbox (id, destination, key, body) VALUES (%s, 'agent.actions', %s, %s)", (id, incident_id, Jsonb({
        "specversion": "1.0",
        "id": str(id),
        "source": "/agent",
        "type": f"bugorbreach.incident.{what}.v1",
        "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "datacontenttype": "application/json",
        "data": {"incident_id": incident_id, **data},
    })))
