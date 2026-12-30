"""A small read-only client for GitLab's REST API, and a reader of the runner's own metrics.

Runnerlight always asks; nothing has to reach it from outside. That is what lets it work in a closed network.
"""
import json
import re
import ssl
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode, urlsplit

TIMEOUT = 20
MAX_BODY = 20 * 1024 * 1024


class GitLabError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class _SameHostRedirects(urllib.request.HTTPRedirectHandler):
    """The token travels in a header, so a redirect to another address is refused."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if (old.scheme, old.netloc) != (new.scheme, new.netloc):
            raise GitLabError("GitLab redirected to another address (%s://%s). "
                              "Put the final address in [gitlab] url." % (new.scheme, new.netloc))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _context(ca_file):
    context = ssl.create_default_context()
    if ca_file:
        context.load_verify_locations(cafile=ca_file)
    return context


class GitLab:
    def __init__(self, url, token, ca_file=""):
        self.base = url + "/api/v4"
        self._token = token
        self._opener = urllib.request.build_opener(
            _SameHostRedirects(), urllib.request.HTTPSHandler(context=_context(ca_file)))

    def get(self, path, params=()):
        url = self.base + path + ("?" + urlencode(list(params)) if params else "")
        request = urllib.request.Request(url, headers={
            "PRIVATE-TOKEN": self._token, "Accept": "application/json", "User-Agent": "runnerlight"})
        try:
            with self._opener.open(request, timeout=TIMEOUT) as response:
                body = response.read(MAX_BODY + 1)
        except urllib.error.HTTPError as error:
            error.close()
            meaning = {401: "the token was refused (wrong, or it has expired)",
                       403: "the token may not read this (it needs the read_api scope)",
                       404: "not found, or the token cannot see it",
                       429: "GitLab asked to slow down"}.get(error.code, "GitLab answered %d" % error.code)
            raise GitLabError("%s: %s" % (path, meaning), error.code)
        except (urllib.error.URLError, OSError) as error:
            raise GitLabError("GitLab cannot be reached: %s" % getattr(error, "reason", error))
        if len(body) > MAX_BODY:
            raise GitLabError("%s: the answer is too large" % path)
        try:
            return json.loads(body)
        except ValueError:
            raise GitLabError("%s: the answer is not JSON. Is this really GitLab's address?" % path)

    def pages(self, path, params=(), limit=20):
        out = []
        for page in range(1, limit + 1):
            rows = self.get(path, list(params) + [("per_page", 100), ("page", page)])
            if not isinstance(rows, list):
                raise GitLabError("%s: unexpected answer" % path)
            out.extend(rows)
            if len(rows) < 100:
                break
        return out

    def version(self):
        return self.get("/version").get("version", "unknown")

    def project(self, name):
        return self.get("/projects/" + quote(str(name), safe=""))

    def group_projects(self, name):
        return self.pages("/groups/%s/projects" % quote(str(name), safe=""), [
            ("include_subgroups", "true"), ("archived", "false"), ("simple", "true")])

    def open_jobs(self, project_id):
        return self.pages("/projects/%d/jobs" % project_id,
                          [("scope[]", "pending"), ("scope[]", "running")])

    def finished_jobs(self, project_id, page=1):
        """Newest first. The first page is enough in daily use: a job seen open is looked up by itself when it ends."""
        return self.get("/projects/%d/jobs" % project_id, [
            ("scope[]", "success"), ("scope[]", "failed"), ("scope[]", "canceled"), ("per_page", 100), ("page", page)])

    def job(self, project_id, job_id):
        return self.get("/projects/%d/jobs/%d" % (project_id, job_id))


_SAMPLE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+(\S+)')
_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')


# The runner is on this network: never asked through a proxy.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def read_metrics(url):
    """What the runner says of itself: version, how many jobs it may run at once and how many it runs."""
    try:
        with _DIRECT.open(url, timeout=5) as response:
            text = response.read(5 * 1024 * 1024).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise GitLabError(str(getattr(error, "reason", error)))
    found = {"version": "", "concurrent": None, "running": 0, "machines": None}
    seen = False
    for line in text.splitlines():
        match = _SAMPLE.match(line)
        if not match:
            continue
        name, labels, raw = match.groups()
        try:
            value = float(raw)
        except ValueError:
            continue
        if name == "gitlab_runner_version_info":
            found["version"] = dict(_LABEL.findall(labels or "")).get("version", "")
            seen = True
        elif name == "gitlab_runner_concurrent":
            found["concurrent"] = int(value)
            seen = True
        elif name == "fleeting_provisioner_instances":
            # Machines that GitLab's autoscaler has in the cloud now, whatever their state.
            found["machines"] = (found["machines"] or 0) + int(value)
        elif name == "gitlab_runner_jobs":
            found["running"] += int(value)
            seen = True
    if not seen:
        raise GitLabError("this address answers, but not with a GitLab runner's metrics")
    return found
