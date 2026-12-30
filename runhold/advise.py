"""How many jobs should your runners be able to run at once?

Takes the jobs of the last two weeks, each with the moment it was ready and how long it ran, and plays them again
with other sizes. Before it advises anything, it plays them with today's size: if that does not come out like what
really happened, it says so and gives no advice.
"""
import heapq

DAYS = 14
ENOUGH = 200
GOOD = 120  # seconds that 95% of the jobs may wait, as a goal


def at(sorted_values, share):
    return sorted_values[max(0, -(-len(sorted_values) * share // 100) - 1)]


def play(jobs, size):
    """The waits, sorted, when `size` jobs fit at once. jobs: (ready, seconds), in the order they became ready."""
    free, waits = [0.0] * size, []
    for ready, seconds in jobs:
        start = max(ready, free[0])
        heapq.heapreplace(free, start + seconds)
        waits.append(start - ready)
    return sorted(waits)


def advice(rows, size):
    """rows: (started_at, waited, ran). size: jobs at once today. Returns what the dashboard and the report show."""
    jobs = sorted((started - waited, ran) for started, waited, ran in rows)
    out = {"size": size, "jobs": len(jobs), "table": [], "words": "", "better": None}
    if not size:
        out["words"] = "No watched runner says how many jobs it takes at once. Set [runner] metrics_urls."
        return out
    if len(jobs) < ENOUGH:
        out["words"] = "Too early to say: %d finished jobs so far, and it takes %d." % (len(jobs), ENOUGH)
        return out
    real = sorted(waited for _, waited, _ in rows)
    # Picking up a job takes a runner a few seconds even with room to spare. That part no size can remove.
    pickup = min(at(real, 25), 60)
    waits = {n: at(play(jobs, n), 95) + pickup for n in sizes(size)}
    out["real"], today = at(real, 95), waits[size]
    out["table"] = [{"size": n, "wait": waits[n], "text": span(waits[n])} for n in sorted(waits)]
    if abs(today - out["real"]) > max(60, 0.35 * out["real"]):
        out["words"] = ("No advice: by the number of places alone, 95%% of the jobs should wait up to %s, and they waited up to %s. "
                        "Something else decides here: tags, other projects on the same runners, or machines that start slowly." % (
                            span(today), span(out["real"])))
        out["table"] = []
        return out
    goal = max(GOOD, pickup + 30)
    if today > goal:
        enough = [n for n in sorted(waits) if n > size and waits[n] <= goal]
        better = enough[0] if enough else max(waits)
        out["words"] = "With room for %d jobs at once instead of %d, 95%% of the jobs would wait up to %s instead of %s." % (
            better, size, span(waits[better]), span(today))
    else:
        # Only a real saving is worth a change.
        less = [n for n in sorted(waits) if n <= 0.8 * size and waits[n] <= goal]
        better = less[0] if less else size
        out["words"] = ("Room for %d jobs at once is right: 95%% of the jobs wait up to %s." % (size, span(today)) if better == size else
                        "Room for %d jobs at once would do; you have %d. 95%% of the jobs would still wait up to %s." % (better, size, span(waits[better])))
    out["better"] = better
    return out


def sizes(size):
    """A few sizes around today's, and one by one near it."""
    found = {max(1, round(size * part)) for part in (0.5, 0.67, 0.8, 1.25, 1.5, 2, 3)}
    return sorted(found | {max(1, size - 1), size, size + 1, size + 2})


def span(seconds):
    seconds = round(seconds)
    if seconds < 60:
        return "%d seconds" % seconds
    if seconds < 3600:
        return "%d min" % round(seconds / 60)
    return "%d h %02d min" % (seconds // 3600, seconds % 3600 // 60)
