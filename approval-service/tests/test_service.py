"""Every test uses the real API and a real database."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import httpx
import psycopg
import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker

from app.approvals import BY_HAND, DIAGNOSIS, MAX_TRIES, TRAFFIC_ACTIONS
from conftest import AGENT, decide, proposal, send


def statuses(proposal_shown):
    return [h["status"] for h in proposal_shown["history"]]


# ---------- the normal way ----------

def test_approve_a_rollback(service, person, controller):
    found = send(service)
    assert (found["status"], found["effect"]) == ("waiting", "v2 goes from 10% to 0% of the traffic. v1 gets the rest.")
    assert controller.calls == []  # a proposal alone changes nothing

    done = decide(person, found, reason="v2 is slow").json()
    assert (done["status"], done["decided_by"], done["result"]) == ("done", "vishal", "v2 now gets 0% of the traffic.")
    assert statuses(done) == ["waiting", "acting", "done"]
    assert controller.calls == [("rollback", found["proposal_id"],
                                 {"expected_version": 7, "proposal_id": found["proposal_id"], "approved_by": "vishal"})]


def test_refuse(service, person, controller):
    refused = decide(person, send(service), "refuse", reason="It is only a test").json()
    assert (refused["status"], refused["reason"]) == ("refused", "It is only a test")
    assert controller.calls == []


@pytest.mark.parametrize("now, target", [(100, 50), (50, 25), (25, 10), (10, 0)])
def test_reduce_canary_goes_one_step_down(service, person, controller, now, target):
    controller.v2_percent = now
    found = send(service, proposal("reduce_canary"))
    assert f"from {now}% to {target}%" in found["effect"]
    assert decide(person, found).json()["status"] == "done"
    assert controller.v2_percent == target


def test_a_repair_is_approved_but_done_by_a_person(service, person, controller):
    found = send(service, proposal("fix_dependency", "dependency", "redis"))
    assert found["effect"] == "A person must repair redis. This service changes nothing."
    assert decide(person, found).json()["status"] == "by_hand"
    assert controller.calls == []


# ---------- did it help? ----------

HELPED = {"outcome": "recovered", "text": "v1 has p95 43 ms and 0.0% server errors."}


def report(client, found, body=HELPED, headers=AGENT):
    return client.post(f"/v1/proposals/{found['proposal_id']}/report", json=body, headers=headers)


@pytest.mark.parametrize("new", [proposal(), proposal("fix_dependency", "dependency", "redis")])
def test_the_agent_says_whether_it_helped(service, person, new):
    found = send(service, new)
    assert found["report"] is None
    decide(person, found)
    assert [report(service, found).status_code for _ in range(2)] == [200, 200]  # an answer can get lost
    assert report(service, found, {**HELPED, "outcome": "not_recovered"}).status_code == 409
    assert person.get("/v1/proposals").json()[0]["report"] == HELPED


def test_there_is_no_report_without_an_approval(service, person):
    found = send(service)
    assert report(service, found).status_code == 409
    decide(person, found, "refuse")
    assert report(service, found).status_code == 409


def test_only_the_agent_can_report(service, person):
    found = send(service)
    decide(person, found)
    assert report(person, found, headers={}).status_code == 401


# ---------- only once, and never too late ----------

def test_20_people_click_at_the_same_moment(service, person, controller):
    found = send(service)
    with ThreadPoolExecutor(20) as pool:
        codes = Counter(r.status_code for r in pool.map(lambda _: decide(person, found), range(20)))
    assert codes == {200: 1, 409: 19}
    assert len(controller.calls) == 1


def test_a_decision_cannot_be_changed(service, person, controller):
    found = send(service)
    decide(person, found, "refuse")
    late = decide(person, found, "approve")
    assert late.status_code == 409 and late.json()["detail"] == "This proposal is already refused."
    assert controller.calls == []


def test_an_expired_proposal_does_nothing(service, person, controller, sql):
    found = send(service)
    sql("UPDATE proposals SET expires_at = now() - interval '1 second'")
    late = decide(person, found)
    assert late.status_code == 409 and "expired" in late.json()["detail"]
    assert controller.calls == []
    assert person.get("/v1/proposals").json()[0]["status"] == "expired"


def test_it_expires_between_looking_and_deciding(service, sql):
    """The decision itself checks the time again, and not only the clean-up before it."""
    found = send(service)
    sql("UPDATE proposals SET expires_at = now() - interval '1 second'")
    store = service.app.state.approvals.store
    assert store.decide(found["proposal_id"], "acting", "vishal", None) is None
    assert store.get(found["proposal_id"])["status"] == "waiting"


def test_the_traffic_split_changed_after_the_proposal(service, person, controller):
    found = send(service)
    controller.v2_percent, controller.version = 50, 8
    late = decide(person, found).json()
    assert late["status"] == "outdated" and "Nothing was changed" in late["result"]
    assert controller.v2_percent == 50


# ---------- the controller does not answer ----------

def try_again(service, sql):
    """What the background thread does every 5 seconds, but without waiting."""
    sql("UPDATE proposals SET next_try_at = now()")
    service.app.state.approvals.finish_old_work()


def test_a_lost_answer_is_asked_again_and_happens_once(service, person, controller, sql):
    controller.problems = [httpx.ReadTimeout("lost")]
    found = decide(person, send(service)).json()
    assert found["status"] == "acting" and "did not answer" in found["result"]  # and not "failed"
    try_again(service, sql)
    done = person.get(f"/v1/proposals/{found['proposal_id']}").json()
    assert done["status"] == "done"
    assert len(controller.calls) == 2 and controller.version == 8  # asked twice, changed once


def test_it_gives_up_with_not_known(service, person, controller, sql):
    controller.problems = [(500, "the split is not known now")] * MAX_TRIES
    found = decide(person, send(service)).json()
    for _ in range(MAX_TRIES + 2):
        try_again(service, sql)
    end = person.get(f"/v1/proposals/{found['proposal_id']}").json()
    assert end["status"] == "not_known" and "by hand" in end["result"]
    assert len(controller.calls) == MAX_TRIES


def test_work_continues_after_a_crash(service, person, controller, sql):
    """The approval was saved, and then this service stopped before it called the controller."""
    found = send(service)
    sql("UPDATE proposals SET status = 'acting', decided_by = 'vishal', attempts = 1")
    try_again(service, sql)
    assert person.get(f"/v1/proposals/{found['proposal_id']}").json()["status"] == "done"
    assert len(controller.calls) == 1


def test_a_running_try_is_left_alone(service, controller, sql):
    send(service)
    sql("UPDATE proposals SET status = 'acting', decided_by = 'vishal', next_try_at = now() + interval '40 seconds'")
    service.app.state.approvals.finish_old_work()
    assert controller.calls == []


@pytest.mark.parametrize("code", [401, 422, 502])
def test_a_clear_refusal_is_final(service, person, controller, code):
    controller.problems = [(code, "no")]
    assert decide(person, send(service)).json()["status"] == "failed"


# ---------- who may do what ----------

def test_the_agent_can_never_decide(service, controller):
    found = send(service)
    url = f"/v1/proposals/{found['proposal_id']}"
    assert service.get(url, headers=AGENT).status_code == 200
    assert service.post(url + "/decision", json={"decision": "approve"}, headers=AGENT).status_code == 401
    assert service.get("/v1/proposals", headers=AGENT).status_code == 401
    assert controller.calls == []


@pytest.mark.parametrize("field", ["approved_by", "decided_by", "status", "expires_at"])
def test_the_agent_cannot_add_an_approval_to_its_proposal(service, field):
    reply = service.post("/v1/proposals", json=proposal(**{field: "vishal"}), headers=AGENT)
    assert reply.status_code == 422


def test_a_person_cannot_send_a_proposal(person):
    assert person.post("/v1/proposals", json=proposal()).status_code == 401


def test_nobody_can_decide_without_a_login(service, controller):
    found = send(service)
    assert decide(service, found).status_code == 401
    assert service.get("/v1/proposals").status_code == 401
    assert service.get(f"/v1/proposals/{found['proposal_id']}").status_code == 401
    assert controller.calls == []


@pytest.mark.parametrize("token", [None, "wrong"])
def test_another_page_cannot_click_for_the_person(service, person, controller, token):
    found = send(service)
    del person.headers["X-CSRF-Token"]
    if token:
        person.headers["X-CSRF-Token"] = token
    assert decide(person, found).status_code == 403
    assert controller.calls == []


def test_the_cookie_is_protected(service):
    reply = service.post("/v1/session", json={"name": "vishal", "password": "right-password"})
    cookie = reply.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


def test_wrong_passwords_are_limited(service):
    codes = [service.post("/v1/session", json={"name": "vishal", "password": "guess"}).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]
    assert service.post("/v1/session", json={"name": "vishal", "password": "right-password"}).status_code == 429


def test_after_logging_out_the_old_cookie_is_worthless(person):
    cookie = person.cookies["approval_session"]
    assert person.delete("/v1/session").status_code == 204
    person.cookies.set("approval_session", cookie)
    assert person.get("/v1/session").status_code == 401


def test_an_empty_setting_opens_nothing():
    from app.auth import same
    assert not same("", "")


def test_a_strange_host_is_refused(service):
    assert service.get("/health", headers={"Host": "evil.example"}).status_code == 400


# ---------- what the agent may propose ----------

def refused(service, body, word, code=422):
    reply = service.post("/v1/proposals", json=body, headers=AGENT)
    assert reply.status_code == code and word in str(reply.json()["detail"]), reply.text


def test_proposals_that_break_a_rule(service):
    refused(service, proposal("escalate", "unknown", "none"), "nothing to approve")
    refused(service, proposal("none", "no_fault", "none"), "nothing to approve")
    refused(service, proposal("rollback", component="booking-v1"), "only possible for booking-v2")
    refused(service, proposal("delete_database"), "wrong format")
    refused(service, proposal(evidence=[]), "No tool result was sent for ev_1")
    without_claims = proposal()
    without_claims["diagnosis"]["evidence"] = []
    refused(service, without_claims, "needs evidence")


def test_there_is_nothing_to_roll_back(service, controller):
    controller.v2_percent = 0
    refused(service, proposal(), "no traffic already", 409)


def test_sending_the_same_proposal_again_changes_nothing(service, person):
    body = proposal()
    first = send(service, body)
    again = service.post("/v1/proposals", json=body, headers=AGENT)
    assert again.status_code == 200 and again.json() == first
    refused(service, {**body, "alert": "Something else"}, "different proposal", 409)
    assert len(person.get("/v1/proposals").json()) == 1


def test_a_proposal_that_is_too_large(service):
    huge = proposal()
    huge["evidence"][0]["result"] = {"text": "x" * 300_000}
    refused(service, huge, "too large", 413)


# ---------- the events for Kafka ----------

def told(sql, proposal_id):
    """(status, by) of every event about this proposal. Each one must have the format in contracts/."""
    contract = yaml.safe_load(open("contracts/events.asyncapi.yaml", encoding="utf-8"))
    form = Draft202012Validator({**contract, "$ref": "#/components/messages/proposalChanged/payload"}, format_checker=FormatChecker())
    rows = sql("SELECT id, destination, key, body FROM outbox ORDER BY position").fetchall()
    for id, destination, key, event in rows:
        form.validate(event)
        assert (destination, key, event["id"]) == ("agent.actions", event["data"]["proposal_id"], str(id))
    return [(e["data"]["status"], e["data"]["by"]) for *_, e in rows if e["data"]["proposal_id"] == proposal_id]


def test_every_change_is_told_without_a_name(service, person, sql):
    found = send(service)
    decide(person, found, reason="v2 is slow for Anna Berg")
    assert told(sql, found["proposal_id"]) == [("waiting", "agent"), ("acting", "person"), ("done", "approval-service")]
    everything = sql("SELECT string_agg(body::text, '') FROM outbox").fetchone()[0]
    assert "vishal" not in everything and "Anna" not in everything and "2292" not in everything


def test_a_refusal_and_an_expired_proposal_are_told(service, person, sql):
    refused_one, late = send(service), send(service)
    decide(person, refused_one, "refuse")
    sql("UPDATE proposals SET expires_at = now() WHERE id = %s", (late["proposal_id"],))
    service.app.state.approvals.finish_old_work()
    assert told(sql, refused_one["proposal_id"]) == [("waiting", "agent"), ("refused", "person")]
    assert told(sql, late["proposal_id"]) == [("waiting", "agent"), ("expired", "approval-service")]


def test_what_changes_nothing_is_not_told(service, person, controller, sql):
    """A repeated proposal, a second click, and a try without an answer."""
    body = proposal()
    found = send(service, body)
    assert service.post("/v1/proposals", json=body, headers=AGENT).status_code == 200
    controller.problems = [httpx.ReadTimeout("no answer")]
    decide(person, found)
    assert decide(person, found).status_code == 409
    sql("UPDATE proposals SET next_try_at = now()")
    service.app.state.approvals.finish_old_work()
    assert told(sql, found["proposal_id"]) == [("waiting", "agent"), ("acting", "person"), ("done", "approval-service")]


def test_without_its_event_a_decision_does_not_count(service, person, controller, sql):
    """Both or none. Otherwise the history in Kafka could miss a decision, and nobody would know."""
    found = send(service)
    sql("ALTER TABLE outbox RENAME TO away")
    with pytest.raises(psycopg.errors.UndefinedTable):
        decide(person, found)
    sql("ALTER TABLE away RENAME TO outbox")
    assert service.get(f"/v1/proposals/{found['proposal_id']}", headers=AGENT).json()["status"] == "waiting"
    assert controller.calls == []


# ---------- the shared formats ----------

def test_the_api_and_the_contract_agree(service):
    contract = yaml.safe_load(open("contracts/approval.openapi.yaml", encoding="utf-8"))
    ours = service.app.openapi()["paths"]
    ours.pop("/health")
    assert {p: sorted(m) for p, m in ours.items()} == {p: sorted(m) for p, m in contract["paths"].items()}
    shown = send(service)
    schema = contract["components"]["schemas"]["Proposal"]
    assert set(schema["required"]) <= set(shown) == set(schema["properties"])


def test_every_action_has_a_rule():
    actions = set(DIAGNOSIS.schema["properties"]["action"]["enum"])
    assert actions == TRAFFIC_ACTIONS | set(BY_HAND) | {"none", "escalate"}
