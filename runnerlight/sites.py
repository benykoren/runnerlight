"""One Runnerlight reads the summary of another, for a single page over several sites. Numbers only, no job names."""
import json
import ssl
import urllib.error
import urllib.request

from .gitlab import GitLabError

FIELDS = {"version": str, "problem": str, "projects": int, "waiting": int, "late": int, "running": int,
          "failed_day": int, "jobs_day": int, "runners": int, "runners_down": int}


class NoRedirects(urllib.request.HTTPRedirectHandler):
    """Keys and secrets travel in these requests, so they go to the configured address or nowhere."""

    def redirect_request(self, *_):
        return None


def opener(ca_file=""):
    context = ssl.create_default_context()
    if ca_file:
        context.load_verify_locations(cafile=ca_file)
    return urllib.request.build_opener(NoRedirects(), urllib.request.HTTPSHandler(context=context))


def summary(view):
    """What this site tells another one about itself, from its own overview."""
    late = view["waiting_minutes"] * 60
    waiting = [j for j in view["open"] if j["status"] == "pending"]
    return {"version": view["version"], "problem": view["problem"], "projects": view["projects"],
            "waiting": len(waiting), "late": sum(view["now"] - (j["waiting_since"] or view["now"]) >= late for j in waiting),
            "running": sum(j["status"] == "running" for j in view["open"]),
            "failed_day": view["day"]["failed"], "jobs_day": view["day"]["jobs"],
            "runners": len(view["runners"]), "runners_down": sum(not r["up"] for r in view["runners"])}


def ask(site):
    request = urllib.request.Request(site["url"] + "/api/site", headers={
        "Authorization": "Bearer " + site["key"], "User-Agent": "runnerlight"})
    try:
        with opener(site["ca_file"]).open(request, timeout=10) as response:
            found = json.loads(response.read(100000))
        return {name: kind(found[name]) for name, kind in FIELDS.items()}
    except urllib.error.HTTPError as error:
        error.close()
        raise GitLabError({401: "it refused the key"}.get(error.code, "it answered %d" % error.code))
    except (urllib.error.URLError, OSError) as error:
        raise GitLabError(str(getattr(error, "reason", error)))
    except (ValueError, KeyError, TypeError):
        raise GitLabError("the answer is not a Runnerlight summary")
