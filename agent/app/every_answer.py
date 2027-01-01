"""Give the evidence check every possible answer for each recorded incident, and write down which ones it accepts. No LLM.

    python -m app.every_answer s01 s07

A model can make many mistakes, and its saved answers show only a few of them. This tries all: every cause, with every part
and every action, and with all measurements as its evidence. That is the best case for a wrong answer. It does this for the
two periods that the agent uses most, because a problem that is over is still inside the longer one.

It does not know which answer is right. evals/check_evidence.py decides that, outside of this container.
"""
import argparse
import asyncio
import json
import os
from itertools import product

import httpx

from app import one_call
from app.diagnosis import SCHEMA, Evidence, check
from app.evaluate import CompleteTools

PERIODS = (3, 5)
CHOICES = {name: SCHEMA["properties"][name]["enum"] for name in ("root_cause", "component", "action")}


def accepted(evidence: list[Evidence]) -> list[dict]:
    """The answers with this evidence that nobody would stop. `unknown` needs no proof, so it is left out."""
    proof = {"confidence": "high", "ruled_out": [], "evidence": [{"id": e.id, "claim": "This shows it"} for e in evidence if e.result is not None]}
    answers = [dict(zip(CHOICES, values)) for values in product(*CHOICES.values())]
    return [a for a in answers if a["root_cause"] != "unknown" and not check(a | proof, evidence)]


async def main(ids: list[str]) -> None:
    replay_url = os.environ["REPLAY_URL"]
    async with httpx.AsyncClient() as http:
        incidents = (await http.get(replay_url)).raise_for_status().json()
    for incident in incidents:
        if ids and incident["id"] not in ids:
            continue
        async with CompleteTools(f"{replay_url}/{incident['id']}/mcp") as tools:
            for minutes in PERIODS:
                evidence = await one_call.measure_everything(tools, lambda: incident["at"], minutes)
                print(json.dumps({"incident": incident["id"], "minutes": minutes, "accepted": accepted(evidence)}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ids", nargs="*")
    asyncio.run(main(parser.parse_args().ids))
