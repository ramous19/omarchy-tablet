"""Phones paired with the desk, for the phone app reached over Tailscale.

A phone pairs with a 6-digit code shown on the tablet and gets two keys of its own:
- a token for the PC's phone API,
- a wake key for the tablet's helper, which turns the PC on while the PC is off.
Only SHA-256 hashes of the keys are kept, in ~/.config/omarchy-tablet/phones.json.
"""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

CODE_LIFETIME = 120
CODE_TRIES = 5
PHONES_MAX = 10
NAME_MAX = 40
SEEN_SAVE = 600


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


class Phones:
    def __init__(self, path, on_change=lambda: None):
        self.path = path
        self.on_change = on_change
        self.lock = threading.Lock()
        self.code = None
        self.phones = self.load()

    def load(self):
        try:
            with open(self.path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return []
        keys = {"id", "name", "token", "wake"}
        return [p for p in data.get("phones", []) if isinstance(p, dict) and keys <= p.keys()]

    def save(self):
        new = f"{self.path}.new"
        with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump({"phones": self.phones}, f, indent=2)
        os.replace(new, self.path)

    def start(self):
        with self.lock:
            self.code = {"code": f"{secrets.randbelow(10 ** 6):06d}", "until": time.time() + CODE_LIFETIME, "tries": 0}
        return True

    def cancel(self):
        self.code = None
        return True

    def pair(self, code, name):
        """Returns the new phone's keys, or None for a wrong or expired code."""
        if not isinstance(code, str) or not isinstance(name, str):
            return None
        with self.lock:
            current = self.code
            if not current or time.time() > current["until"] or len(self.phones) >= PHONES_MAX:
                return None
            current["tries"] += 1
            # A few guesses only: the code is gone after the last one.
            if current["tries"] >= CODE_TRIES:
                self.code = None
            if not hmac.compare_digest(code.strip().encode(), current["code"].encode()):
                return None
            self.code = None
            token, wake = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            now = time.time()
            phone = {"id": secrets.token_hex(4), "name": " ".join(name.split())[:NAME_MAX] or "Phone",
                     "token": digest(token), "wake": digest(wake), "paired": now, "seen": now}
            self.phones.append(phone)
            self.save()
        self.on_change()
        return {"id": phone["id"], "token": token, "wake": wake}

    def check(self, token):
        """Returns the paired phone a token belongs to, or None."""
        if not isinstance(token, str) or not token:
            return None
        wanted = digest(token)
        for phone in self.phones:
            if hmac.compare_digest(wanted, phone["token"]):
                now = time.time()
                if now - phone.get("seen", 0) > SEEN_SAVE:
                    with self.lock:
                        phone["seen"] = now
                        self.save()
                return phone
        return None

    def remove(self, phone_id):
        with self.lock:
            kept = [p for p in self.phones if p["id"] != phone_id]
            if len(kept) == len(self.phones):
                return False
            self.phones = kept
            self.save()
        self.on_change()
        return True

    def set_push(self, phone_id, sub, prefs=None):
        """Stores a phone's push subscription (None turns notifications off) and its choices."""
        with self.lock:
            for phone in self.phones:
                if phone["id"] == phone_id:
                    if sub is None:
                        phone.pop("push", None)
                    else:
                        phone["push"] = sub
                    if prefs is not None:
                        phone["prefs"] = prefs
                    self.save()
                    return True
        return False

    def with_push(self):
        return [p for p in self.phones if p.get("push")]

    def wake_hashes(self):
        return [p["wake"] for p in self.phones]

    def view(self):
        code = self.code if self.code and time.time() < self.code["until"] else None
        return {
            "code": code and {"code": code["code"], "until": code["until"]},
            "phones": [{"id": p["id"], "name": p["name"], "paired": p.get("paired"), "seen": p.get("seen")}
                       for p in self.phones],
        }
