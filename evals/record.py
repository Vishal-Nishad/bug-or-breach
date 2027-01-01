"""Record incidents, so that they can be investigated again and again with exactly the same evidence.

    python evals/record.py --build           build the images first, needed once
    python evals/record.py s01 s05           these two, one after the other
    python evals/record.py --copy 2 s02      in a second copy of the system, to record two at the same time

For each incident it starts a private copy of the system with empty data, sends normal traffic for 12 minutes, breaks it
like chaos/break.py, records after 4 more minutes and deletes the copy. Every incident gets the same timetable, so the
times say nothing about the cause. Stop your own system first: a busy computer makes everything look slow.
"""
import argparse
import ctypes
import gzip
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SNAPSHOTS = HERE / "snapshots"
NORMAL_MINUTES, FAULT_MINUTES = 12, 4
STEP_SECONDS, ASLEEP_SECONDS = 5, 60

spec = importlib.util.spec_from_file_location("chaos_break", HERE.parent / "chaos" / "break.py")
chaos = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chaos)

# What these need is started too: both versions, Postgres, Redis, RabbitMQ and Kafka
START = ["nginx", "controller", "outbox-relay", "celery_worker", "mailhog", "alloy", "prometheus", "loki", "kafka-topics",
         "redis-exporter", "postgres-exporter", "kafka-exporter", "network-analyzer", "event-service"]
# v2 and the email worker use the first two. All captures use one image, and so do the faults in the network
BUILD = ["app", "outbox-relay", "controller", "mcp-server", "event-service", "locust", "network-analyzer", "capture-nginx",
         "way-v1"]


def say(text: str) -> None:
    print(f"{datetime.now():%H:%M:%S} {text}", flush=True)


def docker(project: str, *command: str, **options) -> subprocess.CompletedProcess:
    return subprocess.run([*chaos.compose(project), *command], cwd=chaos.ROOT, check=options.pop("check", True),
                          env={**os.environ, "MSYS_NO_PATHCONV": "1"}, **options)


def in_background(project: str, action: str, **options) -> subprocess.Popen:
    command, = chaos.commands(action, project=project, **options)
    return subprocess.Popen(command, cwd=chaos.ROOT, env={**os.environ, "MSYS_NO_PATHCONV": "1"},
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def stay_awake() -> None:
    """Many laptops sleep as soon as the screen goes off. So keep both on until this program ends. A closed lid still wins."""
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000003)  # ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED


def wait(minutes: float) -> None:
    """While the computer sleeps, no user sends anything, and the numbers show a gap that belongs to no fault. So notice it."""
    before = time.time()
    end = before + minutes * 60
    while before < end:
        time.sleep(STEP_SECONDS)
        now = time.time()
        if now - before > ASLEEP_SECONDS:
            raise RuntimeError(f"the computer slept for {now - before:.0f} seconds")
        before = now


def only_one(copy: int) -> socket.socket:
    """Two recorders in the same copy would delete each other's system. The port is free again when this program ends."""
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", 47600 + copy))
    except OSError:
        raise SystemExit(f"Copy {copy} is in use by another recorder")
    return lock


def remove(project: str) -> None:
    """Delete the copy with its data. The name is checked again, because this must never hit another project."""
    if not chaos.RECORDING.fullmatch(project):
        raise ValueError(f"{project} is not a private copy")
    # All profiles, or the parts that only a fault needs stay behind and run on
    docker(project, "--profile", "*", "down", "-v", "--remove-orphans", "-t", "2", capture_output=True)


def record(incident: dict, project: str) -> None:
    say(f"{incident['id']}: start a new copy of the system")
    remove(project)
    try:
        docker(project, "up", "-d", "--no-build", *START, capture_output=True)
        running = [in_background(project, "traffic", minutes=NORMAL_MINUTES + FAULT_MINUTES + 10)]
        wait(NORMAL_MINUTES)
        if incident["fault"]:
            action, *more = incident["fault"]
            say(f"{incident['id']}: {action}")
            if action in chaos.GO_ON:
                running.append(in_background(project, action, **more[0]))
            elif chaos.do(action, project=project):
                raise RuntimeError(f"{action} did not work")
        wait(FAULT_MINUTES)
        if any(p.poll() is not None for p in running):
            raise RuntimeError("the traffic ended too early")
        done = docker(project, "run", "--rm", "--no-deps", "-T", "mcp-server", "python", "-m", "app.record",
                      capture_output=True, check=False)
        text = done.stderr.decode(errors="replace").strip()
        if done.returncode:
            raise RuntimeError(text[-3000:])
        no_answer = sorted(json.loads(gzip.decompress(done.stdout))["down"])
        if no_answer != incident.get("no_answer", []):  # monitoring that fails by accident would be a different incident
            raise RuntimeError(f"no answer from {no_answer}. {text.splitlines()[-1]}")
        SNAPSHOTS.mkdir(exist_ok=True)
        (SNAPSHOTS / f"{incident['id']}.json.gz").write_bytes(done.stdout)
        say(f"{incident['id']}: {text.splitlines()[-1]}")
    finally:
        remove(project)


def main() -> int:
    incidents = {i["id"]: i for i in json.loads((HERE / "incidents.json").read_text(encoding="utf-8"))}
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ids", nargs="*", choices=[*incidents, []])
    parser.add_argument("--copy", type=int, default=1, choices=range(1, 10))
    parser.add_argument("--build", action="store_true")
    args = parser.parse_args()
    project, lock = f"{chaos.PROJECT}-eval-{args.copy}", only_one(args.copy)
    if args.build:
        docker(project, "build", *BUILD)
    stay_awake()
    failed = []
    for id in args.ids:
        try:
            record(incidents[id], project)
        except Exception as e:  # the others can still be recorded
            failed.append(id)
            why = (getattr(e, "stderr", None) or b"").decode(errors="replace").strip()  # what Docker said
            say(f"{id}: NOT RECORDED. {e} {why[-500:]}")
    say(f"finished, {len(args.ids) - len(failed)} of {len(args.ids)} recorded")
    return bool(failed)


if __name__ == "__main__":
    sys.exit(main())
