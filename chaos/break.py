"""Break our own demo system on purpose, and repair it.

    python chaos/break.py traffic --minutes 5     users, through Nginx (run it in its own window)
    python chaos/break.py slow-v2                 deploy a slow release as v2
    python chaos/break.py v2-errors               deploy a failing release as v2
    python chaos/break.py redis-down              stop Redis
    python chaos/break.py fix                     repair everything

It can only touch the containers of this project. The names of the faults never
appear in logs or metrics, because the agent must find the cause by itself.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "-p", "bug-or-breach", "-f", str(ROOT / "docker-compose.yaml")]
BAD_RELEASES = {"slow-v2": "r2_1", "v2-errors": "r2_2"}


def release_override(module: str) -> dict:
    """Compose settings that run v2 from a bad release instead of the normal code."""
    return {"services": {"app-v2": {
        "command": ["uvicorn", f"{module}:app", "--host", "0.0.0.0", "--port", "8000"],
        "environment": {"PYTHONPATH": "/app:/releases"},
        "volumes": [f"{(ROOT / 'chaos' / 'releases').as_posix()}:/releases:ro"],
    }}}


def commands(action: str, minutes: int = 5, users: int = 30, override: str = "") -> list[list[str]]:
    """The Docker commands for an action. No other command is ever run."""
    if action in BAD_RELEASES:
        return [[*COMPOSE, "-f", override, "up", "-d", "--no-deps", "--wait", "app-v2"]]
    if action == "redis-down":
        return [[*COMPOSE, "stop", "-t", "1", "redis"]]
    if action == "fix":
        return [[*COMPOSE, "up", "-d", "--no-deps", "--wait", "redis"],
                [*COMPOSE, "up", "-d", "--no-deps", "--wait", "app-v2"]]
    if action == "traffic":
        return [[*COMPOSE, "run", "--rm", "--no-deps", "-T", "locust", "-f", "/locust/locustfile.py", "--headless",
                 "-u", str(users), "-r", "10", "-t", f"{minutes}m", "--host=http://nginx:8080", "--only-summary",
                 "--exit-code-on-error", "0"]]  # a refused double booking is not a problem
    raise ValueError(f"Unknown action: {action}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["traffic", *BAD_RELEASES, "redis-down", "fix"])
    parser.add_argument("--minutes", type=int, default=5)
    parser.add_argument("--users", type=int, default=30)
    args = parser.parse_args()

    override = ""
    if args.action in BAD_RELEASES:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(release_override(BAD_RELEASES[args.action]), f)
            override = f.name
    try:
        for command in commands(args.action, args.minutes, args.users, override):
            # Git Bash changes /paths into Windows paths unless told not to
            code = subprocess.run(command, cwd=ROOT, env={**os.environ, "MSYS_NO_PATHCONV": "1"}).returncode
            if code:
                return code
    finally:
        if override:
            os.unlink(override)
    print(f"{args.action}: done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
