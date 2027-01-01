"""Reads Prometheus, Loki, the history of the canary controller and the logins that the event service saved. There is no code
here that can change anything.

A tool takes one moment from `now()` and asks everything for exactly this moment. So its numbers fit together, and the
same questions can be asked again later to a saved incident, see snapshot.py.
"""
import asyncio
import json
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
from mcp.server.mcpserver.exceptions import ToolError

from app import tracing

Series = dict[str, list[tuple[float, float | None]]]
LogLine = tuple[float, str, str | None]  # time, text, name of the container

# The last line of a Python error. A program that cannot start writes only this kind of text, because its JSON log does not
# work yet. It has no level, so without this rule a crash would be hidden by the filter for errors
CRASH = r"^[\w.]*(Error|Exception)\b"
JSON_OR_CRASH = r"^\{|" + CRASH


@dataclass(frozen=True)
class Login:
    at: float
    outcome: str
    account: str  # a hash, like the address
    source: str
    version: str


class SourceDown(ToolError):
    """The evidence could not be read. This must never look like "no problems found"."""

    def __init__(self, source: str, problem: str):
        super().__init__(
            f"{source} did not answer ({problem}). This says nothing about the health of the system. "
            "Use another tool, or answer unknown."
        )
        self.source, self.problem = source, problem


@dataclass(frozen=True)
class Lines:
    """Which log lines to read. Loki gets it as a query, and a saved incident asks `match` for every line."""
    services: tuple[str, ...]
    levels: tuple[str, ...] = ()  # empty: every line, also one without a level
    contains: str | None = None

    def logql(self) -> str:
        names = "|".join(self.services)
        query = f'{{service=~"{names}"}}' if len(self.services) > 1 else f'{{service="{names}"}}'
        if self.contains:
            # (?i) ignores upper and lower case. Escaped and quoted, so it can only be searched for.
            query += f" |~ {json.dumps('(?i)' + re.escape(self.contains), ensure_ascii=False)}"
        if self.levels:
            levels = f'level=~"{"|".join(self.levels)}"'
            if "ERROR" in self.levels:
                query += f" |~ {json.dumps(JSON_OR_CRASH)}"
                levels += ' or __error__!="" | drop __error__, __error_details__'  # Loki could not read it as JSON
            query += f' | json level="level" | {levels}'
        return query

    def match(self, line: str) -> bool:
        if self.contains and not re.search(re.escape(self.contains), line, re.IGNORECASE):
            return False
        return not self.levels or _level(line) in self.levels


def records_in(line: str) -> tuple[str, int] | None:
    """(account, number of records), if this line is a request in which an account got records to see."""
    if '"records"' not in line:
        return None
    try:
        found = json.loads(line)
        return str(int(found["account_id"])), int(found["records"])
    except (ValueError, KeyError, TypeError):
        return None


def _level(line: str) -> str | None:
    try:
        return json.loads(line)["level"]
    except (ValueError, KeyError, TypeError):
        return "ERROR" if re.match(CRASH, line) else None


def _number(text: str) -> float | None:
    value = float(text)
    return value if math.isfinite(value) else None  # NaN means there was nothing to measure


class Sources:
    def __init__(self, prometheus_url: str, loki_url: str, controller_url: str, events_url: str,
                 http: httpx.AsyncClient | None = None, now: Callable[[], float] = time.time):
        self.now = now
        self._prometheus, self._loki, self._controller, self._events = prometheus_url, loki_url, controller_url, events_url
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

    async def values(self, now: float, *queries: str) -> list[dict[str, float | None]]:
        """Run Prometheus queries together. Each gives one number per version."""
        async def one(query: str):
            result = await self._get("Prometheus", f"{self._prometheus}/api/v1/query", {"query": query, "time": now})
            return {r["metric"].get("version", ""): _number(r["value"][1]) for r in result}
        with tracing.ask("prometheus", self._prometheus, len(queries)):
            return list(await asyncio.gather(*(one(q) for q in queries)))

    async def series(self, query: str, start: float, end: float, step: float) -> Series:
        params = {"query": query, "start": start, "end": end, "step": step}
        with tracing.ask("prometheus", self._prometheus):
            result = await self._get("Prometheus", f"{self._prometheus}/api/v1/query_range", params)
        return {r["metric"].get("version", ""): [(float(t), _number(v)) for t, v in r["values"]] for r in result}

    async def log_lines(self, which: Lines, start: float, end: float, limit: int) -> list[LogLine]:
        """The newest matching lines, the newest first."""
        params = {"query": which.logql(), "start": int(start * 1e9), "end": int(end * 1e9),
                  "limit": limit, "direction": "backward"}
        with tracing.ask("loki", self._loki):
            result = await self._get("Loki", f"{self._loki}/loki/api/v1/query_range", params)
        # Loki sorts only inside a group of lines with the same labels
        return sorted(((int(ns) / 1e9, line, r["stream"].get("service")) for r in result for ns, line in r["values"]),
                      reverse=True)

    async def log_count(self, which: Lines, start: float, end: float) -> int:
        query = f"sum(count_over_time({which.logql()}[{round(end - start)}s]))"
        with tracing.ask("loki", self._loki):
            result = await self._get("Loki", f"{self._loki}/loki/api/v1/query", {"query": query, "time": int(end * 1e9)})
        return int(float(result[0]["value"][1])) if result else 0

    async def records_read(self, start: float, end: float) -> dict[str, tuple[int, int]]:
        """For each account: how many records it got to see, and in how many requests. Loki adds them up."""
        lines = '{service=~"app|app-v2"} |= "\\"records\\"" | json account="account_id", records="records" | account != ""'
        period = f"[{round(end - start)}s]"
        with tracing.ask("loki", self._loki, 2):
            records, requests = await asyncio.gather(*(
                self._get("Loki", f"{self._loki}/loki/api/v1/query", {"query": query, "time": int(end * 1e9)}) for query in (
                    f"sum by (account) (sum_over_time({lines} | unwrap records {period}))",
                    f"sum by (account) (count_over_time({lines} {period}))")))
        count = {r["metric"]["account"]: int(float(r["value"][1])) for r in requests}
        return {r["metric"]["account"]: (int(float(r["value"][1])), count.get(r["metric"]["account"], 0)) for r in records}

    async def logins(self, start: float, end: float) -> tuple[list[Login], bool]:
        """The newest first, and whether these are all. Reading needs no token, and we have none."""
        url = f"{self._events}/v1/logins"
        period = {name: datetime.fromtimestamp(t, timezone.utc).isoformat() for name, t in (("from", start), ("to", end))}
        with tracing.request(url, "/v1/logins") as headers:
            return await self._get("The event service", url, period, headers=headers, read=lambda data: ([
                Login(datetime.fromisoformat(e["at"]).timestamp(), e["outcome"], e["account"], e["source"], e["app_version"])
                for e in data["logins"]], bool(data["complete"])))

    async def changes(self, minutes: int) -> tuple[int, list[dict]]:
        """The v2 share now, and what changed, newest first. Reading needs no token, and we have none."""
        url = f"{self._controller}/v1/deployments"
        with tracing.request(url, "/v1/deployments") as headers:
            return await self._get("The canary controller", url, {"minutes": minutes}, headers=headers,
                                   read=lambda data: (int(data["v2_percent"]), list(data["events"])))
