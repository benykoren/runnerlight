"""The week in numbers, as text that can be read out in a meeting or forwarded to whoever pays."""
import datetime
import time

from .config import DAYS
from .cost import money
from .watcher import MACHINERY, minutes

WEEK = 7 * 86400


def length(seconds):
    if seconds is None:
        return "no time"
    return "%d s" % round(seconds) if seconds < 60 else minutes(seconds)


def text(store, until=None, advice=None, cost=None):
    until = until or time.time()
    since = until - WEEK
    now, before = store.totals(since, until, tuple(MACHINERY)), store.totals(since - WEEK, since, tuple(MACHINERY))
    day = lambda moment: datetime.datetime.fromtimestamp(moment).strftime("%d %b")
    lines = ["CI runners, %s to %s" % (day(since), day(until)), ""]
    if not now["jobs"]:
        return "\n".join(lines + ["No job finished in this week."])
    # Compare only with a week that was watched from its start.
    whole = before["jobs"] and store.oldest() <= since - WEEK + 86400

    def compared(value, old, show):
        return " (the week before: %s)" % show(old) if whole and old is not None else ""

    lines += [
        "Jobs: %d%s" % (now["jobs"], compared(0, before["jobs"], str)),
        "Failed: %d%s" % (now["failed"], compared(0, before["failed"], str)),
        "  of them because of runners or GitLab, not the code: %d%s" % (
            now["machinery"], compared(0, before["machinery"], str)),
        "Time that jobs spent waiting, together: %s%s" % (length(now["waited"]), compared(0, before["waited"], length)),
        "Half of the jobs waited %s or less%s" % (length(now["wait_median"]), compared(0, before["wait_median"], length)),
        "95%% of the jobs waited %s or less%s" % (length(now["wait_p95"]), compared(0, before["wait_p95"], length)),
        "", "Where the waiting was:"]
    for row in sorted(store.projects(since, until, 1000), key=lambda r: -r["waited_all"])[:5]:
        lines.append("  %s: %s over %d jobs, %d failed" % (
            row["project"], length(row["waited_all"]), row["jobs"], row["failed"] or 0))
    if advice and advice["better"] is not None:
        lines += ["", advice["words"]]
    if cost:
        lines += ["", cost["words"]] + [cost[k] for k in ("note", "change") if cost.get(k)]
        names = {r["project_id"]: r["project"] for r in store.projects(since, until, 1000)}
        dear = sorted(((v, names[k]) for k, v in cost["projects"].items() if k in names), reverse=True)[:5]
        lines += ["  %s: %s" % (name, money(cost["currency"], value)) for value, name in dear]
    return "\n".join(lines)


def due(day, hour, now):
    """The latest moment, up to now, at which the weekly report should have gone out."""
    today = datetime.datetime.fromtimestamp(now).replace(hour=hour, minute=0, second=0, microsecond=0)
    moment = today - datetime.timedelta(days=(today.weekday() - DAYS.index(day)) % 7)
    if moment.timestamp() > now:
        moment -= datetime.timedelta(days=7)
    return moment.timestamp()


def send_when_due(config, store, teller, now=None, advice=None, cost=None):
    if not config.report_day or not teller.ways():
        return
    now = now or time.time()
    moment, sent = due(config.report_day, config.report_hour, now), store.fact("report_sent")
    if sent is None:
        # Just installed: the first report comes at the next turn, not in the middle of a week.
        store.set_fact("report_sent", moment)
    elif float(sent) < moment and teller.send(text(store, moment, advice, cost)):
        store.set_fact("report_sent", moment)
