"""Looks at job pods in Kubernetes and says in plain words why one does not start or was killed. Reads only."""
import json
import ssl
import urllib.error
import urllib.request
from urllib.parse import quote

from .gitlab import GitLabError

JOB = "job.runner.gitlab.com/id"
MEMORY = "Ran out of memory"
PULL = ("ErrImagePull", "ImagePullBackOff", "InvalidImageName", "ErrImageNeverPull")
SETUP = ("CreateContainerConfigError", "CreateContainerError", "RunContainerError")


def explain(pod):
    """A problem of this pod, or an empty text."""
    status = pod.get("status") or {}
    limits = {c.get("name"): ((c.get("resources") or {}).get("limits") or {}).get("memory")
              for c in (pod.get("spec") or {}).get("containers") or []}
    containers = (status.get("initContainerStatuses") or []) + (status.get("containerStatuses") or [])
    for one in containers:
        for when in ("state", "lastState"):
            if ((one.get(when) or {}).get("terminated") or {}).get("reason") == "OOMKilled":
                limit = limits.get(one.get("name"))
                return MEMORY + " in container %s%s" % (one.get("name"), " (limit %s)" % limit if limit else "")
    if status.get("reason") == "Evicted":
        return "Kubernetes evicted it: %s" % (status.get("message") or "the node ran short")
    for one in containers:
        waiting = (one.get("state") or {}).get("waiting") or {}
        if waiting.get("reason") in PULL:
            return "The image %s cannot be pulled" % one.get("image")
        if waiting.get("reason") in SETUP:
            return "Container %s cannot start: %s" % (one.get("name"), waiting.get("message") or waiting["reason"])
    for condition in status.get("conditions") or []:
        if condition.get("type") == "PodScheduled" and condition.get("status") == "False":
            return "No node takes it: %s" % (condition.get("message") or "no reason given").split(" preemption:")[0].rstrip(". ")
    return ""


class Kubernetes:
    def __init__(self, config):
        self.config = config
        context = ssl.create_default_context()
        if config.kube_ca_file:
            context.load_verify_locations(cafile=config.kube_ca_file)
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))

    def _pods(self, namespace):
        after = ""
        for _ in range(50):
            url = "%s/api/v1/namespaces/%s/pods?limit=500%s" % (
                self.config.kube_url, quote(namespace, safe=""), "&continue=" + quote(after) if after else "")
            try:
                # The token is read each time: Kubernetes replaces it every hour.
                with open(self.config.kube_token_file, encoding="ascii") as handle:
                    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + handle.read().strip()})
                with self._opener.open(request, timeout=15) as response:
                    page = json.load(response)
            except urllib.error.HTTPError as error:
                error.close()
                raise GitLabError("Kubernetes, namespace %s: %s" % (namespace, {
                    401: "the token was refused", 403: "not allowed to list pods"}.get(
                        error.code, "answered %d" % error.code)))
            except (urllib.error.URLError, OSError, ValueError) as error:
                raise GitLabError("Kubernetes cannot be read: %s" % getattr(error, "reason", error))
            yield from page.get("items") or []
            after = (page.get("metadata") or {}).get("continue")
            if not after:
                return

    def notes(self):
        """{job id: problem, or an empty text when its pod is fine}"""
        found = {}
        for namespace in self.config.namespaces:
            for pod in self._pods(namespace):
                job = ((pod.get("metadata") or {}).get("annotations") or {}).get(JOB, "")
                if job.isdigit():
                    found[int(job)] = explain(pod)[:400]
        return found
