"""Take real incidents out of the agent's database, for the public website.

    python scripts/export_incidents.py

It needs the running agent, only reads, and writes web/site/incidents/*.json. It takes only what the page shows. The words
of the page are in web/site/incidents.ts: what was really broken, and what a person did.
"""
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "web" / "site" / "incidents"
INCIDENTS = {  # live runs with a decision and a recovery. The recordings in evals/ end with the proposal
    "wrong-redis-address": "d34804e9-8ac2-4171-9870-7e1049fd49fd",
    "redis-down": "b101cb8f-30c2-4b8a-afe6-911b8295518c",
    "rush": "6667a92e-cac7-4434-95eb-f738d24f7920",
}

# Runs inside the agent's container, because only the agent has the login of its database
READ = """
import asyncio, dataclasses, json, os, sys
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from app.store import Store, connect

async def main():
    async with await connect(os.environ["DATABASE_URL"]) as db:
        await db.execute("SET default_transaction_read_only = on")
        saver = AsyncPostgresSaver(db, serde=JsonPlusSerializer(allowed_msgpack_modules=[("app.diagnosis", "Evidence")]))
        store, found = Store(db), []
        for id in sys.argv[1:]:
            saved = await saver.aget_tuple({"configurable": {"thread_id": id}})
            state = {k: saved.checkpoint["channel_values"][k] for k in ("diagnosis", "decision", "looks", "evidence")}
            state["evidence"] = [dataclasses.asdict(e) for e in state["evidence"]]
            found.append({"row": await store.get(id), "steps": await store.steps(id), "state": state})
        print(json.dumps(found, default=str))

asyncio.run(main())
"""

# The lines that the agent writes about its work. See on_step in agent/app/agent.py and after_proposal.py
MODEL_MEASURES = re.compile(r"\w+ \{.*\} -> (ev_\d+) ok")
CODE_COUNTS = re.compile(r"the busiest version is in trouble -> requests: (ev_\d+) far more requests than usual")
CODE_READS = re.compile(r"(ev_\d+) -> runbooks: (.+)")
ACCEPTED = re.compile(r"diagnosis: .+ -> passed the check")
PROPOSED = re.compile(r"proposal sent\. If a person approves: (.+)")
AFTERWARDS = re.compile(r"(decision|look \d+|report): .+")
MEASURED_AFTER = re.compile(r"(v\d) has p95 (\d+) ms and ([\d.]+)% server errors")


def story(row: dict, steps: list[dict], state: dict) -> dict:
    """One incident as the page needs it. A line that it does not know is an error, so nothing gets lost in silence."""
    seconds = lambda at: round((datetime.fromisoformat(at) - datetime.fromisoformat(row["created_at"])).total_seconds(), 1)
    time = lambda at: datetime.fromisoformat(at).isoformat(timespec="seconds")
    evidence = {e["id"]: {k: e[k] for k in ("id", "tool", "arguments", "result")} for e in state["evidence"]}
    shown, effect = [], None
    for step in steps:
        line = {"after_seconds": seconds(step["at"])}
        if found := MODEL_MEASURES.fullmatch(step["what"]):
            shown.append({**line, "what": "measured", "by": "model", "evidence": evidence.pop(found[1])})
        elif found := CODE_COUNTS.fullmatch(step["what"]):
            shown.append({**line, "what": "measured", "by": "code", "evidence": evidence.pop(found[1])})
        elif found := CODE_READS.fullmatch(step["what"]):
            shown.append({**line, "what": "read", "by": "code", "because_of": found[1], "guides": found[2].split(", ")})
        elif ACCEPTED.fullmatch(step["what"]):
            shown.append({**line, "what": "diagnosed", "by": "model"})
        elif found := PROPOSED.fullmatch(step["what"]):
            effect = found[1]
        elif not AFTERWARDS.fullmatch(step["what"]):
            raise ValueError(f"{row['id']}: the page cannot show this step: {step['what']}")
    last = state["looks"][-1]
    if evidence or effect is None or last["recovered"] is not True:
        raise ValueError(f"{row['id']}: a measurement, the proposal or the recovery is missing")
    return {
        "id": str(row["id"]), "alert": row["alert"], "model": row["model"].split("/")[-1], "opened_at": time(row["created_at"]),
        "steps": shown, "diagnosis": state["diagnosis"], "effect": effect,
        "decided_at": time(state["decision"]["finished_at"]), "result": state["decision"]["result"],
        "after": {
            "at": time(next(s["at"] for s in reversed(steps) if s["what"].startswith("look"))), "text": last["why"],
            "versions": {v: {"p95_ms": int(p95), "server_error_percent": float(errors)}
                         for v, p95, errors in MEASURED_AFTER.findall(last["why"])},
        },
    }


def main() -> None:
    done = subprocess.run(["docker", "compose", "exec", "-T", "agent", "python", "-", *INCIDENTS.values()], cwd=ROOT,
                          input=READ.encode(), stdout=subprocess.PIPE, check=True)
    FOLDER.mkdir(exist_ok=True)
    for name, found in zip(INCIDENTS, json.loads(done.stdout), strict=True):
        text = json.dumps(story(found["row"], found["steps"], found["state"]), indent=1, ensure_ascii=False)
        (FOLDER / f"{name}.json").write_text(text + "\n", encoding="utf-8", newline="\n")
        print(f"web/site/incidents/{name}.json")


if __name__ == "__main__":
    main()
