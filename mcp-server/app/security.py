"""What the tool get_security_activity counts: logins, who read how many records, and data that left the system.

It counts and compares. It never says "attack", because that is for the agent to decide.
"""
import asyncio
from collections import defaultdict
from statistics import median

from app.sources import Login, Sources

MOST_SHOWN = 3
# A login is counted when the event service has saved it. While it waits, or Kafka is away, the numbers here are too low
ON_THE_WAY = ['max(booking_outbox_waiting{destination="security.logins"})',
              'sum(clamp_min(kafka_consumergroup_lag{consumergroup="event-service",topic="security.logins"}, 0))']
FEW = 20
USUAL_MINUTES = 30


async def activity(sources: Sources, minutes: int, clock, sent_out) -> dict:
    """`clock` writes a time, and `sent_out` asks where data went. Both belong to the other tools."""
    now = sources.now()
    start, before = now - minutes * 60, now - 2 * minutes * 60
    logins, complete = await sources.logins(before, now)
    # Not only the period before: when an attack lasts longer than one period, that one is full of it too
    length, earlier = minutes * 60, max(1, USUAL_MINUTES // minutes)
    read, *before_it = await asyncio.gather(*(sources.records_read(now - (n + 1) * length, now - n * length) for n in range(earlier + 1)))
    in_use = [period for period in before_it if period]  # a period in which nobody read anything does not show what is usual
    usually = lambda account: round(median(period.get(account, (0, 0))[0] for period in in_use)) if in_use else 0
    sent = await sent_out(now)
    on_the_way = sum(next(iter(found.values()), None) or 0 for found in await sources.values(now, *ON_THE_WAY))
    tries = [login for login in logins if login.at >= start]
    notes = ["address and account in `logins` are hashes, so nobody can read who it was. account_id is the number of an account in "
             "our own system.",
             "Some failed logins are normal: people mistype their own password, each one from an address of their own.",
             "records is how many guests and bookings an account got to see. Staff may see all of them, guests only their own. "
             f"records_usually is the same for an equally long time, the middle value of the {earlier * minutes} minutes before. "
             "times_usual is records divided by records_usually, and null if that is 0."]
    if not complete:
        notes.append("There were more logins than could be read. The oldest are missing, so `before` is too low.")
    if on_the_way >= FEW:
        notes.append(f"{round(on_the_way)} newer logins are not counted here, because their events are late. See get_event_pipeline.")
    return {
        "minutes": minutes, "until_utc": clock(now),
        "logins": {"now": _count(tries), "before": _count([login for login in logins if login.at < start]),
                   "now_by_version": {version: _count([t for t in tries if t.version == version])
                                      for version in sorted({t.version for t in tries})},
                   "addresses_with_most_failed_accounts": _by_address(tries)},
        "records_read": {"accounts": [
            {"account_id": int(account), "records": records, "requests": requests, "records_usually": usually(account),
             "times_usual": round(records / usually(account), 1) if usually(account) else None}
            for account, (records, requests) in sorted(read.items(), key=lambda item: -item[1][0])[:MOST_SHOWN]],
            "other_accounts": max(0, len(read) - MOST_SHOWN)},
        "sent_to_unknown_addresses": sent,
        "notes": notes,
    }


def _count(tries: list[Login]) -> dict:
    failed = [t for t in tries if t.outcome == "failed"]
    return {"tries": len(tries), "failed": len(failed), "accounts_that_failed": len({t.account for t in failed}),
            "addresses_that_failed": len({t.source for t in failed})}


def _by_address(tries: list[Login]) -> list[dict]:
    """An attacker tries many accounts from few addresses. People try one account from one address."""
    addresses = defaultdict(list)
    for t in tries:
        addresses[t.source].append(t)
    found = [{"address": address, "tries": len(own), "failed_accounts": len({t.account for t in own if t.outcome == "failed"}),
              "opened_accounts": len({t.account for t in own if t.outcome == "succeeded"})} for address, own in addresses.items()]
    worst = sorted((f for f in found if f["failed_accounts"]), key=lambda f: (-f["failed_accounts"], f["address"]))
    return worst[:MOST_SHOWN]
