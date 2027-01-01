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
    "attack": {"limit_logins", "suspend_account", "block_destination", "escalate"},
    "no_fault": {"none"},
    "unknown": {"escalate"},
}
COMPONENTS = {
    "bad_release": {"booking-v2"},  # v2 is the only version that is being released
    "dependency": {"redis", "postgres", "rabbitmq", "kafka"},
    "event_pipeline": {"outbox-relay", "kafka", "event-service", "rabbitmq"},
    "traffic": {"nginx", "booking-v1", "none"},  # almost all users come through these two
    "no_fault": {"none"},
}
DEPENDENCIES, NETWORK, SECURITY, PIPELINE = "check_dependencies", "analyze_network", "get_security_activity", "get_event_pipeline"
# The tool that can show each cause
NEEDS = {
    "bad_release": "compare_versions", "no_fault": "compare_versions",
    "event_pipeline": PIPELINE, "network": NETWORK, "attack": SECURITY,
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
LONG_TRANSACTION_SECONDS = 60
ALMOST_ALL = 0.95          # of the connections. The last ones are only for the administrator

MIN_PACKETS = 100          # with fewer, one lost packet changes the percentage too much
LOST_PERCENT = 1           # inside this system it is 0
FAILED_CONNECTIONS = 3     # one or two can always happen
FAILED_PERCENT = 10        # of the connections. Fewer are a side effect of a problem somewhere else
LATE_MS = 20               # Postgres and Redis usually answer in less than 1

MANY_ACCOUNTS = 5          # without success from one address. A person mistypes the password of one account
MANY_RECORDS = 1000
TIMES_MORE_RECORDS = 5     # than this account usually reads, and than any other account
MIN_LOGINS = 5
LATE_EVENT_SECONDS = 60    # usually an event leaves the outbox within seconds
UNREAD_EVENTS = 20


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
    fits = diagnosis["component"] in COMPONENTS.get(cause, {diagnosis["component"]})
    if not fits:
        problems.append(f"The component {diagnosis['component']} does not fit {cause}. The component is the part that must be fixed, "
                        f"not the part where users notice the problem. Use one of {sorted(COMPONENTS[cause])}.")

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

    if cause == "no_fault":
        for tool, (unusual, what) in UNUSUAL.items():
            if (newest := newest_of(tool, evidence)) and unusual(newest):  # also when the diagnosis does not mention it
                problems.append(f"{newest.id} shows {what}, so there is a fault.")

    cited = [known[i["id"]] for i in diagnosis["evidence"] if i["id"] in known and known[i["id"]].result is not None]
    if not cited:
        problems.append(f"{cause} has no evidence.")
    elif cause == "traffic" and not any(_more_requests(e) for e in cited):
        problems.append("The evidence used does not show more requests than usual. "
                        "Only query_metric with requests_per_second can show that.")
    elif cause == "traffic" and (activity := newest_of(SECURITY, evidence)) and attacks(activity):
        problems.append(f"{activity.id} shows logins or data access that are not usual. More users alone do not do that.")
    elif cause == "bad_release" and any(map(logins_fail_only_on_v2, cited)):
        pass  # the app counts a refused login as a right answer, so the comparison of the versions cannot show it
    elif cause == "bad_release" and (network := newest_of(NETWORK, evidence)) and _network_of_v2_is_bad(network, evidence):
        problems.append(f"{network.id} shows that the network of v2 is bad: packets get lost, or they are slow on their way. "
                        "Good code looks slow then too, so the comparison does not show a bad release.")
    elif cause in NEEDS and NEEDS[cause] not in {e.tool for e in cited}:
        problems.append(f"{cause} can only be shown by {NEEDS[cause]}, and no result from it was used.")
    elif cause == "dependency" and not fits:
        pass  # what the evidence says about the wrong part does not help
    elif cause == "dependency" and (one := next((e for e in evidence if diagnosis["component"] in refuse_only_v2(e)), None)):
        problems.append(f"{one.id} shows that {diagnosis['component']} refuses only v2, and that v1 reaches it. "
                        f"So this does not show that {diagnosis['component']} fails.")
    elif cause == "dependency" and (reason := _another_reason(diagnosis["component"], evidence)):
        problems.append(reason)
    elif cause == "dependency" and not any(diagnosis["component"] in e.text().lower() for e in cited):
        problems.append(f"None of the evidence used mentions {diagnosis['component']}.")
    elif cause == "dependency" and not any(_fails_now(diagnosis["component"], e) for e in cited):
        problems.append(f"The evidence used does not show that {diagnosis['component']} problems are still happening. "
                        "Compare 'last' with 'until_utc' in the booking logs. Old errors may belong to an earlier problem.")
    elif cause == "dependency" and (reason := _hurts_only_one_version(diagnosis["component"], cited, evidence)):
        problems.append(reason)
    elif cause == "network":
        shown = [e for e in cited if e.tool == NETWORK]
        if any(map(refuse_only_v2, shown)):
            return [*problems, f"{shown[-1].id} shows that only v2 is refused, and that v1 reaches the same part. So the network works."]
        problems += _not_the_network(diagnosis["component"], shown, evidence)
    elif cause == "attack":
        problems += _no_such_attack(diagnosis, [e for e in cited if e.tool == SECURITY])
    elif cause == "event_pipeline":
        problems += _not_stuck_there(diagnosis["component"], [e for e in cited if e.tool == PIPELINE], evidence) if fits else []
    elif NEEDS.get(cause) == "compare_versions":
        comparisons = [e for e in cited if e.tool == "compare_versions"]
        reasons = [_contradiction(cause, e) for e in comparisons]
        if all(reasons) and not (cause == "bad_release" and any(map(refuse_only_v2, cited))):
            # one comparison that agrees is enough, an older one may be from before the problem
            problems += reasons
    return problems


def newest_of(tool: str, evidence: list[Evidence]) -> Evidence | None:
    return next((e for e in reversed(evidence) if e.tool == tool and e.result is not None), None)


def _not_there(number: str, source: Evidence, evidence: list[Evidence]) -> str:
    places = [e.id for e in evidence if e.result is not None and not _missing_numbers(number, e.text())]
    if places:
        return f"{number} is not in {source.id}, but it is in {' and '.join(places)}."
    return f"{number} is not in any result. Copy numbers exactly and do not calculate new ones."


def _not_working(check_dependencies: Evidence) -> set[str]:
    """The dependencies that do not answer, or answer but block everybody. None means not measured, so it does not count."""
    return {name for name, state in check_dependencies.result["dependencies"].items()
            if state["reachable_now"] is False or _blocks_everybody(state)}


def _blocks_everybody(postgres: dict) -> bool:
    """Only Postgres has these numbers. A short wait for a lock is normal, and so is a long report nobody waits for."""
    waiting, oldest, used, allowed = (postgres.get(name) or 0 for name in (
        "sessions_waiting_for_a_lock", "longest_transaction_seconds", "connections_used", "connections_allowed"))
    return (waiting > 0 and oldest >= LONG_TRANSACTION_SECONDS) or (allowed > 0 and used >= ALMOST_ALL * allowed)


def _fails_now(component: str, evidence: Evidence) -> bool:
    """Does it not answer, or do its users still log errors about it? Its own log cannot tell us that."""
    if evidence.tool == DEPENDENCIES:
        return component in _not_working(evidence)
    if evidence.tool != "search_logs" or evidence.result["component"] == component:
        return False
    return any(component in group["example"].lower() and still_happening(evidence.result, group)
               for group in evidence.result["groups"])


def _another_reason(component: str, evidence: list[Evidence]) -> str | None:
    """An error can name a dependency that is fine: because the app uses it instead of a broken one, or because the way to it
    is broken."""
    checked, network = newest_of(DEPENDENCIES, evidence), newest_of(NETWORK, evidence)
    broken = _not_working(checked) if checked else set()
    if component in broken:
        return None
    if broken:
        return f"{checked.id} shows a dependency that does not work, and that is not {component}."
    if network and any(component in (link["from"], link["to"]) for link in bad_links(network, silent_parts(evidence))):
        return f"{network.id} shows that the connections to {component} fail on their way, and nothing shows that {component} itself fails."
    return None


def _hurts_only_one_version(component: str, cited: list[Evidence], evidence: list[Evidence]) -> str | None:
    """Both versions use the same dependencies, so one that fails hurts both. This is only about proof from the logs:
    a dependency that does not answer has failed, also if one version does not feel it yet."""
    if any(e.tool == DEPENDENCIES and component in _not_working(e) for e in cited):
        return None
    logs = [e for e in cited if _fails_now(component, e)]
    hurt = {version for e in logs for version in _versions_with_errors(component, e)}
    comparison = newest_of("compare_versions", evidence)
    if len(hurt) != 1 or comparison is None:
        return None
    other, state = next((name, state) for name, state in comparison.result["versions"].items() if name not in hurt)
    if failing(state) or state["now"]["requests"] < MIN_REQUESTS:
        return None
    return (f"{logs[0].id} shows errors about {component} only in {hurt.pop()}, and {comparison.id} shows that {other} works. "
            f"Both use the same {component}, so this does not show that {component} fails.")


def _versions_with_errors(component: str, logs: Evidence) -> set[str]:
    """A search in one version also counts the same lines in the other one."""
    found = {g["version"] for g in logs.result["groups"] if component in g["example"].lower() and still_happening(logs.result, g)}
    other = logs.result.get("other_version")
    return found | {other["version"]} if other and other["matching_lines"] else found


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
    """Does it show what is usual, and then clearly more? Not only a rise: after a failure the usual requests come back. And
    the moments without users say nothing. Otherwise every start of the traffic looks like a rush."""
    requests = _requests_over_time(evidence)
    if not requests:
        return False
    enough = MIN_REQUESTS / evidence.result["seconds_between_points"]
    before = [r for r in requests[:requests.index(max(requests))] if r >= enough]
    return len(before) >= USUAL_POINTS and max(requests) >= TIMES_MORE_REQUESTS * median(before)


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


def bad_links(evidence: Evidence, silent: frozenset[str] | set[str] = frozenset()) -> list[dict]:
    """The connections on which the network fails, and not the program behind it. Slow answers alone do not show that: they
    count only if the program itself says that it was fast. The connections of a `silent` part say nothing about the network."""
    if evidence.tool != NETWORK or evidence.result is None:
        return []

    def fails(link: dict) -> bool:
        failed = (sum(link.get(why, 0) for why in ("refused", "no_answer", "broken_off"))
                  + sum(link.get("encryption", {}).get("failed", {}).values()))
        over = link.get("failed_in_last_2_minutes") == 0  # such as the old connections of a version that was started again
        return not over and failed >= FAILED_CONNECTIONS and 100 * failed >= FAILED_PERCENT * (link["connections_opened"] or 0)
    return [link for link in evidence.result["links"] if not {link["from"], link["to"]} & silent and (_bad_way(link) or fails(link))]


def _bad_way(link: dict) -> bool:
    """Packets get lost, or they are slow between two programs. No code of a program can do this. A connection that breaks off
    or is refused is different: that can be the program too."""
    usual, own = link["answer_ms"]["median"] or 0, link.get("own_ms")
    return ((link["packets"] >= MIN_PACKETS and (link["sent_again_percent"] or 0) >= LOST_PERCENT)
            or (own is not None and usual >= LATE_MS and usual >= 10 * own))


def silent_parts(evidence: list[Evidence]) -> set[str]:
    """The parts that did not answer the monitoring either. Nobody can connect to a program that does not run, and its last
    connections break off. That looks like a bad network, but it is not one."""
    versions, checks = newest_of("compare_versions", evidence), newest_of(DEPENDENCIES, evidence)
    return ({f"booking-{name}" for name, state in (versions.result["versions"].items() if versions else ()) if not state["reachable"]}
            | {name for name, state in (checks.result["dependencies"].items() if checks else ()) if state["reachable_now"] is False})


def _network_of_v2_is_bad(network: Evidence, evidence: list[Evidence]) -> bool:
    return any("booking-v2" in (link["from"], link["to"]) and _bad_way(link) for link in bad_links(network, silent_parts(evidence)))


def _not_the_network(component: str, shown: list[Evidence], evidence: list[Evidence]) -> list[str]:
    silent, newest = silent_parts(evidence), shown[-1].id
    ends, bad = ([{link["from"], link["to"]} for e in shown for link in bad_links(e, without)] for without in (set(), silent))
    if not ends:
        return [f"{newest} shows no connection that loses packets, fails, or needs much longer than the program behind it. "
                "So it does not show a problem of the network."]
    if not bad:
        names = " and ".join(sorted(silent & set.union(*ends)))
        return [f"All bad connections in {newest} are those of {names}, which does not answer the monitoring either. "
                "So this does not show whether the network fails or the program."]
    in_all = set.intersection(*bad) - {"users", "unknown"}  # these two are no parts of the system
    if component == "none":
        return [f"The bad connections in {newest} have a part in common, so none does not fit."] if len(in_all) == 1 else []
    if component not in set.union(*bad):
        return [f"{newest} shows no problem on the connections of {component}."]
    if component not in in_all:
        return [f"{component} is not an end of all bad connections in {newest}, so it does not explain them."]
    return []


def refuse_only_v2(evidence: Evidence) -> set[str]:
    """The parts where v2 asks at a place where nobody answers, while v1 reaches the same part. Then the settings of v2 are
    wrong, also while its users notice nothing."""
    bad = bad_links(evidence)
    works = {link["to"] for link in (evidence.result["links"] if bad else ())
             if link["from"] == "booking-v1" and link["packets"] and link not in bad}
    return {link["to"] for link in bad if link["from"] == "booking-v2" and link.get("refused")} & works


def attacks(evidence: Evidence) -> dict[str, list[dict]]:
    """What people do not do by accident, by the action that would stop it."""
    if evidence.tool != SECURITY or evidence.result is None:
        return {}
    logins, accounts = evidence.result["logins"], evidence.result["records_read"]["accounts"]  # the most records first
    next_one = accounts[1]["records"] if len(accounts) > 1 else 0
    found = {
        "limit_logins": [a for a in logins["addresses_with_most_failed_accounts"] if a["failed_accounts"] >= MANY_ACCOUNTS],
        "suspend_account": [a for a in accounts[:1] if a["records"] >= MANY_RECORDS
                            and a["records"] >= TIMES_MORE_RECORDS * max(a["records_usually"], next_one)],
        "block_destination": evidence.result["sent_to_unknown_addresses"],
    }
    return {action: shown for action, shown in found.items() if shown}


def _no_such_attack(diagnosis: dict, shown: list[Evidence]) -> list[str]:
    """A person will act against an account or an address. So the evidence must show exactly this kind of attack."""
    found: dict[str, list[dict]] = {}
    for e in shown:
        found |= attacks(e)
    if not found:
        return [f"{shown[-1].id} shows no address that tries many accounts, no account that reads far more than usual, and no data "
                "that goes to an unknown address. So it does not show an attack."]
    action, component = diagnosis["action"], diagnosis["component"]
    problems = []
    if action != "escalate" and action not in found:
        problems.append(f"{shown[-1].id} does not show the kind of attack that {action} would stop.")
    senders = {sent["from"] for sent in found.get("block_destination", ())}
    where = senders | ({"none"} if action != "block_destination" else set()) | ({"nginx"} if "limit_logins" in found else set())
    if component not in where and action in {*found, "escalate"}:
        problems.append(f"{shown[-1].id} does not show that {component} sends data to an unknown address." if senders else
                        f"The component {component} does not fit this attack. The component is the part that must be fixed, not the part "
                        f"that is attacked. Use one of {sorted(where)}.")
    return problems


def logins_fail_only_on_v2(evidence: Evidence) -> bool:
    """Both versions check the same passwords. If only v2 refuses them, its code is wrong, and nobody attacks."""
    if evidence.tool != SECURITY or evidence.result is None:
        return False
    v1, v2 = (evidence.result["logins"]["now_by_version"].get(version, {"tries": 0, "failed": 0}) for version in ("v1", "v2"))
    return (min(v1["tries"], v2["tries"]) >= MIN_LOGINS and v2["failed"] >= 0.5 * v2["tries"]
            and v1["failed"] < 0.2 * v1["tries"])


def _where_stuck(evidence: Evidence) -> dict[str, set[str]]:
    """For each kind of message that waits or fails: the parts that can be the reason."""
    def where(name: str, kind: dict) -> set[str]:
        in_outbox = (kind.get("oldest_waits_seconds") or 0) >= LATE_EVENT_SECONDS
        not_saved = (kind.get("not_read_yet") or 0) >= UNREAD_EVENTS or (kind.get("failed") or 0) > 0
        return (({"outbox-relay", "rabbitmq" if name == "emails" else "kafka"} if in_outbox else set())
                | ({"kafka", "event-service"} if not_saved else set()))
    kinds = {**evidence.result["events"], "emails": evidence.result["emails"]}
    return {name: parts for name, kind in kinds.items() if (parts := where(name, kind))}


def _stopped(pipeline: Evidence) -> list[str]:
    return [part for part, answers in pipeline.result["answers_now"].items() if answers is False]


def stuck_events(evidence: Evidence) -> list[str]:
    """The parts that do not answer, and the kinds of messages that wait or fail."""
    return [] if evidence.tool != PIPELINE or evidence.result is None else [*_stopped(evidence), *_where_stuck(evidence)]


def _not_stuck_there(component: str, shown: list[Evidence], evidence: list[Evidence]) -> list[str]:
    """An email goes from the outbox to RabbitMQ, and an event to Kafka and then to the event service."""
    if not any(map(stuck_events, shown)):
        return [f"{shown[-1].id} shows no events or emails that wait or fail."]
    stopped = {part: e.id for e in shown for part in _stopped(e)}
    if checked := newest_of(DEPENDENCIES, evidence):
        stopped |= dict.fromkeys(_not_working(checked) & {"rabbitmq", "kafka"}, checked.id)
    if component in stopped:
        return []
    if stopped:
        return [f"{' and '.join(sorted(set(stopped.values())))} shows a part that does not answer, and that is not {component}."]
    if component not in {part for e in shown for parts in _where_stuck(e).values() for part in parts}:
        return [f"{shown[-1].id} shows no events or emails that are stuck at {component}."]
    return []


# For the tools that the code asks after a comparison: is there something to see, and what is it? The dependencies come first,
# because the connections to one that does not run say nothing about the network
UNUSUAL = {
    DEPENDENCIES: (lambda e: e.result is not None and _not_working(e), "a dependency that does not work"),
    NETWORK: (bad_links, "a connection that fails"),
    SECURITY: (lambda e: attacks(e) or logins_fail_only_on_v2(e), "logins or data access that are not usual"),
    PIPELINE: (stuck_events, "events or emails that wait or fail"),
}


def without_guesses(ruled_out: list[dict], evidence: list[Evidence]) -> list[dict]:
    """Some causes can be seen with one tool only. Without its result, or against it, nobody can rule them out."""
    known = {e.id: e for e in evidence}

    def guessed(item: dict) -> bool:
        tool, source = NEEDS.get(item["cause"]), known.get(item["evidence_id"])
        return tool in UNUSUAL and source is not None and (source.tool != tool or bool(UNUSUAL[tool][0](source)))
    return [item for item in ruled_out if not guessed(item)]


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


ABOVE = re.compile(r"(?:\b(?:above|over|more than|at least|exceed(?:s|ed|ing)?)\s+|[>≥]\s*)$", re.IGNORECASE)
BELOW = re.compile(r"(?:\b(?:below|under|less than|fewer than|at most|up to)\s+|[<≤]\s*)$", re.IGNORECASE)
SPACE_IN_NUMBER = re.compile(r"(?<=\d)[\u00a0\u2009\u202f](?=\d{3}(?!\d))")  # "8 000" with a special space is 8000


def _missing_numbers(claim: str, source: str) -> list[str]:
    """Find numbers in the claim that the tool never gave. A model that invents facts often invents numbers."""
    claim = SPACE_IN_NUMBER.sub("", claim)
    exact = [t for pattern in (DATE, TIME) for t in pattern.findall(claim)]
    missing = [t for t in exact if t not in source]
    for t in exact:
        claim = claim.replace(t, " ")

    real = [float(n.replace(",", "")) for n in NUMBER.findall(source)]
    for match in NUMBER.finditer(claim):
        text = match[0]
        value = float(text.replace(",", ""))
        # "above 2000" is true for 2352. A limit that is far away from every number says nothing, so it must be near one
        above, below = ABOVE.search(claim[:match.start()]), BELOW.search(claim[:match.start()])
        if (above and any(value <= r <= 2 * value for r in real)) or (below and any(value / 2 <= r <= value for r in real)):
            continue
        # Rounded to as many places as the claim has: 1.5 is fine for 1.45. But 0 is only fine for 0
        rounded = 0.5 / 10 ** len(text.partition(".")[2]) + 1e-9 if value else 0
        if not any(abs(value - r) <= max(rounded, 0.02 * r) for r in real):  # 2%: "about 2000" is fine for 2006
            missing.append(text)
    return missing
