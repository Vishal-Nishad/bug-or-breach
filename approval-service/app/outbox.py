"""Every change of a proposal, for the history in Kafka.

This service cannot reach Kafka. It saves each event here, in the same transaction as the change that it tells about, and
another program sends it: `outbox-relay` of the event service. So a decision never waits for Kafka, and none gets lost.
The format is in contracts/events.asyncapi.yaml. Names, reasons and the evidence stay in this service: Kafka keeps the events
for weeks, and many programs can read them.
"""
import uuid
from datetime import datetime, timezone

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


def add_event(db, proposal: dict, by: str) -> None:
    """`by` is agent, person or approval-service, and never a name."""
    id, proposal_id = uuid.uuid4(), str(proposal["id"])
    db.execute("INSERT INTO outbox (id, destination, key, body) VALUES (%s, 'agent.actions', %s, %s)", (id, proposal_id, Jsonb({
        "specversion": "1.0",
        "id": str(id),
        "source": "/approval-service",
        "type": "bugorbreach.proposal.changed.v1",
        "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "datacontenttype": "application/json",
        "data": {"proposal_id": proposal_id, "status": proposal["status"], "by": by},
    })))
