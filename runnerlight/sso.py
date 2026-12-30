"""Single sign-on with OpenID Connect: GitLab itself, Keycloak, Entra ID, Okta and others.

The ID token comes straight from the provider over TLS, in answer to our own request with the client secret.
OpenID Connect Core 3.1.3.7 lets that connection vouch for the token instead of its signature.
"""
import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode, urlsplit

from .sites import opener

WAIT = 600


class Refused(Exception):
    pass


def _claims(token):
    try:
        body = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (AttributeError, IndexError, ValueError):
        raise Refused("the provider's answer cannot be read")


class SingleSignOn:
    def __init__(self, sso):
        self.sso = sso
        self.back = sso["public_url"] + "/sso/back"
        self._open = opener(sso["ca_file"]).open
        self._found, self._waiting = None, {}
        self._lock = threading.Lock()

    def _ask(self, url, data=None, headers=None):
        request = urllib.request.Request(url, data=data, headers=dict({"Accept": "application/json",
                                                                       "User-Agent": "runnerlight"}, **headers or {}))
        try:
            with self._open(request, timeout=15) as response:
                answer = json.loads(response.read(1000000))
        except urllib.error.HTTPError as error:
            error.close()
            raise Refused("the provider answered %d" % error.code)
        except (urllib.error.URLError, OSError) as error:
            raise Refused("the provider cannot be reached: %s" % getattr(error, "reason", error))
        except ValueError:
            raise Refused("the provider's answer cannot be read")
        if not isinstance(answer, dict):
            raise Refused("the provider's answer cannot be read")
        return answer

    def _provider(self):
        if not self._found:
            found = self._ask(self.sso["issuer"] + "/.well-known/openid-configuration")
            if str(found.get("issuer", "")).rstrip("/") != self.sso["issuer"]:
                raise Refused("the provider calls itself %s, not %s" % (found.get("issuer"), self.sso["issuer"]))
            for name in ("authorization_endpoint", "token_endpoint", "userinfo_endpoint"):
                parts = urlsplit(str(found.get(name, "")))
                if parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
                    raise Refused("the provider's %s is not https" % name)
            self._found = found
        return self._found

    def start(self):
        """(where to send the browser, a value to keep in its cookie)"""
        provider = self._provider()
        state, nonce, proof, browser = (secrets.token_urlsafe(32) for _ in range(4))
        now = time.time()
        with self._lock:
            self._waiting = {k: v for k, v in self._waiting.items() if v["until"] > now}
            if len(self._waiting) >= 1000:
                raise Refused("too many people are signing in; try again in a few minutes")
            self._waiting[state] = {"nonce": nonce, "proof": proof, "browser": browser, "until": now + WAIT}
        challenge = base64.urlsafe_b64encode(hashlib.sha256(proof.encode()).digest()).rstrip(b"=").decode()
        address = provider["authorization_endpoint"]
        return address + ("&" if "?" in address else "?") + urlencode({
            "response_type": "code", "client_id": self.sso["client_id"], "redirect_uri": self.back,
            "scope": "openid email profile", "state": state, "nonce": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256"}), browser

    def finish(self, state, code, browser, now=None):
        """The person's name when they may enter, or Refused with the reason."""
        now = now or time.time()
        with self._lock:
            asked = self._waiting.pop(state, None)
        if not asked or asked["until"] < now or not hmac.compare_digest(asked["browser"].encode(), browser.encode()):
            raise Refused("this sign-in is too old or began in another browser")
        if not code:
            raise Refused("the provider did not let you in")
        provider = self._provider()
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": self.back,
                "code_verifier": asked["proof"]}
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        ways = provider.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        if "client_secret_basic" in ways:
            pair = "%s:%s" % (quote(self.sso["client_id"], safe=""), quote(self.sso["client_secret"], safe=""))
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        else:
            form.update(client_id=self.sso["client_id"], client_secret=self.sso["client_secret"])
        tokens = self._ask(provider["token_endpoint"], urlencode(form).encode(), headers)
        claims = _claims(tokens.get("id_token"))
        audience = claims.get("aud")
        audience = audience if isinstance(audience, list) else [audience]
        if str(claims.get("iss", "")).rstrip("/") != self.sso["issuer"]:
            raise Refused("the token is from another provider")
        if self.sso["client_id"] not in audience or claims.get("azp", self.sso["client_id"]) != self.sso["client_id"]:
            raise Refused("the token is for another application")
        if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < now - 60:
            raise Refused("the token has expired; check this machine's clock")
        if not hmac.compare_digest(str(claims.get("nonce", "")).encode(), asked["nonce"].encode()):
            raise Refused("the token is not for this sign-in")
        person = self._ask(provider["userinfo_endpoint"],
                           headers={"Authorization": "Bearer %s" % tokens.get("access_token", "")})
        if not claims.get("sub") or person.get("sub") != claims["sub"]:
            raise Refused("the provider spoke of two different people")
        groups = person.get("groups", claims.get("groups"))
        groups = {str(g).strip("/") for g in groups} if isinstance(groups, list) else set()
        email = str(person.get("email", "")).lower() if person.get("email_verified") is True else ""
        if not (groups & {g.strip("/") for g in self.sso["groups"]} or email and email in self.sso["emails"]):
            raise Refused("you are signed in there, but not on the list of people who may see this dashboard")
        return str(person.get("name") or email or claims["sub"])
