"""The live demo: one page with fixed buttons, in front of the real system.

    python demo/server.py            http://127.0.0.1:8100, for a system that runs already. demo/start.sh starts everything

A visitor picks a fault, the agent investigates, and the visitor approves or refuses. This program does what a person does at
the keyboard otherwise: it runs chaos/break.py, gives the agent the alert, and logs in at the approval service.

It is the only part that strangers may reach, so it accepts almost nothing: the name of a fault from a fixed list, "approve" or
"refuse", and "start again". No text of a visitor ever reaches a command, the agent or a log. Everybody with the link sees and
controls the same system, because there is only one.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "web" / "dist-demo"
APPROVALS, CONTROLLER, PROMETHEUS = "http://127.0.0.1:8097/v1", "http://127.0.0.1:8096/v1", "http://127.0.0.1:9091/api/v1/query"
REQUESTS, LATENCY = "reservation_api_requests_total", "reservation_api_request_latency_seconds_bucket"
ALERT = "Users say that booking has problems in the last few minutes."  # the same words for every fault

# What a visitor may break: the name for chaos/break.py, the group, the text on the button, and what is shown afterwards
FAULTS = {
    "slow-v2": ("Bug", "Release a slow v2", "The new release v2 has a slow query. v1 is fine."),
    "v2-errors": ("Bug", "Release a v2 that fails", "The new release v2 fails on some requests. v1 is fine."),
    "v2-broken-login": ("Bug", "Release a v2 that refuses right passwords",
                        "The new release v2 refuses right passwords. It looks like an attack, but nobody attacks."),
    "redis-down": ("Dependency", "Stop Redis", "Redis is stopped. Both versions need it."),
    "kafka-down": ("Dependency", "Stop Kafka", "Kafka is stopped. Booking works, but no event arrives anywhere."),
    "v2-loses-packets": ("Network", "Lose packets of v2", "5% of the packets of v2 get lost. Its code is fine."),
    "redis-far-away": ("Network", "Put Redis far away", "Everything the app asks Redis arrives 300 ms later. Redis itself is fast."),
    "postgres-breaks-off": ("Network", "Break off connections to Postgres",
                            "Connections to Postgres break off on the way. Postgres itself is fine."),
    "stolen-passwords": ("Attack", "Try stolen passwords", "Three addresses try 1,000 emails and passwords from another website."),
    "copies-all-guests": ("Attack", "Copy all guests with a stolen account", "Somebody uses a receptionist's account to read all guests."),
    "server-sends-data": ("Attack", "Send data out of a server", "A program inside v1 sends data to an unknown address."),
}
GO_ON = {"stolen-passwords", "copies-all-guests"}

WARM_UP_SECONDS = 600  # before that, normal traffic looks like the start of a rush
WAIT_SECONDS = 150     # after a fault. The tools measure at least the last 2 minutes
CALM_SECONDS = 180     # after a repair. Otherwise the next investigation still sees the last fault
MAX_RUNS = 12          # an investigation needs about 12,000 tokens of the LLM, and a day has 200,000 for free
MAX_BODY = 200
READ_AND_FORGET = 10_000  # bytes of a request that is refused
MAX_STEPS = 60
EMPTY = {"steps": [], "proposal": None, "report": None, "problem": None}
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css"}
SAFE = {  # the same rules as in web/nginx.conf, and `data:` for the empty icon of the page
    "Content-Security-Policy": "default-src 'self'; img-src data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store",
}


class NotNow(Exception):
    """The button does not fit to what is happening at this moment."""


class System:
    """Everything that reaches the real system. The tests use another one."""

    def __init__(self, settings: dict[str, str]):
        self.settings = settings
        self._cookie = self._csrf = ""
        self._background: list[subprocess.Popen] = []

    # ---------- commands. Each one is fixed ----------

    def _break(self, *arguments: str) -> list[str]:
        return [sys.executable, str(ROOT / "chaos" / "break.py"), *arguments]

    def _start(self, command: list[str]) -> subprocess.Popen:
        started = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._background.append(started)
        return started

    def traffic(self) -> subprocess.Popen:
        self._no_traffic()
        return self._start(self._break("traffic", "--minutes", "600"))

    def _no_traffic(self) -> None:
        """The users of an earlier start. Their container goes on when a terminal is closed, and two crowds look like a rush."""
        ours = [part for name, value in {"project": "bug-or-breach", "service": "locust", "oneoff": "True"}.items()
                for part in ("--filter", f"label=com.docker.compose.{name}={value}")]
        left = subprocess.run(["docker", "ps", "-q", *ours], capture_output=True, text=True, check=True).stdout.split()
        if left:
            subprocess.run(["docker", "stop", "-t", "2", *left], capture_output=True, check=True)

    def inject(self, fault: str) -> None:
        if fault in GO_ON:
            self._start(self._break(fault, "--minutes", "12"))
        else:
            subprocess.run(self._break(fault), cwd=ROOT, check=True, capture_output=True, timeout=300)

    def repair(self) -> None:
        subprocess.run(self._break("fix"), cwd=ROOT, check=True, capture_output=True, timeout=300)

    def v2_gets_users(self) -> None:
        now, _ = call("GET", f"{CONTROLLER}/canary")
        if now["v2_percent"] != 10:
            call("POST", f"{CONTROLLER}/canary/weight", {
                "v2_percent": 10, "expected_version": now["version"], "proposal_id": f"demo-{uuid.uuid4()}", "approved_by": "the demo",
            }, {"Authorization": f"Bearer {self.settings['CONTROLLER_TOKEN']}", "Idempotency-Key": str(uuid.uuid4())})

    def investigate(self, on_line) -> int:
        """Give the agent the alert, and follow its work until it is finished."""
        agent = subprocess.Popen(["docker", "compose", "exec", "-T", "agent", "python", "-m", "app.incident", ALERT], cwd=ROOT,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8")
        self._background.append(agent)
        for line in agent.stdout:
            on_line(line.rstrip("\n"))
        return agent.wait()

    def stop(self) -> None:
        for started in self._background:
            if started.poll() is None:
                started.terminate()
        self._no_traffic()

    # ---------- the approval service ----------

    def _as_a_person(self, method: str, path: str, body: dict | None = None):
        for _ in range(2):
            if self._csrf:
                try:
                    return call(method, APPROVALS + path, body, {"Cookie": self._cookie, "X-CSRF-Token": self._csrf})[0]
                except urllib.error.HTTPError as e:
                    if e.code != 401:  # logged out, for example because the service was restarted
                        raise
            session, headers = call("POST", f"{APPROVALS}/session", {
                "name": self.settings["APPROVER_NAME"], "password": self.settings["APPROVER_PASSWORD"]})
            self._cookie, self._csrf = headers["Set-Cookie"].partition(";")[0], session["csrf_token"]
        raise PermissionError("The approval service does not accept the login")

    def proposal_since(self, started: float) -> dict | None:
        newest = self._as_a_person("GET", "/proposals")
        return next((p for p in newest if datetime.fromisoformat(p["created_at"].replace("Z", "+00:00")).timestamp() >= started), None)

    def decide(self, proposal_id: str, decision: str) -> None:
        self._as_a_person("POST", f"/proposals/{proposal_id}/decision", {"decision": decision, "reason": None})

    # ---------- the numbers on the page ----------

    def numbers(self) -> dict:
        """What the last minute looked like. A version without requests has no numbers."""
        found: dict[str, dict] = {"v1": {}, "v2": {}}
        for name, query in {
            "requests_per_second": f"sum by (version) (rate({REQUESTS}[1m]))",
            "error_percent": f'100 * sum by (version) (rate({REQUESTS}{{status=~"5.."}}[1m])) / sum by (version) (rate({REQUESTS}[1m]))',
            "p95_ms": f"1000 * histogram_quantile(0.95, sum by (version, le) (rate({LATENCY}[1m])))",
        }.items():
            answer, _ = call("GET", f"{PROMETHEUS}?{urllib.parse.urlencode({'query': query})}")
            for series in answer["data"]["result"]:
                value = float(series["value"][1])
                if series["metric"].get("version") in found and value == value:  # not NaN
                    found[series["metric"]["version"]][name] = round(value) if name == "p95_ms" else round(value, 1)
        return found


def call(method: str, url: str, body: dict | None = None, headers: dict | None = None):
    request = urllib.request.Request(url, None if body is None else json.dumps(body).encode(), method=method,
                                     headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(request, timeout=45) as reply:  # the controller can need 24 seconds
        return json.loads(reply.read() or b"null"), reply.headers


class Old(Exception):
    """This work belongs to a run that is over. What it finds must not appear in the next one."""


class Demo:
    """One fault at a time: ready, breaking, waiting, investigating, deciding, checking, finished, and again."""

    def __init__(self, system, clock=time.time, sleep=time.sleep):
        self.system, self.clock, self.sleep = system, clock, sleep
        self._lock = threading.Lock()
        self._run = 0  # goes up with each new run and with each new start
        self.used = 0
        self._state: dict = {}
        self._change(0, "starting")

    def _change(self, run: int, step: str | None = None, only_from: tuple[str, ...] = (), **more) -> bool:
        with self._lock:
            if run != self._run:
                raise Old()
            if only_from and self._state["step"] not in only_from:
                return False
            if step:
                more |= {"step": step, "since": self.clock(), "until": None} | more
            self._state |= more
            return True

    def _claim(self, wanted: tuple[str, ...], step: str, work, *arguments, new: bool = True, **more) -> None:
        """Take over from the last step, and work in the background. After two clicks at the same moment, only one goes on."""
        with self._lock:
            if self._state["step"] not in wanted:
                raise NotNow("Something else is happening at the moment.")
            self._run += new
            run = self._run
            self._state |= {"step": step, "since": self.clock(), "until": None, **more}
        threading.Thread(target=self._guard, args=(run, work, *arguments), daemon=True).start()

    def state(self) -> dict:
        with self._lock:
            now = dict(self._state)
        return {**now, "now": self.clock(), "runs_left": MAX_RUNS - self.used, "alert": ALERT,
                "broken": FAULTS[now["fault"]][2] if now.get("fault") else None,
                "faults": [{"id": id, "group": group, "label": label} for id, (group, label, _) in FAULTS.items()]}

    # ---------- the three buttons ----------

    def break_it(self, fault: str) -> None:
        if fault not in FAULTS:
            raise NotNow("There is no such button.")
        if self.used >= MAX_RUNS:
            raise NotNow("The free AI plan is used up for this demo.")
        self._claim(("ready",), "breaking", self._break, fault, fault=fault, **EMPTY)
        self.used += 1

    def decide(self, decision: str) -> None:
        if decision not in ("approve", "refuse"):
            raise NotNow("Only approve or refuse.")
        self._claim(("deciding",), "acting", self._act, decision, new=False)

    def start_again(self) -> None:
        self._claim(("finished", "failed"), "repairing", self._reset, CALM_SECONDS, fault=None, **EMPTY)

    def begin(self) -> None:
        self._claim(("starting",), "starting", self._reset, WARM_UP_SECONDS, fault=None, **EMPTY)

    # ---------- what happens after a button ----------

    def _guard(self, run: int, work, *arguments) -> None:
        try:
            try:
                work(run, *arguments)
            except Old:
                raise
            except Exception as e:  # the page must say it. The details are only for my terminal
                print(f"{type(e).__name__}: {getattr(e, 'stderr', None) or e}", file=sys.stderr, flush=True)
                self._change(run, "failed", problem="Something in the demo did not work. Start again repairs everything.")
        except Old:
            pass

    def _pause(self, run: int, step: str, seconds: float) -> None:
        self._change(run, step, until=self.clock() + seconds)
        self.sleep(seconds)

    def _reset(self, run: int, seconds: float) -> None:
        self.system.repair()
        self.system.v2_gets_users()
        self._pause(run, "calming", seconds)
        self._change(run, "ready")

    def _break(self, run: int, fault: str) -> None:
        self.system.inject(fault)
        self._pause(run, "waiting", WAIT_SECONDS)
        started = self.clock()
        self._change(run, "investigating")
        ended = threading.Event()
        watcher = threading.Thread(target=self._guard, args=(run, self._watch, started, ended), daemon=True)
        watcher.start()
        steps: list[str] = []
        report: list[str] = []

        def on_line(line: str) -> None:
            if report or not line:  # an empty line stands between the steps and the report
                report.append(line)
            elif line[:2].isdigit():
                steps.append(line[9:])  # without the time, which is the one of the container
                self._change(run, steps=steps[-MAX_STEPS:])

        code = self.system.investigate(on_line)
        ended.set()
        watcher.join(timeout=60)
        if code:
            raise RuntimeError("the agent failed: " + " ".join(report))
        self._change(run, "finished", report="\n".join(report).strip())

    def _watch(self, run: int, started: float, ended: threading.Event) -> None:
        """Bring the proposal to the page, with its state and the report of the agent."""
        while True:
            last = ended.is_set()  # then one more look, for the report
            try:
                if found := self.system.proposal_since(started):
                    self._change(run, proposal=found)
                    if found["status"] == "waiting":
                        self._change(run, "deciding", only_from=("investigating",))
            except OSError as e:
                print(f"cannot read the proposals: {e}", file=sys.stderr, flush=True)
            if last:
                return
            ended.wait(1)

    def _act(self, run: int, decision: str) -> None:
        proposal = self._state["proposal"]
        self.system.decide(proposal["proposal_id"], decision)
        if decision == "refuse":
            return  # the agent ends the incident by itself, and `_break` shows it
        if proposal["diagnosis"]["action"] not in ("rollback", "reduce_canary"):
            self._change(run, "repairing_by_hand", only_from=("acting",))
            self.system.repair()  # a person would do this. In the demo, a script plays the person
        self._change(run, "checking", only_from=("acting", "repairing_by_hand"))


# ---------- HTTP ----------

def handler(demo: Demo, page: Path):
    files = {f"/{f.relative_to(page).as_posix()}": f for f in page.rglob("*") if f.is_file() and f.suffix in TYPES}
    if "/index.html" not in files:
        raise SystemExit(f"{page} has no page. Build it with: docker build --target demo --output web/dist-demo web")
    files["/"] = files["/index.html"]

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version, timeout = "demo", "", 20

        def do_GET(self):
            path = self.path.partition("?")[0]
            if path == "/api/state":
                self._json(200, demo.state())
            elif path == "/api/numbers":
                try:
                    self._json(200, demo.system.numbers())
                except (OSError, ValueError, KeyError):
                    self._json(503, {"detail": "Prometheus does not answer."})
            elif path in files:  # a fixed list, so no path can lead to another file
                self._send(200, TYPES[files[path].suffix], files[path].read_bytes())
            else:
                self._json(404, {"detail": "Not here."})

        def do_POST(self):
            size = self.headers.get("Content-Length", "")
            # Another website can make a browser send a form, but not with this header
            if self.headers.get("X-Demo") != "1" or not size.isdigit() or int(size) > MAX_BODY:
                self.close_connection = True
                # Closing before everything is read cuts the connection, and the browser can lose the answer
                self.rfile.read(min(int(size), READ_AND_FORGET) if size.isdigit() else 0)
                return self._json(400, {"detail": "Only the buttons of this page may do that."})
            try:
                body = json.loads(self.rfile.read(int(size)))
                {"/api/break": lambda: demo.break_it(body["fault"]), "/api/decision": lambda: demo.decide(body["decision"]),
                 "/api/again": demo.start_again}[self.path]()
            except NotNow as e:
                return self._json(409, {"detail": str(e)})
            except (KeyError, TypeError, ValueError):
                return self._json(400, {"detail": "Only the buttons of this page may do that."})
            self._json(202, demo.state())

        def _json(self, code: int, data: dict) -> None:
            self._send(code, "application/json", json.dumps(data).encode())

        def _send(self, code: int, type_: str, data: bytes) -> None:
            self.send_response(code)
            for name, value in {**SAFE, "Content-Type": type_, "Content-Length": str(len(data))}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass  # an address of a visitor is personal data, and nobody needs it here

    return Handler


def settings() -> dict[str, str]:
    """The passwords from .env. A value that is set in the terminal wins, as in Docker Compose."""
    lines = (ROOT / ".env").read_text(encoding="utf-8").splitlines()
    found = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    return {**found, **{name: os.environ[name] for name in found if os.environ.get(name)}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8100)
    args = parser.parse_args()
    system = System(settings())
    demo = Demo(system)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler(demo, PAGE))
    system.traffic()
    demo.begin()
    print(f"The demo is at http://127.0.0.1:{args.port}. Its buttons work after {WARM_UP_SECONDS // 60} minutes. Ctrl+C ends it.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Repairing everything", flush=True)
        system.stop()
        system.repair()


if __name__ == "__main__":
    main()
