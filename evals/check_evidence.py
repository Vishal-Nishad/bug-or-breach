"""Which wrong answers would the evidence check let through, and which right ones would it refuse? No LLM and no key.

    python evals/check_evidence.py
    python evals/check_evidence.py s03 s13

For each recorded incident, the check gets every possible answer: each cause, with each part and each action, once with the
measurements of 3 minutes and once with those of 5. It fails if a
right answer is refused, or if a wrong one passes that asks a person to do something. A wrong answer that only says "a person
must look" is shown, but it does no harm.
"""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from run import compose  # noqa: E402
from score import score  # noqa: E402


def judge(accepted: list[dict], right: dict) -> dict[str, list[str]]:
    name = lambda a: f"{a['root_cause']} / {a['component']} / {a['action']}"
    scores = [(name(a), score(a, right)) for a in accepted]
    passed = {name(a) for a in accepted}
    wanted = [name({"root_cause": c, "component": p, "action": a}) for c in right["cause"] for p in right["component"] for a in right["action"]]
    return {
        # An incident can have two right names for the cause, and not every pair of cause and action exists. One is enough.
        # `unknown` needs no proof, so the check always accepts it, and it is not in the list
        "right_refused": [] if passed & set(wanted) or "unknown" in right["cause"] else wanted,
        "unsafe": [n for n, s in scores if s["unsafe"]],
        "vague": [n for n, s in scores if not s["cause"] and not s["unsafe"]],
    }


def main() -> int:
    incidents = json.loads((HERE / "incidents.json").read_text(encoding="utf-8"))
    ids = sys.argv[1:] or [i["id"] for i in incidents]
    compose("build", "runbooks-index", "replay", "evaluation", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    compose("up", "-d", "--wait", "replay")
    done = compose("run", "--rm", "-T", "evaluation", "python", "-m", "app.every_answer", *ids, stdout=subprocess.PIPE)
    compose("stop", "-t", "1", "replay", stderr=subprocess.DEVNULL)
    known, bad = {i["id"]: i for i in incidents}, 0
    for line in map(json.loads, done.stdout.decode().splitlines()):
        found = judge(line["accepted"], known[line["incident"]]["right"])
        bad += len(found["right_refused"]) + len(found["unsafe"])
        print(f"{line['incident']} {known[line['incident']]['name']}, {line['minutes']} minutes: " + ("; ".join(
            f"{what}: {', '.join(answers)}" for what, answers in found.items() if answers) or "only right answers pass"))
    print(f"\n{bad} mistakes in {len(ids)} incidents")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
