"""Reads runnerlight.ini. Every setting has a safe default; mistakes are reported in plain words."""
import configparser
import os
from urllib.parse import urlsplit

DEFAULT_PATH = "/etc/runnerlight/runnerlight.ini"
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class ConfigError(Exception):
    pass


def _list(value):
    return [part.strip() for part in value.replace("\n", ",").split(",") if part.strip()]


def _http_url(name, value, required=False):
    value = value.strip().rstrip("/")
    if not value:
        if required:
            raise ConfigError("%s is empty" % name)
        return ""
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("%s must start with http:// or https://" % name)
    if parts.username or parts.password:
        raise ConfigError("%s must not contain a user name or password" % name)
    return value


class Config:
    def __init__(self, path=None):
        self.path = path or os.environ.get("RUNNERLIGHT_CONFIG") or DEFAULT_PATH
        # No interpolation: passwords and URLs may hold a percent sign.
        ini = configparser.ConfigParser(interpolation=None)
        try:
            with open(self.path, encoding="utf-8") as handle:
                ini.read_file(handle)
        except OSError as error:
            raise ConfigError("cannot read %s: %s" % (self.path, error.strerror))
        except configparser.Error as error:
            raise ConfigError("%s is not valid: %s" % (self.path, error))
        self._ini = ini

        self.gitlab_url = _http_url("[gitlab] url", self._get("gitlab", "url"), required=True)
        self.token = self._secret("gitlab", "token_file")
        self.projects = _list(self._get("gitlab", "projects"))
        self.groups = _list(self._get("gitlab", "groups"))
        if not self.projects and not self.groups:
            raise ConfigError("[gitlab] name at least one project or group to watch")
        self.ca_file = self._get("gitlab", "ca_file")
        if self.ca_file and not os.path.isfile(self.ca_file):
            raise ConfigError("[gitlab] ca_file does not exist: %s" % self.ca_file)
        self.poll_seconds = self._int("gitlab", "poll_seconds", 30, 5, 3600)

        self.metrics_urls = [_http_url("[runner] metrics_urls", u)
                             for u in _list(self._get("runner", "metrics_urls"))]

        self.cost_month = self._price("month")
        self.cost_machine_hour = self._price("machine_hour")
        if self.cost_month and self.cost_machine_hour:
            raise ConfigError("[cost] set month or machine_hour, not both")
        self.jobs_per_machine = self._int("cost", "jobs_per_machine", 1, 1, 1000)
        self.currency = self._get("cost", "currency") or "$"
        self.cost_runners = _list(self._get("cost", "runners"))

        self.listen_host, self.listen_port = self._listen()
        self.password_file = self._get("web", "password_file")
        # The password itself, as Kubernetes keeps secrets. On a server, set-password writes password_file instead.
        self.password_text = self._secret("web", "password_text_file", required=False)
        if self.password_text and len(self.password_text) < 10:
            raise ConfigError("[web] password_text_file must hold at least 10 characters")
        self.metrics = self._bool("web", "metrics", False)
        self.tls_cert = self._get("web", "tls_cert")
        self.tls_key = self._get("web", "tls_key")
        if bool(self.tls_cert) != bool(self.tls_key):
            raise ConfigError("[web] set both tls_cert and tls_key, or neither")

        self.waiting_minutes = self._int("alerts", "waiting_minutes", 10, 1, 10080)
        self.running_minutes = self._int("alerts", "running_minutes", 180, 1, 10080)
        self.webhook_url = _http_url("[alerts] webhook_url", self._get("alerts", "webhook_url"))
        self.smtp_host = self._get("alerts", "smtp_host")
        self.smtp_port = self._int("alerts", "smtp_port", 25, 1, 65535)
        self.smtp_starttls = self._bool("alerts", "smtp_starttls", False)
        self.smtp_user = self._get("alerts", "smtp_user")
        self.smtp_password = self._secret("alerts", "smtp_password_file", required=False)
        self.mail_from = self._get("alerts", "mail_from")
        self.mail_to = _list(self._get("alerts", "mail_to"))
        if self.smtp_host and not (self.mail_from and self.mail_to):
            raise ConfigError("[alerts] smtp_host also needs mail_from and mail_to")

        self.namespaces = _list(self._get("kubernetes", "namespaces"))
        inside = "/var/run/secrets/kubernetes.io/serviceaccount/"
        self.kube_url = _http_url("[kubernetes] url", self._get("kubernetes", "url")) or "https://kubernetes.default.svc"
        self.kube_token_file = self._get("kubernetes", "token_file") or inside + "token"
        self.kube_ca_file = self._get("kubernetes", "ca_file") or (
            inside + "ca.crt" if os.path.isfile(inside + "ca.crt") else "")

        self.report_day = self._get("report", "day").lower()
        if self.report_day and self.report_day not in DAYS:
            raise ConfigError("[report] day must be a day of the week, such as sunday")
        self.report_hour = self._int("report", "hour", 8, 0, 23)

        # The key with which another Runnerlight may read this one's summary.
        self.site_key = self._secret("web", "site_key_file", required=False)
        if self.site_key and len(self.site_key) < 32:
            raise ConfigError("[web] site_key_file must hold at least 32 characters. Make one: runnerlight site-key")
        self.sites = []
        for section in ini.sections():
            if section.startswith("site:"):
                self.sites.append({"name": section[5:].strip(),
                                   "url": _http_url("[%s] url" % section, self._get(section, "url"), required=True),
                                   "key": self._secret(section, "key_file"), "ca_file": self._get(section, "ca_file")})

        self.sso = None
        if self._get("sso", "issuer"):
            self.sso = self._sso()
        self.licence_file = self._get("licence", "file") or os.path.join(os.path.dirname(self.path), "licence")

        self.data_dir = self._get("storage", "data_dir") or "/var/lib/runnerlight"
        self.keep_days = self._int("storage", "keep_days", 30, 1, 3650)

    def _sso(self):
        sso = {"issuer": _http_url("[sso] issuer", self._get("sso", "issuer")),
               "client_id": self._get("sso", "client_id"), "client_secret": self._secret("sso", "client_secret_file"),
               "public_url": _http_url("[sso] public_url", self._get("sso", "public_url"), required=True),
               "groups": set(_list(self._get("sso", "allowed_groups"))),
               "emails": {e.lower() for e in _list(self._get("sso", "allowed_emails"))},
               "ca_file": self._get("sso", "ca_file") or self.ca_file}
        if not sso["client_id"]:
            raise ConfigError("[sso] client_id is empty")
        if not (sso["groups"] or sso["emails"]):
            raise ConfigError("[sso] say who may enter: allowed_groups or allowed_emails")
        for key in ("issuer", "public_url"):
            parts = urlsplit(sso[key])
            if parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
                raise ConfigError("[sso] %s must start with https://" % key)
        return sso

    def _get(self, section, key):
        return self._ini.get(section, key, fallback="").strip()

    def _int(self, section, key, default, low, high):
        raw = self._get(section, key)
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            raise ConfigError("[%s] %s must be a whole number" % (section, key))
        if not low <= value <= high:
            raise ConfigError("[%s] %s must be between %d and %d" % (section, key, low, high))
        return value

    def _price(self, key):
        raw = self._get("cost", key)
        try:
            value = float(raw or 0)
        except ValueError:
            value = -1
        if not 0 <= value <= 1e9:  # also refuses "nan"
            raise ConfigError("[cost] %s must be a number, without a currency sign or a comma" % key)
        return value

    def _bool(self, section, key, default):
        try:
            return self._ini.getboolean(section, key, fallback=default) if self._get(section, key) else default
        except ValueError:
            raise ConfigError("[%s] %s must be yes or no" % (section, key))

    def _secret(self, section, key, required=True):
        path = self._get(section, key)
        if not path:
            if required:
                raise ConfigError("[%s] %s is empty" % (section, key))
            return ""
        try:
            with open(path, encoding="utf-8") as handle:
                value = handle.read().strip()
        except OSError as error:
            raise ConfigError("cannot read %s: %s" % (path, error.strerror))
        if required and not value:
            raise ConfigError("%s is empty" % path)
        if "\n" in value or "\r" in value:
            raise ConfigError("%s must hold a single line" % path)
        return value

    def _listen(self):
        raw = self._get("web", "listen") or "127.0.0.1:8080"
        host, _, port = raw.rpartition(":")
        if not host or not port.isdigit() or not 0 <= int(port) <= 65535:
            raise ConfigError("[web] listen must look like 127.0.0.1:8080")
        return host.strip("[]"), int(port)
