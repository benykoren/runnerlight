"""What the runners cost, per project and for places with no job on them.

You give one price. Runnerlight brings the hours: of each job from GitLab, and of the runners from their own metrics,
which also count jobs of projects that Runnerlight does not watch.
"""
DAYS = 7
MONTH = 365.25 / 12 * 86400  # seconds
ENOUGH = 3600  # seconds of watching before a share means anything
WHOLE = 0.93 * DAYS * 86400  # a restart now and then does not make a week less than a week


def length(seconds):
    if seconds >= WHOLE:
        return "last %d days" % DAYS
    if seconds >= 2 * 86400:
        return "%d days measured so far" % round(seconds / 86400)
    hours = max(1, round(seconds / 3600))
    return "%d hour%s measured so far" % (hours, "" if hours == 1 else "s")


def money(sign, value):
    if value and abs(value) < 10:
        return "%s%.2f" % (sign, value)
    return "%s%s" % (sign, format(round(value), ","))


def figures(config, store, room, now, advice=None):
    """None without a price. Otherwise what the dashboard and the weekly report show."""
    if not (config.cost_month or config.cost_machine_hour):
        return None
    since, sign = now - DAYS * 86400, config.currency
    use = store.use_since(since)
    out = {"currency": sign, "words": "", "note": "", "projects": {}, "total": None, "empty": None, "measured": use["seconds"]}
    if config.cost_month:
        places = use["places"] / use["seconds"] if use["seconds"] else room
        rate = config.cost_month / MONTH / places if places else None  # for one place, one second
        total, empty_seconds = config.cost_month / MONTH * use["seconds"], use["places"] - use["busy"]
    else:
        rate = config.cost_machine_hour / 3600 / config.jobs_per_machine
        places_paid = use["machines"] * config.jobs_per_machine
        total, empty_seconds = places_paid * rate, places_paid - use["busy"]
    if rate is None:
        out["words"] = "No watched runner says how many jobs it takes at once, so the price cannot be divided. Set [runner] metrics_urls."
        return out
    out["projects"] = {key: seconds * rate for key, seconds in store.ran_by_project(since, config.cost_runners).items()}
    if use["seconds"] < ENOUGH or not total:
        out["words"] = "How much of the money goes to places with no job on them shows after an hour of watching the runners."
        return out
    empty = min(total, max(0, empty_seconds) * rate)
    out.update(total=total, empty=empty)
    what = "places with no job on them" if config.cost_month else "machines that were starting, waiting for a job or stopping"
    out["words"] = "The runners cost %s (%s). %s of that, %d%%, went to %s." % (
        money(sign, total), length(use["seconds"]), money(sign, empty), round(100 * empty / total), what)
    known, jobs = sum(out["projects"].values()), total - empty
    if use["seconds"] >= WHOLE and jobs:
        if known > 1.15 * jobs:
            out["note"] = ("The projects add up to more than these runners did, so some jobs ran elsewhere. "
                           "Name the runners that count under [cost] runners.")
        elif known < 0.85 * jobs:
            out["note"] = "%s went to jobs of projects that Runnerlight does not watch." % money(sign, jobs - known)
    better = (advice or {}).get("better")
    if config.cost_month and better and advice["size"] and better != advice["size"]:
        change = config.cost_month * (better / advice["size"] - 1)
        out["change"] = "At today's price for a place, %d instead of %d is about %s a month %s." % (
            better, advice["size"], money(sign, abs(change)), "more" if change > 0 else "less")
    return out
