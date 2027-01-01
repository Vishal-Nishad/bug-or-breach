"""The MCP server for saved incidents. Each one has its own address, such as /s01/mcp, with the same tools as the real one.

    GET /    which incidents there are, and when they happened

An agent that works here sees the system at one fixed moment, so asking again gives the same answer.
"""
import asyncio
import gzip
import json
import os
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from app.server import ALLOWED_HOSTS, build_server, runbooks_from_env
from app.snapshot import NotRecorded, SavedSources, ask_everything
from app.sources import SourceDown


def load(folder: Path) -> dict[str, SavedSources]:
    files = sorted(folder.glob("*.json.gz"))
    if not files:
        raise SystemExit(f"There is no snapshot in {folder}")
    return {f.name.removesuffix(".json.gz"): SavedSources(json.loads(gzip.decompress(f.read_bytes()))) for f in files}


async def check(incidents: dict[str, SavedSources]) -> None:
    """Every question that the tools can ask now must have an answer. Otherwise the agent would be judged by a gap."""
    for id, saved in incidents.items():
        try:
            await ask_everything(saved)
        except SourceDown:
            pass  # so it was when this happened
        except NotRecorded as e:
            raise SystemExit(f"{id}: {e}") from None


def build_app(incidents: dict[str, SavedSources], runbooks) -> Starlette:
    apps = {id: build_server(saved, runbooks).streamable_http_app(
        stateless_http=True, json_response=True, transport_security=ALLOWED_HOSTS) for id, saved in incidents.items()}

    @asynccontextmanager
    async def lifespan(_):  # a mounted app is not started by itself
        async with AsyncExitStack() as stack:
            for app in apps.values():
                await stack.enter_async_context(app.router.lifespan_context(app))
            yield

    async def index(_):
        return JSONResponse([{"id": id, "at": saved.at} for id, saved in incidents.items()])

    return Starlette(routes=[Route("/", index), *(Mount(f"/{id}", app) for id, app in apps.items())], lifespan=lifespan)


if __name__ == "__main__":
    found = load(Path(os.getenv("SNAPSHOTS", "/snapshots")))
    asyncio.run(check(found))
    uvicorn.run(build_app(found, runbooks_from_env()), host="0.0.0.0", port=8000, log_level="warning")
