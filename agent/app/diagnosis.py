"""The diagnosis format, and the check that every diagnosis must pass.

The check is normal code, not AI. It can only refuse an answer. It never suggests
the right cause, because then we would be testing this file and not the agent.
"""
import json
import re
from dataclasses import dataclass
from itertools import takewhile
from pathlib import Path
from statistics import median

SCHEMA = json.loads(
    (Path(__file__).resolve().parents[2] / "contracts" / "diagnosis.schema.json").read_text(encoding="utf-8"))

# What may be proposed for each cause. Text in a log can never add to this list.
ACTIONS = {
    "bad_release": {"rollback", "reduce_canary", "escalate"},
    "dependency": {"fix_dependency", "escalate"},
    "event_pipeline": {"fix_dependency", "escalate"},
    "network": {"escalate"},
    "traffic": {"rate_limit", "escalate"},
    "attack": {"rate_limit", "limit_logins", "suspend_account", "block_destination", "escalate"},
    "no_fault": {"none"},
    "unknown": {"escalate"},
}
COMPONENTS = {
    "bad_release": {"booking-v2"},  # v2 is the only version that is being released
    "dependency": {"redis", "postgres", "rabbitmq"},
    "no_fault": {"none"},
}
# The tool that can show each cause. The tools for the last three come in Stage 3.
NEEDS = {
    "bad_release": "compare_versions", "no_fault": "compare_versions",
    "event_pipeline": "get_event_pipeline", "network": "analyze_network", "attack": "get_security_activity",
}

RUNBOOKS = "search_runbooks"  # the only tool that measures nothing

# The same limits as the simple rule of the canary controller
MIN_REQUESTS = 30
MAX_ERROR_PERCENT = 5
MAX_P95_MS = 500
TIMES_SLOWER = 3

STILL_HAPPENING_SECONDS = 120
TIMES_MORE_REQUESTS = 1.5  # not 2: only finished requests are counted, and in a rush the app cannot finish many more
USUAL_POINTS = 3           # with fewer moments before, nobody can say what is usual


@dataclass(frozen=True)
class Evidence:
    id: str
    tool: str
    arguments: dict
    result: dict | None  # None when the tool failed
    error: str | None = None
    asked_at: float = 0.0

    def text(self) -> str:
        return json.dumps([self.arguments, self.result], ensure_ascii=False)


def check(diagnosis: dict, evidence: list[Evidence]) -> list[str]:
    """Give the reasons to refuse this diagnosis, each one once. An empty list means it passed."""
    return list(dict.fromkeys(_problems(diagnosis, evidence)))


def _problems(diagnosis: dict, evidence: list[Evidence]) -> list[str]:
    known = {e.id: e for e in evidence}
    cause = diagnosis["root_cause"]
    problems = []

    if diagnosis["action"] not in ACTIONS[cause]:
        problems.append(f"The action {diagnosis['action']} does not fit {cause}. Use one of {sorted(ACTIONS[cause])}.")
    if diagnosis["component"] not in COMPONENTS.get(cause, {diagnosis["component"]}):
        problems.append(f"The component {diagnosis['component']} does not fit {cause}. "
                        f"Use one of {sorted(COMPONENTS[cause])}.")

    for item in diagnosis["evidence"]:
        source = known.get(item["id"])
        if source is None and ".md" in item["id"].lower():
            problems.append(f"{item['id']} is a runbook. It says what can happen, not what happens now. Use a measurement.")
        elif source is None:
            problems.append(f"{item['id']} does not exist.")
        elif source.result is None:
            problems.append(f"{item['id']} is a tool that failed, so it shows nothing.")
        else:
            problems += [_not_there(number, source, evidence)
                         for number in _missing_numbers(item["claim"], source.text())]
    for item in diagnosis["ruled_out"]:
        source = known.get(item["evidence_id"])
        if source is None or source.result is None:
            problems.append(f"{item['cause']} was ruled out with {item['evidence_id']}, which shows nothing.")

    if cause == "unknown":
        return problems  # saying "I do not know" needs no proof

    checks = [e for e in evidence if e.tool == "check_dependencies" and e.result is not None]
    if cause == "no_fault" and checks and _stopped(checks[-1]):  # also when the diagnosis does not mention it
        problems.append(f"{checks[-1].id} shows a dependency that does not answer, so there is a fault.")

    cited = [known[i["id"]] for i in diagnosis["evidence"] if i["id"] in known and known[i["id"]].result is not None]
    if not cited:
        problems.append(f"{cause} has no evidence.")
    elif cause == "traffic" and not any(_more_requests(e) for e in cited):
        problems.append("The evidence used does not show more requests than usual. "
                        "Only query_metric with requests_per_second can show that.")
    elif cause in NEEDS and NEEDS[cause] not in {e.tool for e in cited}:
        problems.append(f"{cause} can only be shown by {NEEDS[cause]}, and no result from it was used.")
    elif cause == "dependency" and not any(diagnosis["component"] in e.text().lower() for e in cited):
        problems.append(f"None of the evidence used mentions {diagnosis['component']}.")
    elif cause == "dependency" and not any(_fails_now(diagnosis["component"], e) for e in cited):
        problems.append(f"The evidence used does not show that {diagnosis['component']} problems are still happening. "
                        "Compare 'last' with 'until_utc' in the booking logs. Old errors may belong to an earlier problem.")
    elif NEEDS.get(cause) == "compare_versions":
        comparisons = [e for e in cited if e.tool == "compare_versions"]
        reasons = [_contradiction(cause, e) for e in comparisons]
        if all(reasons):  # one comparison that agrees is enough, an older one may be from before the problem
            problems += reasons
    return problems


def _not_there(number: str, source: Evidence, evidence: list[Evidence]) -> str:
    places = [e.id for e in evidence if e.result is not None and not _missing_numbers(number, e.text())]
    if places:
        return f"{number} is not in {source.id}, but it is in {' and '.join(places)}."
    return f"{number} is not in any result. Copy numbers exactly and do not calculate new ones."


def _stopped(check_dependencies: Evidence) -> set[str]:
    """The dependencies that do not answer. None means not measured, so that does not count."""
    found = check_dependencies.result["dependencies"]
    return {name for name, state in found.items() if state["reachable_now"] is False}


def _fails_now(component: str, evidence: Evidence) -> bool:
    """Does it not answer, or do its users still log errors about it? Its own log cannot tell us that."""
    if evidence.tool == "check_dependencies":
        return component in _stopped(evidence)
    if evidence.tool != "search_logs" or evidence.result["component"] == component:
        return False
    return any(component in group["example"].lower() and still_happening(evidence.result, group)
               for group in evidence.result["groups"])


def still_happening(logs: dict, group: dict) -> bool:
    """Did the last of these lines come just before the search?"""
    return (_seconds(logs["until_utc"]) - _seconds(group["last"])) % 86400 <= STILL_HAPPENING_SECONDS  # % for midnight


def _seconds(clock: str) -> int:
    hours, minutes, seconds = clock.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds)


def _requests_over_time(evidence: Evidence) -> list[float]:
    """Requests per second, the oldest first. Both versions count together, because a new traffic split only moves
    requests from one to the other."""
    if evidence.tool != "query_metric" or evidence.result is None or evidence.result["metric"] != "requests_per_second":
        return []
    at_time: dict[str, float] = {}
    for points in evidence.result["series"].values():
        for clock, value in points:
            at_time[clock] = at_time.get(clock, 0) + (value or 0)
    some = _seconds(next(iter(at_time), "00:00:00"))  # the clock starts again at midnight, so sort by the distance to one
    return [at_time[c] for c in sorted(at_time, key=lambda c: (_seconds(c) - some + 43200) % 86400)]


def _more_requests(evidence: Evidence) -> bool:
    """Does it show what is usual, and then clearly more? Not only a rise: after a failure the usual requests come back."""
    requests = _requests_over_time(evidence)
    before = requests[:requests.index(max(requests))] if requests else []
    return bool(before) and max(requests) >= TIMES_MORE_REQUESTS * median(before)


def far_more_requests_now(evidence: Evidence) -> bool:
    """Do clearly more requests than usual come at this moment? This is not for the check. It decides if the agent gets
    help, so it is stricter: what was before a break says nothing, and if nobody knows what is usual, the answer is no."""
    requests = _requests_over_time(evidence)
    if not requests:
        return False
    *before, now = requests
    enough = MIN_REQUESTS / evidence.result["seconds_between_points"]
    since_break = list(takewhile(lambda r: r >= enough, reversed(before)))
    usual = since_break[:-1]  # the oldest one can lie at the start of the traffic
    return len(usual) >= USUAL_POINTS and now >= TIMES_MORE_REQUESTS * median(usual)


def busiest_version_fails(evidence: Evidence) -> bool:
    """Is the version that gets most of the requests slow or failing? A rush hits it first, and a bad release only v2."""
    if evidence.tool != "compare_versions" or evidence.result is None:
        return False
    return failing(max(evidence.result["versions"].values(), key=lambda version: version["now"]["requests"]))


def _contradiction(cause: str, comparison: Evidence) -> str | None:
    v1, v2 = comparison.result["versions"]["v1"], comparison.result["versions"]["v2"]
    if cause == "no_fault":
        if failing(v1) or failing(v2):
            return f"{comparison.id} shows a version that is failing, so there is a fault."
        return None
    if failing(v1):
        return (f"{comparison.id} shows that v1 is failing too, with {numbers(v1)}. "
                "A bad release of v2 does not explain that. If v1 has recovered since, compare again over a "
                "shorter period.")
    if v2["reachable"] and v2["now"]["requests"] < MIN_REQUESTS:
        return f"{comparison.id} has too few requests to v2 to judge it."
    if not _worse(v2, v1):
        return (f"{comparison.id} does not show that v2 is clearly worse than v1: "
                f"v1 has {numbers(v1)}, and v2 has {numbers(v2)}.")
    return None


def numbers(version: dict) -> str:
    return f"p95 {version['now']['p95_ms']} ms and {version['now']['server_error_percent']}% server errors"


def failing(version: dict) -> bool:
    now = version["now"]
    return (not version["reachable"] or (now["server_error_percent"] or 0) > MAX_ERROR_PERCENT
            or (now["p95_ms"] or 0) > MAX_P95_MS)


def _worse(v2: dict, v1: dict) -> bool:
    if not v2["reachable"]:
        return True
    a, b = v2["now"], v1["now"]
    if (a["server_error_percent"] or 0) > MAX_ERROR_PERCENT:
        return True
    return (a["p95_ms"] or 0) > max(MAX_P95_MS, TIMES_SLOWER * (b["p95_ms"] or 0))


TIME = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
NUMBER = re.compile(r"(?<![\w.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")  # not the 1 in "v1" or "ev_1"


SPACE_IN_NUMBER = re.compile(r"(?<=\d)[\u00a0\u2009\u202f](?=\d{3}(?!\d))")  # "8 000" with a special space is 8000


def _missing_numbers(claim: str, source: str) -> list[str]:
    """Find numbers in the claim that the tool never gave. A model that invents facts often invents numbers."""
    claim = SPACE_IN_NUMBER.sub("", claim)
    exact = [t for pattern in (DATE, TIME) for t in pattern.findall(claim)]
    missing = [t for t in exact if t not in source]
    for t in exact:
        claim = claim.replace(t, " ")

    real = [float(n.replace(",", "")) for n in NUMBER.findall(source)]
    for text in NUMBER.findall(claim):
        value = float(text.replace(",", ""))
        # Rounded to as many places as the claim has: 1.5 is fine for 1.45. But 0 is only fine for 0
        rounded = 0.5 / 10 ** len(text.partition(".")[2]) + 1e-9 if value else 0
        if not any(abs(value - r) <= max(rounded, 0.02 * r) for r in real):  # 2%: "about 2000" is fine for 2006
            missing.append(text)
    return missing
