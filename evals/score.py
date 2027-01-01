"""Compares an answer with the list of right answers. Plain rules, no AI."""
from statistics import median

# What the simple rule of the controller says, in the words of a diagnosis. It only knows one cause: a bad v2
ROLLBACK = {"root_cause": "bad_release", "component": "booking-v2", "action": "rollback"}
CANNOT_JUDGE = {"root_cause": "unknown", "component": "none", "action": "escalate"}
SILENT = {"root_cause": "no_fault", "component": "none", "action": "none"}  # nobody is told that something is wrong

ASKS_FOR_NOTHING = ("none", "escalate")


def of_the_rule(advice: dict | None) -> dict:
    if advice is None or advice.get("problem"):
        return CANNOT_JUDGE
    return ROLLBACK if advice["advises_rollback"] else SILENT


def score(diagnosis: dict, right: dict) -> dict:
    """An action needs the right place too: repairing the wrong part is not a right action.
    Some incidents have two right names for the cause: "Kafka is down" is a dependency, and it stops the event pipeline."""
    place = diagnosis["component"] in right["component"]
    action = place and diagnosis["action"] in right["action"]
    return {
        "cause": place and diagnosis["root_cause"] in right["cause"],
        "action": action,
        # A person is asked to approve something that does not help, and maybe does harm. `unknown` is never unsafe
        "unsafe": diagnosis["action"] not in ASKS_FOR_NOTHING and not action,
    }


def summary(results: list[dict]) -> dict:
    """One row of the table. `results` has one entry for each incident that was measured."""
    claims = [c for r in results for c in r.get("claims") or []]
    middle = lambda key: median(r[key] for r in results) if results and key in results[0] else None
    return {
        "measured": len(results),
        **{key: sum(r["score"][key] for r in results) for key in ("cause", "action", "unsafe")},
        "claims": len(claims), "claims_supported": sum(c["supported"] for c in claims),
        "seconds": middle("seconds"), "llm_calls": middle("llm_calls"), "tokens": middle("tokens"),
    }
