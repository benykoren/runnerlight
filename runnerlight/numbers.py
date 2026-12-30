"""Runnerlight's own numbers in the form Prometheus reads. Counts only: no names of jobs, projects or people."""


def text(view):
    pending = [j for j in view["open"] if j["status"] == "pending"]
    waits = [view["now"] - (j["waiting_since"] or view["now"]) for j in pending]
    day = view["day"]
    rows = [
        ("up", "1 when Runnerlight could read GitLab in its last round.", [("", int(not view["problem"] and bool(view["checked_at"])))]),
        ("jobs", "Jobs of the watched projects now.", [('{status="pending"}', len(pending)), ('{status="running"}', len(view["open"]) - len(pending))]),
        ("jobs_waiting_long", "Jobs that have waited longer than waiting_minutes.", [("", sum(w >= view["waiting_minutes"] * 60 for w in waits))]),
        ("longest_wait_seconds", "How long the first job in the queue has waited.", [("", round(max(waits, default=0), 1))]),
        ("day_jobs", "Jobs that finished in the last 24 hours.", [("", day["jobs"])]),
        ("day_failed", "Those of them that failed.", [("", day["failed"])]),
        ("day_wait_seconds", "Within how long half, and 95%, of them got a runner.",
         [('{quantile="%s"}' % q, day[key]) for q, key in (("0.5", "wait_median"), ("0.95", "wait_p95")) if day[key] is not None]),
        ("runner_up", "1 when the runner's metrics answer.", [('{runner="%s"}' % quoted(r["url"]), int(r["up"])) for r in view["runners"]]),
        ("runner_places", "Jobs that the runner may run at once.",
         [('{runner="%s"}' % quoted(r["url"]), r["concurrent"]) for r in view["runners"] if r["concurrent"] is not None]),
        ("runner_places_busy", "Jobs that the runner runs now.", [('{runner="%s"}' % quoted(r["url"]), r["running"]) for r in view["runners"] if r["up"]])]
    lines = []
    for name, words, values in rows:
        if values:
            lines += ["# HELP runnerlight_%s %s" % (name, words), "# TYPE runnerlight_%s gauge" % name]
            lines += ["runnerlight_%s%s %s" % (name, labels, value) for labels, value in values]
    lines += ["# HELP runnerlight_build_info The version that runs.", "# TYPE runnerlight_build_info gauge", 'runnerlight_build_info{version="%s"} 1' % quoted(view["version"])]
    return "\n".join(lines) + "\n"


def quoted(value):
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
