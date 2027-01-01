"""The Network page: traffic history, latency, addresses and a speed test.

Pings only run while the page is open. The speed test and the public address come from
Cloudflare (speed.cloudflare.com and 1.1.1.1), only when asked for.
"""
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from collections import deque

HISTORY = 120
PINGS = 60
SPEED_HOST = "https://speed.cloudflare.com"
TEST_SECONDS = 8


def read(path):
    with open(path) as f:
        return f.read()


def route():
    try:
        routes = json.loads(subprocess.run(["ip", "-j", "-4", "route", "show", "default"],
                                           capture_output=True, text=True).stdout or "[]")
    except ValueError:
        routes = []
    return (routes[0].get("dev"), routes[0].get("gateway")) if routes else (None, None)


def ping(host):
    done = subprocess.run(["ping", "-c", "1", "-W", "2", host], capture_output=True, text=True)
    found = re.search(r"time=([\d.]+)", done.stdout)
    return round(float(found[1]), 1) if found else None



def fetch(url, timeout, data=None, headers=None):
    # Cloudflare rejects Python's default user agent with 403.
    request = urllib.request.Request(url, data=data, headers={"User-Agent": "desk-dashboard", **(headers or {})})
    return urllib.request.urlopen(request, timeout=timeout)


class Network:
    def __init__(self):
        self.traffic = deque(maxlen=HISTORY)
        self.pings = {"router": deque(maxlen=PINGS), "internet": deque(maxlen=PINGS)}
        self.watched = 0
        self.public = {"at": 0, "ip": None, "place": None}
        self.speed = {"running": False, "phase": None, "down": None, "up": None, "latency": None,
                      "at": None, "error": None}

    def traffic_loop(self):
        last = None
        while True:
            nic, _ = route()
            try:
                line = next(l for l in read("/proc/net/dev").splitlines() if nic and l.strip().startswith(f"{nic}:"))
                cols = line.split(":", 1)[1].split()
                now, down, up = time.monotonic(), int(cols[0]), int(cols[8])
                if last and last[0] == nic:
                    span = now - last[1]
                    self.traffic.append([round(max(0, down - last[2]) / span), round(max(0, up - last[3]) / span)])
                last = (nic, now, down, up)
            except (StopIteration, OSError, ValueError):
                last = None
            time.sleep(1)

    def ping_loop(self):
        while True:
            if time.monotonic() - self.watched < 30:
                _, gateway = route()
                self.pings["router"].append(ping(gateway) if gateway else None)
                self.pings["internet"].append(ping("1.1.1.1"))
                time.sleep(2)
            else:
                time.sleep(1)

    def find_public(self):
        if time.time() - self.public["at"] < 600:
            return
        self.public["at"] = time.time()
        try:
            with fetch("https://1.1.1.1/cdn-cgi/trace", timeout=8) as reply:
                info = dict(l.split("=", 1) for l in reply.read(4000).decode().splitlines() if "=" in l)
            self.public.update(ip=info.get("ip"), place=info.get("colo"))
        except (OSError, ValueError):
            self.public.update(ip=None, place=None)

    def info(self):
        nic, gateway = route()
        address = speed = None
        if nic:
            try:
                data = json.loads(subprocess.run(["ip", "-j", "-4", "addr", "show", "dev", nic],
                                                 capture_output=True, text=True).stdout or "[]")
                address = data[0]["addr_info"][0]["local"]
            except (ValueError, IndexError, KeyError):
                pass
            try:
                speed = int(read(f"/sys/class/net/{nic}/speed"))
            except (OSError, ValueError):
                pass
        return {"nic": nic, "wifi": bool(nic) and os.path.isdir(f"/sys/class/net/{nic}/wireless"),
                "link": speed if speed and speed > 0 else None, "address": address, "gateway": gateway}

    def state(self):
        self.watched = time.monotonic()
        threading.Thread(target=self.find_public, daemon=True).start()
        return {"traffic": list(self.traffic), "pings": {k: list(v) for k, v in self.pings.items()},
                "info": self.info(), "public": {k: v for k, v in self.public.items() if k != "at"},
                "speed": self.speed}

    def speed_test(self):
        if self.speed["running"]:
            return
        self.speed.update(running=True, phase="latency", down=None, up=None, latency=None, error=None)
        threading.Thread(target=self._speed_test, daemon=True).start()

    def _speed_test(self):
        try:
            times = []
            for _ in range(5):
                start = time.monotonic()
                with fetch(f"{SPEED_HOST}/__down?bytes=0", timeout=5) as reply:
                    reply.read()
                times.append((time.monotonic() - start) * 1000)
            self.speed["latency"] = round(sorted(times)[len(times) // 2])

            self.speed["phase"] = "down"
            got, start = 0, time.monotonic()
            while time.monotonic() - start < TEST_SECONDS:
                with fetch(f"{SPEED_HOST}/__down?bytes=50000000", timeout=10) as reply:
                    while time.monotonic() - start < TEST_SECONDS:
                        chunk = reply.read(262144)
                        if not chunk:
                            break
                        got += len(chunk)
                        self.speed["down"] = round(got * 8 / (time.monotonic() - start) / 1e6, 1)

            self.speed["phase"] = "up"
            sent, start, block = 0, time.monotonic(), os.urandom(4_000_000)
            while time.monotonic() - start < TEST_SECONDS:
                with fetch(f"{SPEED_HOST}/__up", timeout=15, data=block,
                           headers={"Content-Type": "application/octet-stream"}) as reply:
                    reply.read()
                sent += len(block)
                self.speed["up"] = round(sent * 8 / (time.monotonic() - start) / 1e6, 1)
            self.speed["at"] = time.time()
        except OSError as e:
            self.speed["error"] = str(getattr(e, "reason", "") or e)[:120]
        finally:
            self.speed.update(running=False, phase=None)
