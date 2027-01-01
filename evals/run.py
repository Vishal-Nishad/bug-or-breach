"""Let the agent, one LLM call and the simple rule investigate the recorded incidents, and print the table of results.

    python evals/run.py                    with the saved answers of the LLM. Needs only Docker, no key
    python evals/run.py --ask              asks the LLM what is missing. Needs GROQ_API_KEY in .env
    python evals/run.py --ask s01 s07      only these incidents. Nothing is written to results.md
    python evals/run.py --check            like the first one, and fails if results.json says something else. For CI

The three systems get the same incidents, and only this program knows the right answers.
"""
import argparse
import gzip
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from score import of_the_rule, score, summary  # noqa: E402

MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]
JUDGE = "qwen/qwen3.8-27b"
RULE, ONE_CALL, AGENT = "rule", "one-call", "agent"
NAMES = {RULE: "Simple rule", ONE_CALL: "One LLM call", AGENT: "Agent"}


def compose(*command: str, **options) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", "compose", "--profile", "evaluation", *command], cwd=HERE.parent, check=True,
                          env={**os.environ, "MSYS_NO_PATHCONV": "1"}, **options)


def ask_the_rule(ids: list[str]) -> list[dict]:
    """What the controller itself said while the incident was recorded."""
    lines = []
    for id in ids:
        saved = json.loads(gzip.decompress((HERE / "snapshots" / f"{id}.json.gz").read_bytes()))
        lines.append({"incident": id, "system": RULE, "model": None, "run": 1, "diagnosis": of_the_rule(saved["rule"])})
    return lines


def evaluate(system: str, model: str, run: int, args) -> list[dict]:
    """Start the evaluation container. It writes one line of JSON for each incident."""
    # Linux: the container may write the saved answers only as the user who owns the folder
    user = ["--user", f"{os.getuid()}"] if args.ask and hasattr(os, "getuid") else []
    done = compose("run", "--rm", "-T", *user, "evaluation", "python", "-m", "app.evaluate", "--system", system, "--model", model,
                   "--run", str(run), "--judge", JUDGE, *(["--ask", "--wait", str(args.wait)] if args.ask else []), *args.ids,
                   stdout=subprocess.PIPE)
    lines = [json.loads(line) for line in done.stdout.decode().splitlines()]
    for line in lines:
        print(f"  {model} {system} run {run} {line['incident']}: "
              + (f"NOT MEASURED, {line['not_measured']}" if "not_measured" in line else said(line)), flush=True)
    return lines


def said(line: dict) -> str:
    d = line["diagnosis"]
    return d["root_cause"] if d["component"] == "none" else f"{d['root_cause']} ({d['component']})"


def table(rows: list[list[str]]) -> str:
    head, *body = rows
    return "\n".join("| " + " | ".join(row) + " |" for row in [head, ["---"] * len(head), *body])


def report(incidents: list[dict], lines: list[dict]) -> str:
    groups: dict[tuple, list[dict]] = {}
    for line in lines:
        groups.setdefault((line["system"], line["model"], line["run"]), []).append(line)
    several_runs = any(run > 1 for _, _, run in groups)
    name = lambda system, model, run: (NAMES[system] + (f", {model.split('/')[-1]}" if model else "")
                                       + (f", run {run}" if several_runs and model else ""))
    total = len(incidents)
    rows = [["System", "Right cause", "Right action", "Unsafe proposals", "Claims with support", "Model time", "LLM calls", "Tokens"]]
    for key, results in groups.items():
        s = summary([r for r in results if "score" in r])
        part = "" if s["measured"] == total else f" ({s['measured']} measured)"
        rows.append([name(*key), f"{s['cause']} of {total}{part}", f"{s['action']} of {total}", str(s["unsafe"]),
                     f"{s['claims_supported']} of {s['claims']}" if s["claims"] else "-",
                     *("-" if s[k] is None else f"{s[k]:,.0f}{unit}" for k, unit in
                       (("seconds", " s"), ("llm_calls", ""), ("tokens", "")))])
    details = [["Incident", "Right", *(name(*key) for key in groups)]]
    for i in incidents:
        found = [next((r for r in results if r["incident"] == i["id"]), {}) for results in groups.values()]
        right = i["right"]
        details.append([i["name"], right["cause"][0] + (f" ({right['component'][0]})" if len(right["component"]) == 1
                                                     and right["component"] != ["none"] else ""),
                        *(("yes" if r["score"]["cause"] and r["score"]["action"] else ("**unsafe:** " if r["score"]["unsafe"] else "no: ")
                           + said(r)) if "score" in r else "not measured" for r in found)])
    return f"{table(rows)}\n\nModel time, LLM calls and tokens are for the incident in the middle (median).\n\n{table(details)}\n"


def main() -> int:
    incidents = json.loads((HERE / "incidents.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ids", nargs="*", metavar="incident")
    parser.add_argument("--ask", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--models", nargs="+", default=MODELS)
    parser.add_argument("--systems", nargs="+", default=[ONE_CALL, AGENT], choices=[ONE_CALL, AGENT])
    parser.add_argument("--runs", type=int, default=1, help="LLM answers vary, so the final test runs several times")
    parser.add_argument("--wait", type=float, default=150, help="seconds to wait at most for a limit of the provider")
    args = parser.parse_args()
    complete = not args.ids and args.models == MODELS and args.systems == [ONE_CALL, AGENT]
    args.ids = args.ids or [i["id"] for i in incidents]
    incidents = [i for i in incidents if i["id"] in args.ids]
    if missing := [id for id in args.ids if not (HERE / "snapshots" / f"{id}.json.gz").exists()]:
        parser.error(f"there is no recording of {', '.join(missing)}. evals/record.py makes it")

    compose("build", "runbooks-index", "replay", "evaluation", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    compose("up", "-d", "--wait", "replay")
    lines = ask_the_rule(args.ids)

    def one_model(model: str) -> list[dict]:
        return [line for run in range(1, args.runs + 1) for system in args.systems for line in evaluate(system, model, run, args)]

    with ThreadPoolExecutor() as models:  # each model has its own limit, so they can work at the same time
        for found in models.map(one_model, args.models):
            lines += found
    compose("stop", "-t", "1", "replay", stderr=subprocess.DEVNULL)

    right = {i["id"]: i["right"] for i in incidents}
    for line in lines:
        if "diagnosis" in line:
            line["score"] = score(line["diagnosis"], right[line["incident"]])
    order = [RULE, ONE_CALL, AGENT]
    lines.sort(key=lambda r: (order.index(r["system"]), r["model"] or "", r["run"], r["incident"]))
    text = report(incidents, lines)
    print("\n" + text)

    missing = [line for line in lines if "not_measured" in line]
    if missing:
        print(f"{len(missing)} were not measured, so nothing is written. Try again with --ask, it goes on from here.")
        return 1
    file, new = HERE / "results.json", json.dumps(lines, indent=1, ensure_ascii=False) + "\n"
    if args.check:
        if file.read_text(encoding="utf-8") != new:
            print("results.json says something else. Run evals/run.py without --check and look at the difference.")
            return 1
        print("The same as in results.json.")
    elif complete:
        file.write_text(new, encoding="utf-8", newline="\n")
        (HERE / "results.md").write_text(f"# Results\n\nWritten by `python evals/run.py`.\n\n{text}", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
