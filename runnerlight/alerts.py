"""Sends alerts to addresses inside the network: a webhook (Mattermost, Slack or your own) and e-mail."""
import json
import logging
import smtplib
import urllib.error
import urllib.request
from email.message import EmailMessage

log = logging.getLogger("runnerlight")


class Teller:
    def __init__(self, config, store):
        self.config, self.store = config, store

    def ways(self):
        ways = []
        if self.config.webhook_url:
            ways.append(self._webhook)
        if self.config.smtp_host:
            ways.append(self._mail)
        return ways

    def _webhook(self, text):
        request = urllib.request.Request(
            self.config.webhook_url, data=json.dumps({"text": text}).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "runnerlight"})
        with urllib.request.urlopen(request, timeout=10):
            pass

    def _mail(self, text):
        message = EmailMessage()
        message["Subject"] = "Runnerlight: " + " ".join(text.split("\n")[0].split())[:150]
        message["From"] = self.config.mail_from
        message["To"] = ", ".join(self.config.mail_to)
        message.set_content(text)
        with smtplib.SMTP(self.config.smtp_host, self.config.smtp_port, timeout=15) as server:
            if self.config.smtp_starttls:
                server.starttls()
            if self.config.smtp_user:
                server.login(self.config.smtp_user, self.config.smtp_password)
            server.send_message(message)

    def send(self, text):
        """True when at least one way worked, so that a broken mail server does not repeat the webhook forever."""
        worked = False
        for way in self.ways():
            try:
                way(text)
                worked = True
            except (urllib.error.URLError, smtplib.SMTPException, OSError, ValueError) as error:
                log.warning("alert not sent (%s): %s", way.__name__.strip("_"), error)
        return worked

    def tell(self):
        if not self.ways():
            return
        for alert in self.store.alerts_untold():
            closed = alert["closed_at"] is not None
            if closed and not alert["told_open"] and alert["kind"] != "failure":
                # It began and ended while nothing could be sent. Old news.
                self.store.mark_told(alert["id"], True)
                continue
            text = alert["text"] if alert["kind"] == "failure" or not closed else "Solved: " + alert["text"]
            if alert["url"]:
                text += "\n" + alert["url"]
            if not self.send(text):
                return
            self.store.mark_told(alert["id"], closed)
