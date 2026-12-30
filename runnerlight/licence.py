"""Licences: a small signed file, checked here without asking anybody.

A licence never stops a job, an alert or the dashboard. Without one, the paid features stay off and
a notice shows when the runners outgrow the free size.
"""
import base64
import datetime
import json
import os
import time

from . import ed25519

FREE_JOBS = 20
GRACE_DAYS = 30
KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "licence.pub")


def public_key():
    try:
        with open(KEY_FILE, encoding="ascii") as handle:
            return bytes.fromhex(handle.read().strip())
    except (OSError, ValueError):
        return b""


def pack(payload, sign):
    body = base64.urlsafe_b64encode(json.dumps(payload, sort_keys=True).encode()).decode()
    return "%s.%s" % (body, base64.urlsafe_b64encode(sign(body.encode())).decode())


def read(text, key):
    """The licence's content, or ValueError with a reason to show."""
    try:
        body, signature = text.strip().split(".")
        signature = base64.urlsafe_b64decode(signature)
        content = json.loads(base64.urlsafe_b64decode(body))
    except ValueError:
        raise ValueError("the licence file is damaged")
    if len(key) != 32 or not ed25519.verify(key, body.encode(), signature):
        raise ValueError("the licence was not made by Runnerlight's owner")
    try:
        until = datetime.date.fromisoformat(content["until"])
        return {"name": str(content["name"]), "jobs": int(content["jobs"]), "until": until.isoformat(),
                "ends": datetime.datetime.combine(until + datetime.timedelta(days=1), datetime.time(),
                                                  datetime.timezone.utc).timestamp()}
    except (KeyError, TypeError, ValueError):
        raise ValueError("the licence file is damaged")


def state(config, slots, now=None):
    now = now or time.time()
    out = {"name": "", "until": "", "jobs": FREE_JOBS, "slots": slots, "paid": False, "notice": ""}
    try:
        with open(config.licence_file, encoding="ascii") as handle:
            text = handle.read()
    except FileNotFoundError:
        text = ""
    except (OSError, UnicodeDecodeError):
        text = ""
        out["notice"] = "The licence file is there but cannot be read: check its owner and permissions."
    if text.strip():
        try:
            found = read(text, public_key())
        except ValueError as error:
            out["notice"] = "This licence does not work: %s." % error
        else:
            late = now - found["ends"]
            out.update(name=found["name"], until=found["until"])
            if late < GRACE_DAYS * 86400:
                out.update(paid=True, jobs=found["jobs"])
            if 0 <= late:
                out["notice"] = "The licence ended on %s.%s" % (found["until"], (
                    " Paid features work for %d more days." % (GRACE_DAYS - late // 86400)) if out["paid"] else "")
            elif -late < 30 * 86400:
                out["notice"] = "The licence ends on %s." % found["until"]
    if not out["notice"] and slots > out["jobs"]:
        out["notice"] = "These runners may run %d jobs at once; %s covers %d. Everything keeps working." % (
            slots, "your licence" if out["paid"] else "the free version", out["jobs"])
    return out
