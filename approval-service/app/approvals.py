"""What may be approved, and what happens after a decision."""
import json
import logging
from pathlib import Path

from jsonschema import Draft202012Validator

from app import tracing
from app.controller import Controller, ControllerDown
from app.store import Store

logger = logging.getLogger("approval-service")

DIAGNOSIS = Draft202012Validator(json.loads(
    (Path(__file__).resolve().parents[1] / "contracts" / "diagnosis.schema.json").read_text(encoding="utf-8")))

PROPOSAL_MINUTES = 10  # decided here, not by the agent: an old proposal may no longer fit the situation
MAX_TRIES = 5
STEPS = [0, 10, 25, 50, 100]  # the shares that the controller allows

# The only two actions that this service carries out itself, and only for v2
TRAFFIC_ACTIONS = {"rollback", "reduce_canary"}
# For these, a person approves and also does the repair. No service has the power to do it.
BY_HAND = {
    "fix_dependency": "A person must repair {component}. This service changes nothing.",
    "rate_limit": "A person must limit the traffic. This service changes nothing.",
    "limit_logins": "A person must limit the logins. This service changes nothing.",
    "suspend_account": "A person must suspend the account. This service changes nothing.",
    "block_destination": "A person must block the destination. This service changes nothing.",
}


class NotAllowed(Exception):
    """The proposal breaks a rule."""


class NothingToDo(Exception):
    pass


class TooLate(Exception):
    def __init__(self, status: str):
        super().__init__(f"This proposal is already {status.replace('_', ' ')}.")


class Approvals:
    def __init__(self, store: Store, controller: Controller):
        self.store, self._controller = store, controller

    def submit(self, new: dict) -> tuple[dict, bool]:
        """Save a proposal from the agent. The agent is not trusted, so everything is checked again here."""
        for error in DIAGNOSIS.iter_errors(new["diagnosis"]):
            raise NotAllowed(f"The diagnosis has the wrong format: {error.message[:200]}")
        diagnosis = new["diagnosis"]
        action = diagnosis["action"]
        if action not in TRAFFIC_ACTIONS and action not in BY_HAND:
            raise NotAllowed(f"There is nothing to approve for the action {action}.")
        if action in TRAFFIC_ACTIONS and diagnosis["component"] != "booking-v2":
            raise NotAllowed(f"{action} is only possible for booking-v2.")
        if not diagnosis["evidence"]:
            raise NotAllowed("A proposal needs evidence.")
        missing = {claim["id"] for claim in diagnosis["evidence"]} - {e["id"] for e in new["evidence"]}
        if missing:
            raise NotAllowed(f"No tool result was sent for {', '.join(sorted(missing))}.")

        saved = self.store.already_sent(new)
        if saved:
            return saved, False
        v2_percent, version = self._controller.split()
        effect, target = _effect(action, diagnosis["component"], v2_percent)
        return self.store.create(new, effect, target, version, PROPOSAL_MINUTES, tracing.here())

    def decide(self, proposal_id, approve: bool, by: str, reason: str | None) -> dict | None:
        self.store.expire()
        proposal = self.store.get(proposal_id)
        if proposal is None:
            return None
        status = "refused" if not approve else "by_hand" if proposal["target_percent"] is None else "acting"
        decided = self.store.decide(proposal_id, status, by, reason)
        if decided is None:
            raise TooLate(self.store.get(proposal_id)["status"])
        logger.info("%s: %s by a person", proposal_id, status)
        if status == "acting":  # saved first. If this service stops now, `finish_old_work` continues later
            self._act(decided)
        return self.store.get(proposal_id)

    def finish_old_work(self) -> None:
        self.store.expire()
        while (proposal := self.store.take_unfinished()) is not None:
            self._act(proposal)

    def _act(self, proposal: dict) -> None:
        with tracing.action(proposal) as span:
            status, text = self._controller.carry_out(proposal)
            tracing.result(span, status)
        logger.info("%s: try %s: %s", proposal["id"], proposal["attempts"], status)
        if status != "no_answer":
            self.store.finish(proposal["id"], status, text)
        elif proposal["attempts"] >= MAX_TRIES:
            self.store.finish(proposal["id"], "not_known",
                              f"{text} Tried {MAX_TRIES} times. Look at the traffic split by hand.")
        else:
            self.store.try_later(proposal["id"], text, seconds=5 * proposal["attempts"])


def _effect(action: str, component: str, v2_percent: int) -> tuple[str, int | None]:
    if action in BY_HAND:
        return BY_HAND[action].format(component=component), None
    if v2_percent == 0:
        raise NothingToDo("v2 gets no traffic already.")
    target = 0 if action == "rollback" else max(step for step in STEPS if step < v2_percent)
    return f"v2 goes from {v2_percent}% to {target}% of the traffic. v1 gets the rest.", target


__all__ = ["Approvals", "ControllerDown", "NotAllowed", "NothingToDo", "TooLate"]
