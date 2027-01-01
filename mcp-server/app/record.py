"""Record the running system at this moment, as a compressed snapshot on the standard output:

    docker compose exec -T mcp-server python -m app.record > incident.json.gz
"""
import asyncio
import gzip
import json
import sys
import time

from app import tools
from app.server import live_sources
from app.snapshot import SERVICES, NotRecorded, Recorder, SavedSources, record

WAIT_SECONDS = 10  # the last log lines and measurements need a moment to arrive


async def main() -> None:
    at = time.time()
    await asyncio.sleep(WAIT_SECONDS)
    recorder = live_sources(Recorder, at)
    # What is written to the file is also what is checked
    text = json.dumps(await record(recorder), ensure_ascii=False, separators=(",", ":"))
    saved = SavedSources(json.loads(text))
    checked = await compare(live_sources(Recorder, at), saved)
    data = gzip.compress(text.encode(), mtime=0)
    sys.stdout.buffer.write(data)
    print(f"recorded {sum(map(len, json.loads(text)['logs'].values()))} log lines and {len(recorder.numbers)} numbers, "
          f"{len(data) // 1024} KB. {checked} answers are the same as on the running system. No answer from: "
          + (", ".join(f"{source} ({problem})" for source, problem in saved.down.items()) or "none"), file=sys.stderr)


async def compare(live, saved) -> int:
    """Ask both the same questions. The saved incident must give the same answers, or it is not a recording."""
    booking = [("booking", m, level, v, text) for m in (3, 10) for level in ("INFO", "WARNING", "ERROR")
               for v in (None, "v2") for text in (None, "request", "Error (")]
    questions = [
        *((tools.search_logs, q) for q in booking),
        *((tools.search_logs, (name, m, "WARNING", None, None)) for name in SERVICES[2:] for m in (3, 60)),
        *((tools.get_deployments, (m,)) for m in (5, 60, 1440)),
        *((tools.compare_versions, (m,)) for m in (3, 60)), (tools.check_dependencies, (3,)),
        *((tool, (m,)) for tool in (tools.analyze_network, tools.get_event_pipeline, tools.get_security_activity) for m in (5, 30)),
        *((tools.query_metric, (metric, 15)) for metric in tools.METRICS),
    ]
    for tool, arguments in questions:
        a, b = [await _answer(tool, sources, arguments) for sources in (live, saved)]
        if a != b:
            raise NotRecorded(f"{tool.__name__}{arguments} answers differently, no answer from {saved.down or 'nobody'}:\n"
                              f"live  {a}\nsaved {b}")
    return len(questions)


async def _answer(tool, sources, arguments) -> dict | str:
    try:
        return await tool(sources, *arguments)
    except tools.SourceDown as e:
        return e.source


if __name__ == "__main__":
    asyncio.run(main())
