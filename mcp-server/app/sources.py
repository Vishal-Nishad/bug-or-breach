"""Reads Prometheus, Loki and the history of the canary controller. There is no code here that can change anything."""
import asyncio
import math

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from app import tracing

Series = dict[str, list[tuple[float, float | None]]]


class SourceDown(ToolError):
    """The evidence could not be read. This must never look like "no problems found"."""

    def __init__(self, source: str, problem: str):
        super().__init__(
            f"{source} did not answer ({problem}). This says nothing about the health of the system. "
            "Use another tool, or answer unknown."
        )


def _number(text: str) -> float | None:
    value = float(text)
    return value if math.isfinite(value) else None  # NaN means there was nothing to measure


class Sources:
    def __init__(self, prometheus_url: str, loki_url: str, controller_url: str,
                 http: httpx.AsyncClient | None = None):
        self._prometheus, self._loki, self._controller = prometheus_url, loki_url, controller_url
        self._http = http or httpx.AsyncClient(timeout=10.0)

    async def _get(self, source: str, url: str, params: dict, read=lambda data: data["data"]["result"], headers=None):
        try:
            response = await self._http.get(url, params=params, headers=headers)
            if response.status_code != 200:
                raise SourceDown(source, f"HTTP {response.status_code}")
            return read(response.json())
        except httpx.HTTPError as e:
            raise SourceDown(source, type(e).__name__) from e
        except (ValueError, KeyError, TypeError) as e:
            raise SourceDown(source, "unreadable reply") from e

    async def values(self, *queries: str) -> list[dict[str, float | None]]:
        """Run Prometheus queries together. Each gives one number per version."""
        async def one(query: str):
            result = await self._get("Prometheus", f"{self._prometheus}/api/v1/query", {"query": query})
            return {r["metric"].get("version", ""): _number(r["value"][1]) for r in result}
        with tracing.ask("prometheus", self._prometheus, len(queries)):
            return list(await asyncio.gather(*(one(q) for q in queries)))

    async def series(self, query: str, start: float, end: float, step: float) -> Series:
        params = {"query": query, "start": start, "end": end, "step": step}
        with tracing.ask("prometheus", self._prometheus):
            result = await self._get("Prometheus", f"{self._prometheus}/api/v1/query_range", params)
        return {r["metric"].get("version", ""): [(float(t), _number(v)) for t, v in r["values"]] for r in result}

    async def log_lines(self, query: str, start: float, end: float, limit: int) -> list[tuple[float, str]]:
        """The newest matching lines, as (time, text)."""
        params = {"query": query, "start": int(start * 1e9), "end": int(end * 1e9),
                  "limit": limit, "direction": "backward"}
        with tracing.ask("loki", self._loki):
            result = await self._get("Loki", f"{self._loki}/loki/api/v1/query_range", params)
        return [(int(ns) / 1e9, line) for r in result for ns, line in r["values"]]

    async def log_count(self, query: str) -> int:
        with tracing.ask("loki", self._loki):
            result = await self._get("Loki", f"{self._loki}/loki/api/v1/query", {"query": query})
        return int(float(result[0]["value"][1])) if result else 0

    async def changes(self, minutes: int) -> tuple[int, list[dict]]:
        """The v2 share now, and what changed, newest first. Reading needs no token, and we have none."""
        url = f"{self._controller}/v1/deployments"
        with tracing.request(url, "/v1/deployments") as headers:
            return await self._get("The canary controller", url, {"minutes": minutes}, headers=headers,
                                   read=lambda data: (int(data["v2_percent"]), list(data["events"])))
