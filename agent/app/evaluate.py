"""Investigate recorded incidents, and write down what came out, one JSON line for each.

    python -m app.evaluate --system agent --model openai/gpt-oss-20b --run 1

It works with the answers that the LLM gave before, so it needs no key and gives the same result every time. With --ask it
asks the LLM for what is missing and saves it. A changed prompt, tool or check leads to new questions, and old answers never
fit to them. So saved answers cannot hide a change.

It does not know which answer is right. evals/run.py decides that, outside of this container.
"""
import argparse
import asyncio
import dataclasses
import json
import logging
import os
from pathlib import Path

import httpx

from app import agent, judge, one_call
from app.diagnosis import check
from app.evidence import Tools
from app.llm import LLM, BadOutput, LLMUnavailable, Settings
from app.worker import first_cause

ALERT = "Users say that booking has problems in the last few minutes."  # for every incident, so it cannot help
SYSTEMS = {"agent": agent.investigate, "one-call": one_call.investigate}


class NotMeasured(Exception):
    """There is no answer, and this is not the fault of the system that we test. So it must not count as wrong."""


class SavedAnswers:
    def __init__(self, file: Path, may_ask: bool):
        self._file, self._may_ask, self._used = file, may_ask, {}
        self._answers = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}

    def get(self, request: str) -> dict | None:
        if request in self._answers:
            self._used[request] = self._answers[request]
        elif not self._may_ask:
            raise NotMeasured("there is no saved answer to this question")
        return self._answers.get(request)

    def put(self, request: str, answer: dict) -> None:
        self._answers[request] = self._used[request] = answer
        self._write(self._answers)  # at once, because the next question can hit a limit

    def keep_only_used(self) -> None:
        if self._may_ask and self._used != self._answers:
            self._write(self._used)

    def _write(self, answers: dict) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._file.write_text(json.dumps(answers, indent=1, ensure_ascii=False), encoding="utf-8")


class PatientLLM(LLM):
    """The live agent answers `unknown` when a limit is reached. Here that would look like a wrong diagnosis."""
    def chat(self, *args, **kwargs):
        try:
            return super().chat(*args, **kwargs)
        except BadOutput:
            raise  # the model had its chances
        except LLMUnavailable as e:
            raise NotMeasured(str(e)) from e


class CompleteTools(Tools):
    """The live agent goes on without the runbooks, or when the MCP server is gone. Here that would test another agent, and
    nobody would see it. A source that was down in the incident is part of the recording, so that error stays."""
    async def call(self, *args, **kwargs):
        result, error = await super().call(*args, **kwargs)
        if error and ("The runbook search did not answer" in error or error.startswith("The tool did not answer")):
            raise NotMeasured(error)
        return result, error


async def measure(incident: dict, args, replay_url: str, answers: Path) -> dict:
    folder = answers / args.model.split("/")[-1] / f"run-{args.run}"
    settings = dataclasses.replace(Settings.from_env(), model=args.model, max_wait_seconds=args.wait)
    saved = SavedAnswers(folder / f"{incident['id']}-{args.system}.json", args.ask)
    llm = PatientLLM(settings, saved=saved)
    try:
        async with CompleteTools(f"{replay_url}/{incident['id']}/mcp") as tools:
            state = await SYSTEMS[args.system](ALERT, llm, tools, clock=lambda: incident["at"])
    except Exception as e:
        raise first_cause(e)
    saved.keep_only_used()
    diagnosis, evidence = state["diagnosis"], state["evidence"]
    result = {
        "diagnosis": diagnosis, "stopped": state.get("stopped"),
        # The agent passed this check, or it says unknown. For the other system, it shows what nobody noticed
        "refused_by_check": check(diagnosis, evidence),
        "evidence": [{"id": e.id, "tool": e.tool, "arguments": e.arguments, "error": e.error} for e in evidence],
        "advice": [a["sources"] for a in state.get("advice", [])],
        "tool_calls": state["tool_calls"], "llm_calls": llm.calls, "tokens": llm.tokens, "seconds": round(llm.seconds, 1),
    }
    if args.judge:
        saved = SavedAnswers(folder / f"{incident['id']}-{args.system}-judge.json", args.ask)
        judging = PatientLLM(dataclasses.replace(settings, model=args.judge), saved=saved)
        result["claims"] = await asyncio.to_thread(judge.check_claims, diagnosis, evidence, judging)
        saved.keep_only_used()
    return result


async def main(args) -> None:
    replay_url, answers = os.environ["REPLAY_URL"], Path(os.environ["ANSWERS"])
    async with httpx.AsyncClient() as http:
        incidents = (await http.get(replay_url)).raise_for_status().json()
    for incident in incidents:
        if args.ids and incident["id"] not in args.ids:
            continue
        line = {"incident": incident["id"], "system": args.system, "model": args.model, "run": args.run}
        try:
            line |= await measure(incident, args, replay_url, answers)
        except NotMeasured as e:
            line["not_measured"] = str(e)
        print(json.dumps(line, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ids", nargs="*")
    parser.add_argument("--system", choices=SYSTEMS, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--judge", help="a model of another family that checks every claim")
    parser.add_argument("--run", type=int, default=1)
    parser.add_argument("--ask", action="store_true", help="ask the LLM for missing answers")
    parser.add_argument("--wait", type=float, default=65, help="seconds to wait at most for a limit")
    asyncio.run(main(parser.parse_args()))
