"""Give the running agent an incident, and follow its work:

    docker compose exec agent python -m app.incident "Users say booking is slow"
    docker compose exec agent python -m app.incident --list

Ctrl+C only stops following. The agent continues.
"""
import argparse
import asyncio
import os

from app import tracing
from app.llm import DAILY_MODEL
from app.store import Store, connect


async def follow(store: Store, id: str) -> int:
    seen, was, linked = 0, None, False
    while True:
        row = await store.get(id)  # before the steps, so that no step before the end can be missed
        if row["trace_parent"] and not linked:
            print(f"Trace: http://127.0.0.1:16686/trace/{tracing.trace_id(row['trace_parent'])}", flush=True)
            linked = True
        for step in await store.steps(id, after=seen):
            seen = step["id"]
            print(f"{step['at']:%H:%M:%S} {step['what']}", flush=True)
        if row["problem"] and row["problem"] != was:
            print(f"  problem: {row['problem']}", flush=True)
        was = row["problem"]
        if row["status"] in ("finished", "failed"):
            print("\n" + (row["report"] or {"text": "The agent failed. " + (row["problem"] or "")})["text"])
            return 0 if row["status"] == "finished" else 1
        await asyncio.sleep(1)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("alert", nargs="?", default="Users say that booking has problems in the last few minutes.")
    parser.add_argument("--model", default=DAILY_MODEL)
    parser.add_argument("--list", action="store_true", help="show the newest investigations")
    args = parser.parse_args()
    async with await connect(os.environ["DATABASE_URL"]) as db:
        store = Store(db)
        if args.list:
            for row in await store.newest():
                print(f"{row['created_at']:%Y-%m-%d %H:%M} {row['status']:9} "
                      f"{(row['report'] or {}).get('outcome', ''):14} {row['alert']}")
            return 0
        id = await store.add(args.alert, args.model)
        print(f"Investigation {id}. Approve or refuse at http://127.0.0.1:8098 when it asks.")
        return await follow(store, id)


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("The agent continues without you.")
