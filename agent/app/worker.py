"""The agent as a service. It takes investigations from its database and works on one at a time.

It has no open port. If it loses the database, or anything else breaks, the process may simply end:
Docker starts it again, and every investigation continues after its last finished step.
"""
import asyncio
import dataclasses
import logging
import os
import signal
import time
from datetime import datetime, timezone

import psycopg
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.types import Command

from app import tracing
from app.after_proposal import STILL_OPEN
from app.agent import build_agent, first_state
from app.approvals import Approvals, ApprovalsDown
from app.evidence import Tools
from app.llm import LLM, Settings
from app.store import Store, connect

logger = logging.getLogger("agent")

ONLY_ONE = 20261224     # any fixed number. Postgres gives this lock to one connection at a time
IDLE_SECONDS = 1
ASK_AGAIN_SECONDS = 5   # how often it asks for the decision of a person
MAX_TRIES = 5


class Worker:
    def __init__(self, store: Store, saver: AsyncPostgresSaver, approvals: Approvals, make_llm, make_tools=Tools):
        self._store, self._saver, self._approvals = store, saver, approvals
        self._make_llm, self._make_tools = make_llm, make_tools

    async def work_once(self) -> bool:
        """Bring one investigation to its next stop. False means that there is nothing to do now."""
        row = await self._store.next()
        if row is None:
            return False
        id = str(row["id"])
        tries = await self._store.begin(id)
        if tries > MAX_TRIES:  # one broken investigation must not keep the others waiting forever
            logger.error("%s: failed after %s tries: %s", id, MAX_TRIES, row["problem"])
            await self._store.fail(id, row["problem"] or "The agent stopped again and again in the same step.")
            return True
        trace_parent = row["trace_parent"] or tracing.start_incident(id, row["created_at"])
        if trace_parent != row["trace_parent"]:
            await self._store.save_trace(id, trace_parent)
        try:
            with tracing.continued(trace_parent):
                await self._go_on(id, row)
        except psycopg.Error:
            raise  # nothing can be saved now. End, and start again with a new connection
        except Exception as e:
            logger.exception("%s: try %s failed", id, tries)
            await self._store.try_later(id, f"{type(e).__name__}: {e}"[:500], seconds=10 * tries)
        return True

    async def _go_on(self, id: str, row: dict) -> None:
        config = {"configurable": {"thread_id": id}, "recursion_limit": 50}
        saved = await self._graph().aget_state(config)
        if saved.interrupts:
            await self._tell_diagnosis(id, saved.values)
            go_on, seconds = await self._stop_is_over(saved.interrupts[0].value, datetime.fromisoformat(saved.created_at))
            if go_on is None:
                await self._store.wait(id, seconds)
                return
        elif not saved.values:
            go_on = first_state(row["alert"])
        else:
            go_on = None  # the last try ended in the middle, so continue after its last saved step
        if saved.next or not saved.values:
            await self._run(id, row["model"], go_on, config)
            saved = await self._graph().aget_state(config)
        if saved.interrupts:
            await self._store.wait(id, 0)
        else:
            await self._tell_diagnosis(id, saved.values)
            await self._store.finish(id, saved.values["report"])

    async def _tell_diagnosis(self, id: str, state: dict) -> None:
        """After the step `propose`, the diagnosis is final. `_run` tells it at once. The other calls are for the case that
        the agent stopped directly before that, because LangGraph saves its state by itself."""
        await self._store.diagnosed(id, state["diagnosis"], state["proposal"])

    async def _stop_is_over(self, stop: dict, since: datetime) -> tuple[Command | None, float]:
        """Give the value to continue with, or (None, seconds to wait)."""
        if stop["for"] == "time":
            left = stop["until"] - time.time()
            if left > 0:
                return None, left
            tracing.waited("wait_for_new_measurements", since, datetime.now(timezone.utc))
            return Command(resume=True), 0
        try:
            with tracing.quiet():  # it asks every 5 seconds
                decision = await asyncio.to_thread(self._approvals.get, stop["proposal_id"])
        except ApprovalsDown as e:
            logger.warning("%s", e)
            return None, ASK_AGAIN_SECONDS
        if decision["status"] in STILL_OPEN:
            return None, ASK_AGAIN_SECONDS
        # Only what was decided. Who decided stays in the approval service
        tracing.waited("wait_for_person", since, datetime.fromisoformat(decision["decided_at"] or decision["finished_at"]),
                       decision=decision["status"], proposal_id=stop["proposal_id"])
        return Command(resume=decision), 0

    async def _run(self, id: str, model: str, go_on, config: dict) -> None:
        said: list[str] = []
        llm = self._make_llm(model)
        with tracing.agent_run(id, model, llm):
            try:
                async with self._make_tools() as tools:
                    graph = self._graph(llm, tools, said.append)
                    # "sync" saves each step before the next one starts, so a proposal's ID is saved before it is sent
                    async for update in graph.astream(go_on, config, stream_mode="updates", durability="sync"):
                        await self._save_steps(id, said)
                        if "propose" in update:
                            await self._tell_diagnosis(id, update["propose"])
                await self._save_steps(id, said)
            except Exception as e:
                raise first_cause(e)

    async def _save_steps(self, id: str, said: list[str]) -> None:
        while said:
            what = said.pop(0)
            logger.info("%s: %s", id, what)
            await self._store.add_step(id, what)

    def _graph(self, llm=None, tools=None, on_step=lambda text: None):
        return build_agent(llm, tools, on_step, self._approvals, self._saver)


def first_cause(e: Exception) -> Exception:
    """The MCP client puts every error into an ExceptionGroup, also errors that have nothing to do with it."""
    while getattr(e, "exceptions", None):
        e = e.exceptions[0]
    return e


async def open_saver(db: psycopg.AsyncConnection) -> AsyncPostgresSaver:
    """Only our own class may be created from saved data, so changed data cannot start other code."""
    saver = AsyncPostgresSaver(db, serde=JsonPlusSerializer(allowed_msgpack_modules=[("app.diagnosis", "Evidence")]))
    await saver.setup()
    return saver


def _stop() -> None:
    """Docker wants to stop us. Every step is saved already, so only the last spans must still be sent."""
    tracing.flush()
    os._exit(0)


async def main() -> None:
    url = os.environ["DATABASE_URL"]
    tracing.setup()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, _stop)
    approvals = Approvals(os.environ["APPROVALS_URL"], os.environ["AGENT_TOKEN"])
    # The state is saved through the connection that holds the lock. An agent that lost the lock cannot save
    locked = await connect(url)
    while not (await (await locked.execute("SELECT pg_try_advisory_lock(%s) AS ok", (ONLY_ONE,))).fetchone())["ok"]:
        logger.info("another agent is working, waiting")
        await asyncio.sleep(5)
    store = Store(await connect(url))
    await store.setup()
    settings = Settings.from_env()
    worker = Worker(store, await open_saver(locked), approvals,
                    lambda model: LLM(dataclasses.replace(settings, model=model)))
    logger.info("ready")
    while True:
        if not await worker.work_once():
            await asyncio.sleep(IDLE_SECONDS)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for noisy in ("httpx", "httpx2"):  # one line for every request
        logging.getLogger(noisy).setLevel(logging.WARNING)
    asyncio.run(main())
