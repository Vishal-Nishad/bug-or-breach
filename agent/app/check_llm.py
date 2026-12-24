"""Check the real LLM: `python -m app.check_llm` from the agent folder. Uses 2 requests."""
import dataclasses
import json
from pathlib import Path

from dotenv import load_dotenv

from app.llm import LLM, Settings

TOOLS = [{
    "type": "function",
    "function": {
        "name": "compare_versions",
        "description": "Compare errors and response times of v1 and v2. Use it first.",
        "parameters": {
            "type": "object",
            "properties": {"minutes": {"type": "integer", "description": "How far to look back"}},
            "required": ["minutes"],
        },
    },
}]
SCHEMA = {
    "type": "object",
    "properties": {
        "root_cause": {"type": "string", "enum": ["bad_release", "dependency", "unknown"]},
        "reason": {"type": "string"},
    },
    "required": ["root_cause", "reason"],
    "additionalProperties": False,
}


def main():
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    llm = LLM(dataclasses.replace(Settings.from_env(), cache_mode="off"))
    messages = [
        {"role": "system", "content": "You investigate failures. Use evidence only. Say unknown if you are not sure."},
        {"role": "user", "content": "Users say booking became slow in the last 10 minutes. Find the cause."},
    ]
    first = llm.chat(messages, tools=TOOLS)
    print("tool call:", [(c.name, c.arguments, c.error) for c in first.tool_calls])
    if not first.tool_calls:
        raise SystemExit("The model did not ask for a tool")

    messages.append(first.message)
    for call in first.tool_calls:
        result = {"v1_p95_ms": 1900, "v2_p95_ms": 1950, "normal_p95_ms": 60, "redis": "connection refused"}
        messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)})
    second = llm.chat(messages, schema=SCHEMA)
    print("diagnosis:", json.loads(second.content))
    for r in (first, second):
        print(f"model={r.model} in={r.input_tokens} out={r.output_tokens} seconds={r.seconds:.1f}")
    print("limits:", second.limits)


if __name__ == "__main__":
    main()
