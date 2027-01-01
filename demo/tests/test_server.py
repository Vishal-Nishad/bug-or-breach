"""The page is open for everybody with the link, so most tests ask what a stranger can do."""
import http.client
import importlib.util
import json
import re
import socket
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


server, chaos = load("demo_server", "demo/server.py"), load("demo_chaos", "chaos/break.py")


class Fake:
    """The system, without Docker. The agent waits until the visitor has decided."""

    def __init__(self, action="rollback"):
        self.did, self.action, self.decided = [], action, threading.Event()
        self.proposal, self.report_problem = None, 0

    def inject(self, fault):
        self.did.append(f"break {fault}")

    def repair(self):
        self.did.append("repair")

    def v2_gets_users(self):
        self.did.append("v2 at 10%")

    def investigate(self, on_line):
        on_line("Investigation 1. Approve or refuse at http://127.0.0.1:8098 when it asks.")
        on_line("10:15:01 compare_versions ok")
        self.proposal = {"proposal_id": "p1", "status": "waiting", "diagnosis": {"action": self.action}}
        assert self.decided.wait(5)
        on_line("10:18:01 report: recovered")
        on_line("")
        on_line("Alert: something")
        on_line("After: recovered.")
        return self.report_problem

    def proposal_since(self, started):
        return self.proposal and dict(self.proposal)

    def decide(self, proposal_id, decision):
        self.did.append(f"{decision} {proposal_id}")
        self.proposal["status"] = "refused" if decision == "refuse" else "done"
        self.decided.set()

    def numbers(self):
        return {"v1": {"p95_ms": 40.0}, "v2": {}}


def until(demo, step):
    for _ in range(500):
        if demo.state()["step"] == step:
            return demo.state()
        time.sleep(0.01)
    pytest.fail(f"never {step}, but {demo.state()}")


def ready(system=None):
    demo = server.Demo(system or Fake(), sleep=lambda seconds: None)
    demo.begin()
    until(demo, "ready")
    demo.system.did.clear()
    return demo


# ---------- one incident ----------

def test_from_the_fault_to_the_recovery():
    demo = ready()
    demo.break_it("slow-v2")
    now = until(demo, "deciding")
    assert now["steps"] == ["compare_versions ok"] and now["proposal"]["proposal_id"] == "p1"
    demo.decide("approve")
    now = until(demo, "finished")
    assert demo.system.did == ["break slow-v2", "approve p1"]  # the approval service does the rollback, not this program
    assert now["report"] == "Alert: something\nAfter: recovered."
    demo.start_again()
    now = until(demo, "ready")
    assert demo.system.did[-2:] == ["repair", "v2 at 10%"]
    assert (now["fault"], now["steps"], now["proposal"], now["report"]) == (None, [], None, None)


def test_a_repair_that_only_a_person_can_do_is_played_by_the_script():
    demo = ready(Fake(action="fix_dependency"))
    demo.break_it("redis-down")
    until(demo, "deciding")
    demo.decide("approve")
    until(demo, "finished")
    assert sorted(demo.system.did) == ["approve p1", "break redis-down", "repair"]


def test_nothing_is_repaired_after_a_refusal():
    demo = ready(Fake(action="fix_dependency"))
    demo.break_it("redis-down")
    until(demo, "deciding")
    demo.decide("refuse")
    until(demo, "finished")
    assert demo.system.did == ["break redis-down", "refuse p1"]


def test_a_problem_is_shown_without_its_details(capsys):
    demo = ready()
    demo.system.inject = lambda fault: 1 / 0
    demo.break_it("slow-v2")
    now = until(demo, "failed")
    assert "division" not in json.dumps(now) and "division" in capsys.readouterr().err
    demo.start_again()
    until(demo, "ready")


def test_an_old_run_changes_nothing_in_the_next_one():
    demo = ready()
    demo.break_it("slow-v2")
    until(demo, "deciding")
    old = demo._run
    demo._change(old, "failed")
    demo.start_again()
    until(demo, "ready")
    demo.system.decided.set()  # only now the agent of the first run ends
    time.sleep(0.1)
    assert demo.state()["step"] == "ready" and demo.state()["report"] is None
    with pytest.raises(server.Old):
        demo._change(old, "finished")


# ---------- what a stranger can do ----------

def test_there_is_never_a_second_crowd_of_users(monkeypatch):
    """When a terminal is closed, the container with the users of the demo goes on. With the next start, that looked like a rush."""
    done = []

    def run(command, **_):
        done.append(command[1])
        return type("Done", (), {"stdout": "old1\nold2\n" if command[1] == "ps" else ""})

    monkeypatch.setattr(server.subprocess, "run", run)
    monkeypatch.setattr(server.subprocess, "Popen", lambda command, **_: done.append(command[2]) or type("Runs", (), {"poll": lambda self: 0})())
    system = server.System({})
    system.traffic()
    assert done == ["ps", "stop", "traffic"]
    system.stop()
    assert done[3:] == ["ps", "stop"]


def test_every_button_is_a_fault_that_exists():
    assert set(server.FAULTS) <= set(chaos.ACTIONS)
    assert server.GO_ON == set(server.FAULTS) & set(chaos.GO_ON)


def test_two_clicks_break_it_once():
    demo = ready()
    demo.break_it("slow-v2")
    with pytest.raises(server.NotNow):
        demo.break_it("redis-down")
    until(demo, "deciding")
    demo.decide("approve")
    with pytest.raises(server.NotNow):
        demo.decide("approve")
    assert demo.system.did.count("break slow-v2") == 1


def test_the_plan_of_the_ai_cannot_be_used_up(monkeypatch):
    monkeypatch.setattr(server, "MAX_RUNS", 0)
    demo = ready()
    with pytest.raises(server.NotNow, match="used up"):
        demo.break_it("slow-v2")
    assert demo.system.did == []


@pytest.fixture
def web(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<p>the page</p>")
    (tmp_path / "assets" / "a.js").write_text("1")
    (tmp_path / "secret.env").write_text("password")
    demo = ready()
    http_server = ThreadingHTTPServer(("127.0.0.1", 0), server.handler(demo, tmp_path))
    threading.Thread(target=http_server.serve_forever, daemon=True).start()

    def ask(method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", http_server.server_port, timeout=5)
        connection.request(method, path, body, {name.replace("_", "-"): value for name, value in headers.items()})
        reply = connection.getresponse()
        return reply.status, reply.read().decode(), reply.headers

    ask.port = http_server.server_port
    yield ask, demo
    http_server.shutdown()


def test_the_page_and_its_rules(web):
    ask, _ = web
    status, text, headers = ask("GET", "/")
    assert (status, text) == (200, "<p>the page</p>")
    assert "default-src 'self'; img-src data:;" in headers["Content-Security-Policy"] and "Python" not in headers["Server"]
    assert ask("GET", "/assets/a.js")[0] == 200
    assert json.loads(ask("GET", "/api/numbers")[1])["v1"] == {"p95_ms": 40.0}


@pytest.mark.parametrize("path", ["/secret.env", "/../server.py", "/assets/../../.env", "/%2e%2e/.env", "/assets", "//etc/passwd", "/v1/proposals"])
def test_no_other_file_can_be_read(web, path):
    assert web[0]("GET", path)[0] == 404


@pytest.mark.parametrize("path, body, headers, code", [
    ("/api/break", '{"fault": "slow-v2"}', {}, 400),                             # a form on another website
    ("/api/break", '{"fault": "slow-v2; rm -rf /"}', {"X_Demo": "1"}, 409),
    ("/api/break", '{"fault": "fix"}', {"X_Demo": "1"}, 409),                    # exists, but has no button
    ("/api/break", '{"fault": ["slow-v2"]}', {"X_Demo": "1"}, 400),
    ("/api/break", '{"fault": "slow-v2", "x": "' + "x" * 300 + '"}', {"X_Demo": "1"}, 400),
    ("/api/break", "not json", {"X_Demo": "1"}, 400),
    ("/api/break", "[]", {"X_Demo": "1"}, 400),
    ("/api/decision", '{"decision": "approve"}', {"X_Demo": "1"}, 409),          # nothing to decide
    ("/api/fix", "{}", {"X_Demo": "1"}, 400),
])
def test_only_the_buttons_work(web, path, body, headers, code):
    ask, demo = web
    assert ask("POST", path, body, **headers)[0] == code
    assert demo.system.did == [] and demo.state()["step"] == "ready"


@pytest.mark.parametrize("headers, body", [("", '{"fault": "slow-v2"}'), ("X-Demo: 1\r\n", "x" * 5000)])
def test_a_refused_request_still_gets_its_answer(web, headers, body):
    """A browser sends the head first and the body a moment later. If the server has closed by then, the answer gets lost."""
    with socket.create_connection(("127.0.0.1", web[0].port), timeout=5) as connection:
        connection.sendall(f"POST /api/break HTTP/1.1\r\nHost: x\r\n{headers}Content-Length: {len(body)}\r\n\r\n".encode())
        time.sleep(0.2)
        connection.sendall(body.encode())
        time.sleep(0.2)
        answer = b"".join(iter(lambda: connection.recv(4096), b""))
    assert b" 400 " in answer and b"Only the buttons" in answer


def test_a_button_works_over_http(web):
    ask, demo = web
    assert ask("POST", "/api/break", '{"fault": "slow-v2"}', X_Demo="1")[0] == 202
    until(demo, "deciding")
    assert ask("POST", "/api/decision", '{"decision": "refuse", "reason": "text"}', X_Demo="1")[0] == 202
    until(demo, "finished")
    assert demo.system.did == ["break slow-v2", "refuse p1"]


def test_the_codespace_opens_only_this_page():
    text = (ROOT / ".devcontainer" / "devcontainer.json").read_text(encoding="utf-8")
    settings = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))
    assert settings["forwardPorts"] == [8100]
    assert settings["otherPortsAttributes"] == {"onAutoForward": "ignore"}
