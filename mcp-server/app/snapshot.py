"""A saved incident: what Prometheus, Loki, the controller and the event service answered at one moment.

The tools cannot tell the difference. They work on it with the same code as on the running system, so a recorded incident
can be investigated again and again, by every version of the agent, and always with the same evidence.

What the sources answered is saved, and not what the tools said about it. So a better text or a corrected calculation in a
tool also works with old incidents. Only a tool that asks a new question needs a new recording.
"""
import asyncio
import json
from dataclasses import astuple
from datetime import datetime

from app import security, tools
from app.sources import Lines, Login, LogLine, Series, SourceDown, Sources, records_in

FORMAT = 2
MINUTES = range(2, 61)     # every period that a tool accepts, see `Minutes` in server.py
HISTORY_MINUTES = 24 * 60  # the longest one of get_deployments
SERVICES = (*tools.VERSIONS.values(), "nginx", "postgres", "redis", "rabbitmq", "event-service")
PAGE = 1000                # lines in one answer of Loki, as many as the tool reads. 5,000 long ones are too much for it
PROMETHEUS, LOKI, CONTROLLER, EVENTS = "Prometheus", "Loki", "The canary controller", "The event service"  # as SourceDown calls them


class NotRecorded(Exception):
    """This is a problem of the recording and not of the incident, so it must never look like evidence."""


class SavedSources:
    """The same questions as `Sources`, answered from a snapshot."""

    def __init__(self, snapshot: dict):
        if snapshot.get("format") != FORMAT:
            raise NotRecorded(f"This snapshot has format {snapshot.get('format')}, and this code reads format {FORMAT}")
        self.at, self.down = snapshot["at"], snapshot["down"]
        self._numbers, self._series = snapshot["numbers"], snapshot["series"]
        self._logs, self._changes = snapshot["logs"], snapshot["changes"]
        self._logins = [Login(*login) for login in snapshot["logins"]]  # the newest first

    def now(self) -> float:
        return self.at

    def _ask(self, source: str) -> None:
        if source in self.down:
            raise SourceDown(source, self.down[source])

    async def values(self, now: float, *queries: str) -> list[dict[str, float | None]]:
        self._ask(PROMETHEUS)
        return [_answer(self._numbers, q) for q in queries]

    async def series(self, query: str, start: float, end: float, step: float) -> Series:
        self._ask(PROMETHEUS)
        found = _answer(self._series, _key(query, start, end, step))
        return {version: [(t, v) for t, v in points] for version, points in found.items()}

    def _matching(self, which: Lines, start: float, end: float) -> list[LogLine]:
        self._ask(LOKI)
        return [(t, line, service) for service in which.services for t, line in self._logs[service]
                if start <= t < end and which.match(line)]

    async def log_lines(self, which: Lines, start: float, end: float, limit: int) -> list[LogLine]:
        return sorted(self._matching(which, start, end), reverse=True)[:limit]

    async def log_count(self, which: Lines, start: float, end: float) -> int:
        return len(self._matching(which, start, end))

    async def records_read(self, start: float, end: float) -> dict[str, tuple[int, int]]:
        found: dict[str, tuple[int, int]] = {}
        for _, line, _ in self._matching(Lines(tuple(tools.VERSIONS.values())), start, end):
            if one := records_in(line):
                records, requests = found.get(one[0], (0, 0))
                found[one[0]] = records + one[1], requests + 1
        return found

    async def logins(self, start: float, end: float) -> tuple[list[Login], bool]:
        self._ask(EVENTS)
        return [login for login in self._logins if start <= login.at < end], True

    async def changes(self, minutes: int) -> tuple[int, list[dict]]:
        self._ask(CONTROLLER)
        return self._changes["v2_percent"], _within(self._changes["events"], minutes, self.at)


class Recorder(Sources):
    """The running system at one fixed moment. It remembers every answer."""

    def __init__(self, at: float, *args, **kwargs):
        super().__init__(*args, now=lambda: at, **kwargs)
        self.numbers, self.found_series = {}, {}

    async def values(self, now: float, *queries: str) -> list[dict[str, float | None]]:
        new = [q for q in dict.fromkeys(queries) if q not in self.numbers]
        self.numbers.update(zip(new, await super().values(now, *new)))
        return [self.numbers[q] for q in queries]

    async def series(self, query: str, start: float, end: float, step: float) -> Series:
        key = _key(query, start, end, step)
        self.found_series[key] = await super().series(query, start, end, step)
        return self.found_series[key]

    async def changes(self, minutes: int) -> tuple[int, list[dict]]:
        """The controller counts back from now, and that is a little later than the moment of the recording."""
        percent, events = await super().changes(HISTORY_MINUTES)
        return percent, _within(events, minutes, self.now())

    async def rule(self) -> dict | None:
        try:
            return await self._get(CONTROLLER, f"{self._controller}/v1/canary", {}, read=lambda data: dict(data["rule"]))
        except SourceDown:
            return None


async def record(recorder: Recorder) -> dict:
    """Ask the running system everything that an agent could ask later."""
    down: dict[str, str] = {}
    # What the simple rule of the controller thinks at the same moment. No tool shows it. The evaluation compares with it
    rule = await recorder.rule()

    async def attempt(source: str, work, empty):
        try:
            return await work
        except SourceDown as e:  # this is part of the incident too: at this moment, the agent could not read it either
            down[source] = e.problem
            return empty

    at = recorder.now()
    await attempt(PROMETHEUS, ask_everything(recorder), None)
    logs = await attempt(LOKI, _all_logs(recorder, at), {})
    percent, events = await attempt(CONTROLLER, recorder.changes(HISTORY_MINUTES), (0, []))
    logins, complete = await attempt(EVENTS, recorder.logins(at - MINUTES[-1] * 60, at), ([], True))
    if not complete:
        raise NotRecorded("There were more logins than the event service gives in one answer")
    if PROMETHEUS in down and recorder.numbers:
        raise NotRecorded("Prometheus stopped answering in the middle, so this recording is worth nothing")
    # The name of the person who approved and the reason stay out, like in the answer of the tool
    events = [{k: v for k, v in e.items() if k not in ("approved_by", "reason")} for e in events]
    return {"format": FORMAT, "at": at, "down": down, "numbers": recorder.numbers, "series": recorder.found_series,
            "logs": logs, "changes": {"v2_percent": percent, "events": events}, "rule": rule,
            "logins": [astuple(login) for login in logins]}


async def ask_everything(sources: Sources | SavedSources) -> None:
    """Use every tool that asks Prometheus, with every period that it accepts."""
    # The first one alone. If Prometheus is away, this shows it, and not 300 failed questions
    await tools.check_dependencies(sources, MINUTES[0])
    await sources.values(sources.now(), *security.ON_THE_WAY)
    free = asyncio.Semaphore(4)

    async def one(tool, *arguments):
        async with free:
            await tool(sources, *arguments)

    await asyncio.gather(*(one(*question) for minutes in MINUTES for question in (
        *((tool, minutes) for tool in (tools.compare_versions, tools.check_dependencies, tools.analyze_network, tools.get_event_pipeline)),
        *((tools.query_metric, metric, minutes) for metric in tools.METRICS))))


async def _all_logs(recorder: Recorder, at: float) -> dict[str, list[tuple[float, str]]]:
    start, logs = at - MINUTES[-1] * 60, {}
    for service in SERVICES:
        # The keys of a dict, because two pages can both have the line between them. Loki has no line twice
        which, lines, end = Lines((service,)), {}, at
        while True:
            page = await recorder.log_lines(which, start, end, PAGE)
            lines.update(dict.fromkeys((t, line) for t, line, _ in page))
            if len(page) < PAGE:
                break
            end = page[-1][0] + 1e-6  # go on at the oldest one of this page. A float cannot hold its exact time
        expected = await recorder.log_count(which, start, at)
        if abs(len(lines) - expected) > 2:  # a line exactly at the border of a period can be on both sides
            raise NotRecorded(f"Read {len(lines)} lines of {service}, but Loki has {expected}")
        logs[service] = list(lines)[::-1]
    return logs


def _answer(saved: dict, question: str) -> dict:
    if question not in saved:
        raise NotRecorded(f"Nobody asked this while the incident was recorded, so record it again: {question}")
    return saved[question]


def _key(query: str, start: float, end: float, step: float) -> str:
    return json.dumps([query, round(end - start), step])


def _within(events: list[dict], minutes: int, until: float) -> list[dict]:
    at = lambda event: datetime.fromisoformat(event["at"].replace("Z", "+00:00")).timestamp()
    return [e for e in events if until - minutes * 60 <= at(e) <= until]
