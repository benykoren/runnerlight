#!/usr/bin/env python3
"""The owner's tool. Never ship the secret key, and keep a copy of it: without it no licence can be renewed.

  tools/licence.py key  runnerlight-secret.key                 once; also writes runnerlight/licence.pub
  tools/licence.py make runnerlight-secret.key "Acme" 100 2027-12-31 > licence
"""
import datetime
import os
import secrets
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from runnerlight import ed25519, licence  # noqa: E402

if len(sys.argv) == 3 and sys.argv[1] == "key":
    secret = secrets.token_bytes(32)
    with os.fdopen(os.open(sys.argv[2], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        out.write(secret.hex() + "\n")
    with open(licence.KEY_FILE, "w") as out:
        out.write(ed25519.public(secret).hex() + "\n")
    print("Secret key: %s (keep it out of the repository)\nPublic key: %s" % (sys.argv[2], licence.KEY_FILE))
elif len(sys.argv) == 6 and sys.argv[1] == "make":
    with open(sys.argv[2]) as handle:
        secret = bytes.fromhex(handle.read().strip())
    until = datetime.date.fromisoformat(sys.argv[5]).isoformat()
    text = licence.pack({"name": sys.argv[3], "jobs": int(sys.argv[4]), "until": until},
                        lambda body: ed25519.sign(secret, body))
    licence.read(text, licence.public_key())  # stops here if the shipped public key is another one
    print(text)
else:
    sys.exit(__doc__)
