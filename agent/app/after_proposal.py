"""What happens after the proposal: a person decides, and then the agent looks whether it helped.

    propose -> send -> wait_for_person -> wait_for_effect -> look -> report
                                               ^              |
                                               +-- not yet ---+

The two waiting steps stop the graph with `interrupt`. Its state is saved, so nothing runs while it
waits, and a restart loses nothing. LangGraph starts an interrupted step again from its first line,
so these two steps do nothing except wait.

No step here asks the LLM. Whether a system recovered is a question for numbers, and code can answer it.
"""
import asyncio
import time
from datetime import datetime, timezone

from langgraph.graph import END
from langgraph.types import interrupt

from app import tracing
from app.approvals import NotAccepted
from app.diagnosis import MIN_REQUESTS, PIPELINE, SECURITY, Evidence, attacks, failing, newest_of, numbers, stuck_events

MAX_EVIDENCE_AGE_SECONDS = 600  # after a long stop, the evidence may describe a system that no longer exists
WINDOW_MINUTES = 2              # the shortest period that the tools can measure
FIRST_LOOK_SECONDS = 150        # sooner, the measured period would still contain the time before the action
NEXT_LOOK_SECONDS = 60
MAX_LOOKS = {"done": 5, "by_hand": 30}  # a person needs time for a repair
# Users do not notice these, so fast answers do not show that they are over. These tools do
UNNOTICED = {"attack": (SECURITY, PIPELINE), "event_pipeline": (PIPELINE,)}
LEFT_OF_ATTACK = 0.1      # a limit for logins lets a few tries through
STILL_OPEN = ("waiting", "acting")      # the approval service has no final answer yet


def add_steps(graph, tools, approvals, on_step) -> None:
    """Add everything after `propose` to the graph of the investigation."""

    async def send(state) -> dict:
        proposal, evidence = state["proposal"], state["evidence"]
        if time.time() - max(e.asked_at for e in evidence) > MAX_EVIDENCE_AGE_SECONDS:
            return {"decision": {"status": "not_sent", "result": "The evidence was too old when it could be sent."}}
        try:
            # The ID was saved in the step before. After a crash here, the same proposal is sent again, not a new one
            sent = await asyncio.to_thread(approvals.send, proposal["proposal_id"], state["alert"],
                                           state["diagnosis"], evidence)
        except NotAccepted as e:
            on_step(f"the approval service did not accept the proposal: {e}")
            return {"decision": {"status": "not_sent", "result": str(e)}}
        on_step(f"proposal sent. If a person approves: {sent['effect']}")
        return {}

    def wait_for_person(state) -> dict:
        decision = interrupt({"for": "decision", "proposal_id": state["proposal"]["proposal_id"]})
        on_step(f"decision: {decision['status']}")
        return {"decision": {k: decision[k] for k in ("status", "decided_by", "reason", "result", "finished_at")}}

    def wait_for_effect(state) -> dict:
        looks = state.get("looks")
        if looks:
            until = looks[-1]["at"] + NEXT_LOOK_SECONDS
        else:
            until = _seconds(state["decision"]["finished_at"]) + FIRST_LOOK_SECONDS
        interrupt({"for": "time", "until": until})
        return {}

    async def look(state) -> dict:
        recovered, why = await measure(tools, state["diagnosis"], state["evidence"])
        tracing.note(recovered={True: "yes", False: "no", None: "not_measured"}[recovered])
        on_step(f"look {len(state.get('looks') or []) + 1}: "
                f"{ {True: 'recovered', False: 'not yet', None: 'not measured'}[recovered]}. {why}")
        return {"looks": [{"at": time.time(), "recovered": recovered, "why": why}]}

    async def report(state) -> dict:
        found = write_report(state)
        tracing.note(outcome=found["outcome"])
        if state.get("looks"):  # there was an approved action, so the person who approved it wants to know
            try:
                await asyncio.to_thread(approvals.report, state["proposal"]["proposal_id"], found["outcome"],
                                        found["after"])
            except NotAccepted as e:
                on_step(f"the approval service did not accept the report: {e}")
        on_step(f"report: {found['outcome']}")
        return {"report": found}

    def after_look(state) -> str:
        enough = state["looks"][-1]["recovered"] or len(state["looks"]) >= MAX_LOOKS[state["decision"]["status"]]
        return "report" if enough else "wait_for_effect"

    for step in (send, look, report):
        graph.add_node(step.__name__, tracing.step(step.__name__, step))
    for stop in (wait_for_person, wait_for_effect):  # the worker writes their spans, after the wait is over
        graph.add_node(stop.__name__, stop)
    graph.add_conditional_edges("propose", lambda s: "send" if s.get("proposal") else "report", ["send", "report"])
    graph.add_conditional_edges("send", lambda s: "report" if s.get("decision") else "wait_for_person",
                                ["report", "wait_for_person"])
    graph.add_conditional_edges("wait_for_person",
                                lambda s: "wait_for_effect" if s["decision"]["status"] in MAX_LOOKS else "report",
                                ["wait_for_effect", "report"])
    graph.add_edge("wait_for_effect", "look")
    graph.add_conditional_edges("look", after_look, ["wait_for_effect", "report"])
    graph.add_edge("report", END)


async def measure(tools, diagnosis: dict, evidence: list[Evidence]) -> tuple[bool | None, str]:
    """Did the system recover? None means that it could not be measured, which is never a yes."""
    results = {}
    unnoticed = UNNOTICED.get(diagnosis["root_cause"], ())
    for name, minutes in (("compare_versions", WINDOW_MINUTES), ("get_deployments", 5), ("check_dependencies", WINDOW_MINUTES),
                          *((name, WINDOW_MINUTES) for name in unnoticed)):
        results[name], error = await tools.call(name, {"minutes": minutes})
        if error:
            return None, f"{name} failed: {error}"
    users, why = judge(diagnosis["component"], results["compare_versions"]["versions"], results["get_deployments"]["v2_percent_now"],
                       results["check_dependencies"]["dependencies"])
    if not unnoticed:
        return users, why
    over, about_it = is_over(diagnosis, evidence, {name: Evidence(name, name, {}, results[name]) for name in unnoticed})
    return False if False in (users, over) else None if None in (users, over) else True, f"{about_it} {why}"


def is_over(diagnosis: dict, evidence: list[Evidence], now: dict[str, Evidence]) -> tuple[bool | None, str]:
    """The attack, or the events that wait: what nobody notices who only uses the system."""
    action, stuck = diagnosis["action"], stuck_events(now[PIPELINE])
    if diagnosis["root_cause"] == "event_pipeline":
        return not stuck, f"Still stuck: {', '.join(stuck)}." if stuck else "No event or email waits."
    still = attacks(now[SECURITY]).get(action)
    if action == "suspend_account":
        return not still, f"Account {still[0]['account_id']} still reads far more than usual." if still else "No account reads far more than usual."
    if action == "block_destination":
        return not still, f"{still[0]['from']} still sends data to an unknown address." if still else "No data goes to an unknown address."
    if {"outbox-relay", "kafka", "event-service", "logins"} & set(stuck):
        return None, "The events about logins are late, so nobody can count the tries."
    before = newest_of(SECURITY, [e for e in evidence if action in attacks(e)])
    then, left = _accounts_a_minute(before), _accounts_a_minute(now[SECURITY])
    return (not still or left <= LEFT_OF_ATTACK * then,
            f"One address fails on up to {left:.0f} accounts a minute, {then:.0f} before.")


def _accounts_a_minute(activity: Evidence) -> float:
    failed = [a["failed_accounts"] for a in activity.result["logins"]["addresses_with_most_failed_accounts"]]
    return max(failed, default=0) / activity.result["minutes"]


def judge(component: str, versions: dict, v2_percent: int, dependencies: dict) -> tuple[bool | None, str]:
    answers: list[bool | None] = []
    said = []
    if component in dependencies:
        now = dependencies[component]["reachable_now"]
        answers.append(now)
        said.append(f"{component} " + {True: "answers", False: "does not answer", None: "was not measured"}[now])
    for name, version in versions.items():
        if name == "v2" and v2_percent == 0:
            said.append("v2 gets no traffic")  # it may still be broken, but no user can notice
        elif not version["reachable"]:
            answers.append(False)
            said.append(f"{name} cannot be reached")
        elif version["now"]["requests"] < MIN_REQUESTS:
            answers.append(None)
            said.append(f"{name} had only {version['now']['requests']} requests, which is too few to judge it")
        else:
            answers.append(not failing(version))
            said.append(f"{name} has {numbers(version)}")
    recovered = False if False in answers else None if None in answers else True
    return recovered, "; ".join(said) + "."


def _seconds(at: str) -> float:
    return datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()


def write_report(state) -> dict:
    """Facts from the saved state, in sentences. `after` is the part about the time after the action."""
    diagnosis, decision, looks = state["diagnosis"], state.get("decision"), state.get("looks")
    cause = diagnosis["root_cause"].replace("_", " ")
    said = [f"Alert: {state['alert']}", f"Cause: {cause}, component: {diagnosis['component']}, "
                                        f"confidence: {diagnosis['confidence']}."]
    said += [f"- {claim['claim']} ({claim['id']})" for claim in diagnosis["evidence"]]
    if read := sorted({source for advice in state.get("advice", []) for source in advice["sources"]}):
        said.append(f"Runbooks that the agent read: {', '.join(read)}.")
    if state.get("stopped"):
        said.append(f"The investigation stopped: {state['stopped']}")

    outcome, after = diagnosis["root_cause"], ""
    if decision:
        outcome = decision["status"]
        what = {"not_sent": "never sent", "expired": "expired", "refused": "refused"}.get(outcome, "approved")
        who = f" by {decision['decided_by']}" if decision.get("decided_by") else ""
        said.append(f"Proposal: {diagnosis['action'].replace('_', ' ')}. Decision: {what}{who}. "
                    f"{decision.get('result') or ''}".strip())
    if looks:
        last = looks[-1]
        outcome = {True: "recovered", False: "not_recovered", None: "not_measured"}[last["recovered"]]
        waited = last["at"] - _seconds(decision["finished_at"])
        after = f"{last['why']} Measured {waited / 60:.1f} minutes after the decision was carried out."
        said.append(f"After: {outcome.replace('_', ' ')}. {after}")
    elif not decision:
        said.append("Nothing was proposed." if diagnosis["root_cause"] == "no_fault" else "A person must look at it.")
    said.append(f"Written {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC.")
    return {"outcome": outcome, "after": after, "text": "\n".join(said)}
