"""Only investigate, from the laptop: `python -m app.investigate "Users say booking is slow"`.

It prints the proposal and sends it to nobody. `app.incident` is the full way, with approval.
"""
import argparse
import asyncio
import dataclasses
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from app.agent import investigate
from app.evidence import Tools
from app.llm import DAILY_MODEL, LLM, Settings


RUNS = Path(__file__).resolve().parents[1] / "runs"  # not in Git


def save(alert: str, model: str, state: dict) -> Path:
    """Keep everything the model saw. Without it, a wrong answer cannot be explained later."""
    RUNS.mkdir(exist_ok=True)
    now = datetime.now(timezone.utc)
    path = RUNS / f"{now:%Y%m%d-%H%M%S}-{model.split('/')[-1]}.json"
    record = {k: state.get(k) for k in ("diagnosis", "proposal", "problems", "stopped", "tool_calls", "messages")}
    record["evidence"] = [dataclasses.asdict(e) for e in state["evidence"]]
    record["advice"] = state["advice"]
    path.write_text(json.dumps({"alert": alert, "model": model, "ended_utc": now.isoformat(timespec="seconds"),
                                **record}, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def print_anything() -> None:
    """The Windows console does not know every character a model writes. Show ? instead of crashing."""
    sys.stdout.reconfigure(errors="replace")


async def run(alert: str, model: str) -> int:
    # Live evidence changes every second, so a saved answer must not be used here
    llm = LLM(dataclasses.replace(Settings.from_env(), model=model, cache_mode="off"))
    start = time.monotonic()
    tools = Tools()
    try:
        await tools.__aenter__()
    except Exception as e:  # no tools means no evidence, so there is no diagnosis
        print(f"The evidence tools cannot be reached ({type(e).__name__}). Is mcp-server running?")
        return 1
    try:  # apart from the connection, so a bug in the agent is not reported as a missing server
        state = await investigate(alert, llm, tools, on_step=lambda text: print("-", text, flush=True))
    finally:
        await tools.__aexit__(None, None, None)
    path = save(alert, model, state)
    print("\nDiagnosis:", json.dumps(state["diagnosis"], indent=2, ensure_ascii=False))
    print("Proposal:", json.dumps(state["proposal"], indent=2))
    if state.get("stopped"):
        print("Stopped because:", state["stopped"])
    print(f"{state['tool_calls']} tool calls, {llm.calls} LLM calls, {llm.tokens} tokens, "
          f"{time.monotonic() - start:.0f} seconds, model {model}")
    print("Saved:", path)
    return 0


if __name__ == "__main__":
    print_anything()
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("alert", nargs="?", default="Users say that booking has problems in the last few minutes.")
    parser.add_argument("--model", default=DAILY_MODEL)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.alert, args.model)))
