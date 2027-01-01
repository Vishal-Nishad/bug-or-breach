"""Check that the running system works from start to finish, without an LLM. The CI runs it on a fresh system.

    pip install jsonschema pyyaml
    python scripts/smoke_test.py

It makes one booking with test data. It also sets v2 to 0% for some seconds, by approving a proposal, and then back.
"""
import http.cookiejar
import json
import secrets
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import date, timedelta
from pathlib import Path

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = yaml.safe_load((ROOT / "contracts/events.asyncapi.yaml").read_text(encoding="utf-8"))
CONTRACT_TOPICS = [c["address"] for c in CONTRACT["channels"].values() if not c["address"].endswith(".failed")]
BOOKING, MAILHOG = "https://localhost/api/v1", "http://127.0.0.1:8026"
CONTROLLER, PAGE, EVENTS = "http://127.0.0.1:8096/v1", "http://127.0.0.1:8098/v1", "http://127.0.0.1:8099/v1"
WAIT_SECONDS = 120  # for a system that has just started

# The certificate is checked like in a browser. It is our own, so we say that we trust it
browser = urllib.request.build_opener(
    urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=ROOT / "infra/nginx/certs/localhost.crt")),
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(method: str, url: str, body: dict | None = None, **headers: str) -> tuple[int, dict | list | None]:
    request = urllib.request.Request(url, None if body is None else json.dumps(body).encode(), method=method, headers={
        "Content-Type": "application/json", **{name.replace("_", "-"): value for name, value in headers.items()}})
    try:
        with browser.open(request, timeout=15) as reply:
            return reply.status, json.loads(reply.read() or b"null")
    except urllib.error.HTTPError as e:
        if e.code == 429:  # Nginx takes 10 requests a second from one client. It did not pass this one on
            time.sleep(1)
            return call(method, url, body, **headers)
        return e.code, None


def compose(*command: str) -> str:
    return subprocess.run(["docker", "compose", *command], cwd=ROOT, check=True, capture_output=True, text=True,
                          timeout=WAIT_SECONDS).stdout


def inside(service: str, *command: str) -> str:
    return compose("exec", "-T", service, *command)


def messages(topic: str) -> list[str]:
    """Everything that is in this topic now."""
    kafka = lambda tool, *more: inside("kafka", f"/opt/kafka/bin/{tool}.sh", "--bootstrap-server", "kafka:9092", "--topic", topic, *more)
    # Without this number, the reader waits until no event comes for some time. With traffic, that is never. With it, the
    # time can be long: 4 seconds were too short to join its group on a busy computer, and it returned nothing
    until_now = sum(int(partition.rsplit(":", 1)[1]) for partition in kafka("kafka-get-offsets").splitlines())
    if not until_now:
        return []
    return kafka("kafka-console-consumer", "--from-beginning", "--timeout-ms", "30000", "--max-messages", str(until_now)).splitlines()


def events(topic: str, message: str) -> list[dict]:
    """All events of one kind in this topic. Each one must have the format in contracts/, or the event service has put it aside."""
    form = {**CONTRACT, "$ref": f"#/components/messages/{message}/payload"}
    type_ = CONTRACT["components"]["messages"][message]["payload"]["allOf"][1]["properties"]["type"]["const"]
    aside = set(messages(f"{topic}.failed"))
    found = [json.loads(text) for text in messages(topic) if text not in aside]
    found = [event for event in found if event["type"] == type_]
    for event in found:
        jsonschema.validate(event, form, jsonschema.Draft202012Validator, format_checker=jsonschema.FormatChecker())
    return found


def wait_for(what: str, find):
    """Ask again until there is an answer. A part that has just started may refuse the first questions."""
    problem, end = "nothing found", time.monotonic() + WAIT_SECONDS
    while time.monotonic() < end:
        try:
            if found := find():
                print(f"ok: {what}", flush=True)
                return found
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as e:
            problem = getattr(e, "stderr", None) or e
        time.sleep(1)
    raise SystemExit(f"FAILED after {WAIT_SECONDS} seconds: {what}. {problem}")


def check(what: str, ok: bool, found: object = "") -> None:
    if not ok:
        raise SystemExit(f"FAILED: {what}. {found}")
    print(f"ok: {what}", flush=True)


def booking() -> None:
    wait_for("the booking app answers through Nginx with HTTPS", lambda: call("GET", f"{BOOKING}/units/")[0] == 200)
    number = uuid.uuid4().int % 10**10
    address, password = f"smoke-{number}@example.com", secrets.token_urlsafe(16)
    _, guest = call("POST", f"{BOOKING}/guests/", {"name": "Smoke Test", "email": address, "phone": f"{number:010}",
                                                   "password": password})

    def log_in(email: str, password: str) -> dict:
        code, session = call("POST", f"{BOOKING}/sessions/", {"email": email, "password": password})
        return {"Authorization": f"Bearer {session['token']}"} if code == 200 else {}
    check("a wrong password opens nothing", not log_in(address, "a wrong password"))
    me = log_in(address, password)
    staff = log_in(*inside("app", "printenv", "STAFF_EMAIL", "STAFF_PASSWORD").split())
    check("without a login, nobody can read the guests", call("GET", f"{BOOKING}/guests/")[0] == 401)
    check("a guest sees only themselves", call("GET", f"{BOOKING}/guests/", **me)[1] == [guest])
    room = {"name": f"Room {number}", "description": "For a test", "capacity": 2}
    check("a guest cannot add a room", call("POST", f"{BOOKING}/units/", room, **me)[0] == 403)
    _, unit = call("POST", f"{BOOKING}/units/", room, **staff)
    first = date.today() + timedelta(days=30)
    wish = {"guest_id": guest["id"], "unit_id": unit["id"], "check_in_date": f"{first}",
            "check_out_date": f"{first + timedelta(days=2)}"}
    code, booked = call("POST", f"{BOOKING}/reservations/", wish, **me)
    check("a room can be booked", code == 200, f"HTTP {code}")
    check("the same room cannot be booked twice", call("POST", f"{BOOKING}/reservations/", wish, **me)[0] == 409)

    wait_for("the guest gets an email", lambda: call(
        "GET", f"{MAILHOG}/api/v2/search?kind=to&query={urllib.parse.quote(address)}")[1]["total"] == 1)

    wait_for("Kafka has the event of this booking, once", lambda: [
        e["data"]["reservation_id"] for e in events("bookings.events", "bookingCreated")].count(booked["id"]) == 1)

    # The event has no email, only a hash of it
    account = inside("app", "python", "-c", "import sys; from app.logins import pseudonym; print(pseudonym(sys.argv[1]))", address)
    wait_for("Kafka has an event for each try to log in", lambda: [
        e["data"]["outcome"] for e in events("security.logins", "loginAttempted") if e["data"]["account"] == account.strip()
    ] == ["failed", "succeeded"])


ASK_A_TOOL = """
import asyncio, json, sys
from mcp import Client
async def main():
    async with Client("http://localhost:8000/mcp") as tools:
        found = await tools.call_tool(sys.argv[1], json.loads(sys.argv[2]))
        print(json.dumps(found.structured_content))
asyncio.run(main())
"""


def ask(tool: str, **arguments) -> dict:
    return json.loads(inside("mcp-server", "python", "-c", ASK_A_TOOL, tool, json.dumps(arguments)))


def tools() -> None:
    def healthy():
        found = ask("check_dependencies", minutes=2)["dependencies"]
        return len(found) == 4 and all(d["reachable_now"] for d in found.values())
    wait_for("the tools of the agent see Postgres, Redis, RabbitMQ and Kafka", healthy)
    # The agent also works without the runbooks, so nothing else here would notice that they are missing
    wait_for("the search in the runbooks finds something", lambda: ask("search_runbooks", question="Redis is down")["sections"])


COUNT_THE_LOG = """
import httpx, time
def ask(path, **params):
    return httpx.get(f"http://loki:3100/loki/api/v1/{path}", params=params, timeout=30).raise_for_status().json()["data"]["result"]
end = int(time.time()) - 10  # the newest lines are still on their way, and would come between the two questions
lines = ask("query_range", query='{service="app-v2"}', start=end - 300, end=end, limit=5000)
counted = ask("query", query='sum(count_over_time({service="app-v2"}[300s]))', time=end)
print(len({tuple(line) for stream in lines for line in stream["values"]}), counted[0]["value"][1] if counted else 0)
"""


MANY_REQUESTS = """
import urllib.request
for _ in range(1000):
    urllib.request.urlopen("http://localhost:8000/api/v1/units/").read()
"""


def logs() -> None:
    """The log collector once sent a whole log again after a stop, so the agent saw too many errors. In a short log, Loki
    still recognises the repeated lines. So this needs a longer one."""
    inside("app-v2", "python", "-c", MANY_REQUESTS)
    compose("stop", "-t", "2", "app-v2")
    time.sleep(10)  # the collector looks for changes every 5 seconds
    compose("up", "-d", "--no-deps", "--wait", "app-v2", "capture-v2")
    time.sleep(10)
    different, counted = map(int, inside("mcp-server", "python", "-c", COUNT_THE_LOG).split())
    check("no log line is counted twice after a stop", 1000 < different == counted, f"{different} lines, counted as {counted}")


def network() -> None:
    """v2 was just stopped and started, so it has a new network. Its capture must listen there, and not in the old one."""
    def seen():
        inside("app-v2", "python", "-c", MANY_REQUESTS.replace("1000", "100"))
        links = {(link["from"], link["to"]): link for link in ask("analyze_network", minutes=2)["links"]}
        to_redis = links.get(("booking-v2", "redis"), {"packets": 0})
        return to_redis["packets"] >= 200 and to_redis["sent_again_percent"] == 0
    wait_for("the packets of the new v2 are seen, and none gets lost", seen)


def attacks_and_events() -> None:
    """Nobody attacks here. But the logins and the reading of this test must be seen, or an attack would not be seen either."""
    def seen():
        found = ask("get_security_activity", minutes=10)
        logins, read = found["logins"]["now"], found["records_read"]["accounts"]
        return logins["failed"] >= 1 and logins["tries"] > logins["failed"] and read and read[0]["records"] >= 1
    wait_for("the logins are seen, and who read how many records", seen)

    def flows():
        found = ask("get_event_pipeline", minutes=10)
        return all(found["answers_now"].values()) and found["events"]["bookings.events"]["saved"] >= 1
    wait_for("the way of the events is seen, from the booking to the event service", flows)


def approval() -> str:
    names = ("AGENT_TOKEN", "CONTROLLER_TOKEN", "APPROVER_NAME", "APPROVER_PASSWORD")
    secret = dict(zip(names, inside("approval-service", "printenv", *names).split("\n")))
    before = call("GET", f"{CONTROLLER}/canary")[1]
    check("v2 gets a part of the requests", before["v2_percent"] > 0)

    proposal = {
        "proposal_id": str(uuid.uuid4()), "alert": "Smoke test. Nothing is wrong.",
        "diagnosis": {"root_cause": "bad_release", "component": "booking-v2", "confidence": "low", "action": "rollback",
                      "evidence": [{"id": "ev_1", "claim": "This is only a test"}], "ruled_out": []},
        "evidence": [{"id": "ev_1", "tool": "compare_versions", "arguments": {"minutes": 2}, "result": {"versions": {}}}]}
    agent = {"Authorization": f"Bearer {secret['AGENT_TOKEN']}"}
    decision = f"{PAGE}/proposals/{proposal['proposal_id']}/decision"
    check("the agent can propose a rollback", call("POST", f"{PAGE}/proposals", proposal, **agent)[0] == 201)
    check("the agent cannot approve it", call("POST", decision, {"decision": "approve"}, **agent)[0] == 401)

    _, session = call("POST", f"{PAGE}/session", {"name": secret["APPROVER_NAME"], "password": secret["APPROVER_PASSWORD"]})
    code, decided = call("POST", decision, {"decision": "approve", "reason": "Smoke test"}, X_CSRF_Token=session["csrf_token"])
    check("a person can approve it", code == 200 and decided["status"] == "done", decided or f"HTTP {code}")
    after = call("GET", f"{CONTROLLER}/canary")[1]
    check("then v2 gets no requests", after["v2_percent"] == 0)
    code, _ = call("POST", f"{CONTROLLER}/canary/weight", {
        "v2_percent": before["v2_percent"], "expected_version": after["version"], "proposal_id": f"smoke-{uuid.uuid4()}",
        "approved_by": "smoke test",
    }, Authorization=f"Bearer {secret['CONTROLLER_TOKEN']}", Idempotency_Key=str(uuid.uuid4()))
    check(f"v2 gets {before['v2_percent']}% again", code == 200)
    wait_for("Kafka has the event of this change, once", lambda: [
        e["data"].get("proposal_id") for e in events("releases.events", "trafficChanged")].count(proposal["proposal_id"]) == 1)
    return proposal["proposal_id"]


# What the agent saves about an incident, with its own code but without an LLM. All in one transaction, so that a running
# agent never sees it as new work
AN_INCIDENT = """
import asyncio, os, sys
from app.store import Store, connect
async def main():
    async with await connect(os.environ["DATABASE_URL"]) as db:
        store = Store(db)
        await store.setup()
        async with db.transaction():
            id = await store.add("Smoke test. Nothing is wrong.", "none")
            await store.diagnosed(id, {"root_cause": "bad_release", "component": "booking-v2", "confidence": "low",
                                       "action": "rollback"}, {"proposal_id": sys.argv[1]})
            await store.finish(id, {"outcome": "recovered"})
    print(id)
asyncio.run(main())
"""


def timeline(proposal_id: str) -> None:
    incident = compose("run", "--rm", "-T", "--no-deps", "agent", "python", "-c", AN_INCIDENT, proposal_id).split()[-1]
    # From three senders and two topics. The incident was written last here, so it is also last in its timeline
    expected = ["waiting", "acting", "traffic", "done", "traffic", "opened", "diagnosed", "closed"]

    def found():
        _, line = call("GET", f"{EVENTS}/incidents/{incident}")
        events = [e["data"].get("status") or e["type"].split(".")[2 if e["source"] == "/agent" else 1] for e in line["events"]]
        return events[-len(expected):] == expected and line["outcome"] == "recovered"
    wait_for("the timeline of an incident has every event, in the right order", found)
    put_aside = sum(len(messages(f"{topic}.failed")) for topic in CONTRACT_TOPICS)
    for which in ("a replay finds nothing new", "and neither does a second one"):
        said = inside("event-service", "/event-service", "replay", incident)
        wrong = int(said.split(" cannot be saved")[0].split()[-1])
        check(which, said.startswith("0 events were missing") and wrong <= put_aside, said)


if __name__ == "__main__":
    booking()
    tools()
    logs()
    network()
    attacks_and_events()
    timeline(approval())
    print("The system works from start to finish.")
    sys.exit(0)
