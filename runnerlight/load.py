"""How many places were busy in each hour of the last week, for the dashboard's graph.

Measured on the runners where Runnerlight watched them. For earlier hours it counts the jobs it knows from GitLab,
so that the first day already shows a week; jobs of projects that are not watched are missing there.
"""
DAYS = 7
HALF = 1800  # an hour counts as measured when at least half of it was watched


def hours(config, store, room, now):
    last = int(now // 3600)
    first = last - DAYS * 24 + 1
    measured = {r["hour"]: r for r in store.use_by_hour(first)}
    known = [0.0] * (last - first + 1)
    if any(measured.get(h, {"seconds": 0})["seconds"] < HALF for h in range(first, last)):
        for start, seconds in store.ran_since(first * 3600, now, config.cost_runners):
            end = min(start + seconds, now)
            for hour in range(max(first, int(start // 3600)), min(last, int(end // 3600)) + 1):
                known[hour - first] += max(0, min(end, hour * 3600 + 3600) - max(start, hour * 3600))
    out = []
    for hour in range(first, last + 1):
        use = measured.get(hour)
        length = min(3600, now - hour * 3600)
        if use and use["seconds"] >= min(HALF, length / 2):
            # With an autoscaler, the machines that are there; otherwise the runner's own limit.
            places = (use["machines"] * config.jobs_per_machine if use["machines"] else use["places"]) / use["seconds"]
            out.append({"at": hour * 3600, "busy": use["busy"] / use["seconds"], "places": places, "measured": True})
        elif length >= 60:
            out.append({"at": hour * 3600, "busy": known[hour - first] / length, "places": room, "measured": False})
    for one in out:
        one.update(busy=round(one["busy"], 2), places=round(one["places"], 2))
    return out if any(o["busy"] for o in out) else []
