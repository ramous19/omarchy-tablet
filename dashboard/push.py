"""Notifications to paired phones through Web Push, the way a Home Screen web app gets them.

The PC signs each push with its own VAPID key and encrypts it for the phone (RFC 8291), so the
phone's push service (Apple's, for an iPhone) delivers it without being able to read it.
Nothing runs between pushes: each one is a single https request, sent as the event happens.
"""
import base64
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# Only the browsers' own push services, so a phone can't make the PC post anywhere else.
PUSH_HOSTS = ("push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com")
SUBJECT = "https://github.com/ramous19/omarchy-tablet"
TTL = 6 * 3600
PER_MINUTE = 12
TITLE_MAX, BODY_MAX = 80, 240
RETRIES = (5, 15, 40)

PREFS = {"timer": True, "away": True, "away_minutes": 5, "pc_on": True, "content": True}


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hkdf(salt, ikm, info, length):
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def raw_public(key):
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def encrypt(payload, p256dh, auth):
    """aes128gcm content encoding for one push message (RFC 8188 and RFC 8291)."""
    phone_public = unb64(p256dh)
    phone_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), phone_public)
    ours = ec.generate_private_key(ec.SECP256R1())
    our_public = raw_public(ours)
    secret = ours.exchange(ec.ECDH(), phone_key)
    ikm = hkdf(unb64(auth), secret, b"WebPush: info\0" + phone_public + our_public, 32)
    salt = os.urandom(16)
    key = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)
    nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12)
    body = AESGCM(key).encrypt(nonce, payload + b"\x02", None)
    return salt + (4096).to_bytes(4, "big") + bytes([len(our_public)]) + our_public + body


def valid_subscription(sub):
    if not isinstance(sub, dict) or not isinstance(sub.get("keys"), dict):
        return False
    endpoint, keys = sub.get("endpoint"), sub["keys"]
    if not isinstance(endpoint, str) or len(endpoint) > 1000:
        return False
    url = urlparse(endpoint)
    host = url.hostname or ""
    if url.scheme != "https" or url.port not in (None, 443) or not any(host == h or host.endswith("." + h) for h in PUSH_HOSTS):
        return False
    try:
        return len(unb64(keys.get("p256dh", ""))) == 65 and len(unb64(keys.get("auth", ""))) == 16
    except (ValueError, TypeError):
        return False


def clean_prefs(given, current=None):
    prefs = dict(current or PREFS)
    if isinstance(given, dict):
        for name, default in PREFS.items():
            value = given.get(name)
            if type(value) is type(default):
                prefs[name] = value
    prefs["away_minutes"] = max(1, min(60, prefs["away_minutes"]))
    return prefs


class Push:
    def __init__(self, key_path, phones):
        self.key_path = key_path
        self.phones = phones
        self.key = self.load_key()
        self.public = b64(raw_public(self.key))
        self.jobs = queue.Queue(maxsize=50)
        self.sent = {}
        threading.Thread(target=self.worker, daemon=True).start()

    def load_key(self):
        try:
            with open(self.key_path, "rb") as f:
                return serialization.load_pem_private_key(f.read(), None)
        except (OSError, ValueError):
            key = ec.generate_private_key(ec.SECP256R1())
            os.makedirs(os.path.dirname(self.key_path), exist_ok=True)
            pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
            with os.fdopen(os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
                f.write(pem)
            return key

    def vapid(self, endpoint):
        url = urlparse(endpoint)
        header = b64(json.dumps({"typ": "JWT", "alg": "ES256"}).encode())
        claims = b64(json.dumps({"aud": f"{url.scheme}://{url.netloc}", "exp": int(time.time()) + 12 * 3600,
                                 "sub": SUBJECT}).encode())
        r, s = decode_dss_signature(self.key.sign(f"{header}.{claims}".encode(), ec.ECDSA(hashes.SHA256())))
        token = f"{header}.{claims}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
        return f"vapid t={token}, k={self.public}"

    def send(self, phone_id, sub, message, urgent=False):
        """Posts one push. Returns "ok", "gone" (the phone unsubscribed) or "retry"."""
        body = encrypt(json.dumps(message).encode(), sub["keys"]["p256dh"], sub["keys"]["auth"])
        request = urllib.request.Request(sub["endpoint"], data=body, method="POST", headers={
            "Authorization": self.vapid(sub["endpoint"]), "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream", "TTL": str(TTL), "Urgency": "high" if urgent else "normal",
            # A newer push with the same topic replaces one the phone hasn't received yet.
            **({"Topic": message["tag"]} if re.fullmatch(r"[\w-]{1,32}", message.get("tag", "")) else {}),
        })
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return "ok" if response.status < 300 else "retry"
        except urllib.error.HTTPError as e:
            return "gone" if e.code in (404, 410) else "retry" if e.code in (429,) or e.code >= 500 else "bad"
        except OSError:
            return "retry"

    def worker(self):
        while True:
            phone_id, sub, message, urgent = self.jobs.get()
            for wait in (0, *RETRIES):
                time.sleep(wait)
                result = self.send(phone_id, sub, message, urgent)
                if result != "retry":
                    break
            if result == "gone":
                self.phones.set_push(phone_id, None)

    def allowed(self, phone_id):
        now = time.time()
        recent = [t for t in self.sent.get(phone_id, []) if now - t < 60]
        if len(recent) >= PER_MINUTE:
            return False
        self.sent[phone_id] = recent + [now]
        return True

    def notify(self, kind, title, body="", tag="", urgent=False, away_for=None, app=""):
        """Queues a push for each phone that wants this kind of event.
        kind is "timer", "notice" or "pc_on"; a notice goes out only while the PC is unattended,
        and shows only the app's name to a phone that hides what notifications say."""
        for phone in self.phones.with_push():
            prefs = clean_prefs(phone.get("prefs"))
            if kind == "notice":
                if not prefs["away"] or (away_for is not None and away_for < prefs["away_minutes"] * 60):
                    continue
            elif not prefs.get(kind):
                continue
            if not self.allowed(phone["id"]):
                continue
            message = {"title": title[:TITLE_MAX] or "Desk", "body": body[:BODY_MAX], "tag": tag}
            if kind == "notice" and not prefs["content"]:
                message = {"title": (app or "Desk")[:TITLE_MAX], "body": "New notification", "tag": tag}
            try:
                self.jobs.put_nowait((phone["id"], phone["push"], message, urgent))
            except queue.Full:
                pass

    def test(self, phone):
        if not phone.get("push"):
            return False
        try:
            self.jobs.put_nowait((phone["id"], phone["push"], {
                "title": "Desk", "body": "Notifications from your PC work.", "tag": "test"}, True))
        except queue.Full:
            return False
        return True
