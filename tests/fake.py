"""Stands in for GitLab, a runner's metrics and a chat webhook. Speaks the parts of their protocols Runnerlight uses."""
import datetime
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

TOKEN = "read-only-token"


def iso(moment):
    return datetime.datetime.fromtimestamp(moment, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class Fake:
    def __init__(self):
        self.projects = {7: "platform/billing", 8: "platform/web"}
        self.jobs = {}          # (project, id) -> job as GitLab's API gives it
        self.down = None        # an HTTP status to answer everything with
        self.redirect = None
        self.metrics = {"concurrent": 4, "running": 0}
        self.metrics_down = False
        self.scopes = ["read_api"]
        self.hooks, self.hook_down, self.asked, self.leaked = [], False, [], []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def say(self, code, value, kind="application/json", extra=()):
                body = value.encode() if isinstance(value, str) else json.dumps(value).encode()
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                for name, text in extra:
                    self.send_header(name, text)
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                if self.path == "/api/v4/runners/verify":
                    sent = self.rfile.read(int(self.headers["Content-Length"])).decode()
                    return self.say(200 if sent == "token=glrt-new" else 403, {})
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if fake.hook_down:
                    return self.say(500, {})
                fake.hooks.append(body["text"])
                self.say(200, {})

            def do_GET(self):
                parts, query = urlsplit(self.path), parse_qs(urlsplit(self.path).query)
                if parts.path == "/stolen":
                    fake.leaked.append(self.headers.get("PRIVATE-TOKEN"))
                    return self.say(200, {})
                if parts.path == "/metrics":
                    if fake.metrics_down:
                        return self.say(503, "", "text/plain")
                    m = fake.metrics
                    return self.say(200, "# HELP x y\n"
                                    'gitlab_runner_version_info{architecture="amd64",version="19.7.0"} 1\n'
                                    'gitlab_runner_concurrent{system_id="s_1"} %d\n'
                                    'gitlab_runner_jobs{executor_stage="docker_run",state="running"} %d\n'
                                    'gitlab_runner_jobs_total{runner="a"} 99\n' % (m["concurrent"], m["running"]), "text/plain")
                fake.asked.append(self.path)
                if fake.redirect:
                    return self.say(302, {}, extra=[("Location", fake.redirect)])
                if fake.down:
                    return self.say(fake.down, {})
                if self.headers.get("PRIVATE-TOKEN") != TOKEN:
                    return self.say(401, {"message": "401 Unauthorized"})
                path = [unquote(p) for p in parts.path.split("/")[3:]]  # after /api/v4
                if path == ["groups"]:
                    return self.say(200, [{"full_path": g} for g in sorted({n.split("/")[0] for n in fake.projects.values()})])
                if path == ["personal_access_tokens", "self"]:
                    return self.say(200, {"scopes": fake.scopes})
                if path == ["version"]:
                    return self.say(200, {"version": "19.7.1-ee"})
                shape = lambda i: {"id": i, "path_with_namespace": fake.projects[i]}
                if path[0] == "groups" and path[2:] == ["projects"]:
                    found = [shape(i) for i, n in fake.projects.items() if n.startswith(path[1] + "/")]
                    return self.say(200, found) if found else self.say(404, {})
                if path[0] == "projects":
                    ids = [i for i, n in fake.projects.items() if path[1] in (str(i), n)]
                    if not ids:
                        return self.say(404, {})
                    if len(path) == 2:
                        return self.say(200, shape(ids[0]))
                    if len(path) == 4:
                        job = fake.jobs.get((ids[0], int(path[3])))
                        return self.say(200, job) if job else self.say(404, {})
                    size, page = int(query["per_page"][0]), int(query.get("page", ["1"])[0])
                    rows = sorted((j for (p, _), j in fake.jobs.items() if p == ids[0] and j["status"] in query["scope[]"]),
                                  key=lambda j: -j["id"])
                    return self.say(200, rows[(page - 1) * size:page * size])
                self.say(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def job(self, project, number, status, now, name="build", queued=None, started=None, ended=None, reason=None,
            tags=(), created=None, ref="main"):
        self.jobs[(project, number)] = {
            "id": number, "status": status, "name": name, "stage": "test", "ref": ref, "tag_list": list(tags),
            "created_at": iso(created or now - 90000), "started_at": iso(started) if started else None,
            "finished_at": iso(ended) if ended else None, "queued_duration": queued,
            "duration": (ended or now) - started if started else None, "failure_reason": reason,
            "runner": {"id": 1, "description": "build-01"} if started else None,
            "web_url": "%s/%s/-/jobs/%d" % (self.url, self.projects[project], number)}

    def close(self):
        self.server.shutdown()
        self.server.server_close()
