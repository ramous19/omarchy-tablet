"""Upcoming events from calendars listed in ~/.config/omarchy-tablet/calendars.toml.

Two kinds of entries, read every 15 minutes:
- [[calendar]]: an iCal (.ics) link, as Google, Outlook, Proton and others share them.
- [[account]]: a CalDAV account, such as iCloud (the iPhone's calendar), Fastmail, Yahoo or
  Nextcloud. Every calendar in the account shows up, read with an app-specific password.
"""
import base64
import datetime as dt
import re
import shlex
import subprocess
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from xml.etree import ElementTree

from dateutil import rrule, tz

CONFIG = "~/.config/omarchy-tablet/calendars.toml"
REFRESH = 900
SIZE_MAX = 20_000_000
DAYS_AHEAD = 14
COLORS = ["#7aa2f7", "#9ece6a", "#e0af68", "#ad8ee6", "#f7768e", "#449dab"]
# Outlook names its time zones the Windows way.
WINDOWS_ZONES = {
    "Israel Standard Time": "Asia/Jerusalem", "Jerusalem Standard Time": "Asia/Jerusalem",
    "UTC": "UTC", "GMT Standard Time": "Europe/London", "W. Europe Standard Time": "Europe/Berlin",
    "Romance Standard Time": "Europe/Paris", "Central Europe Standard Time": "Europe/Budapest",
    "Central European Standard Time": "Europe/Warsaw", "E. Europe Standard Time": "Europe/Bucharest",
    "FLE Standard Time": "Europe/Kiev", "GTB Standard Time": "Europe/Athens",
    "Eastern Standard Time": "America/New_York", "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver", "Pacific Standard Time": "America/Los_Angeles",
    "India Standard Time": "Asia/Kolkata", "China Standard Time": "Asia/Shanghai",
    "Tokyo Standard Time": "Asia/Tokyo", "AUS Eastern Standard Time": "Australia/Sydney",
}
LOCAL = tz.tzlocal()
PROVIDERS = {
    "icloud": ("iCloud", "https://caldav.icloud.com/"),
    "fastmail": ("Fastmail", "https://caldav.fastmail.com/"),
    "yahoo": ("Yahoo", "https://caldav.calendar.yahoo.com/"),
}
DAV, CALDAV, APPLE = "DAV:", "urn:ietf:params:xml:ns:caldav", "http://apple.com/ns/ical/"
NS = {"d": DAV, "c": CALDAV, "a": APPLE}
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
ASK_PRINCIPAL = '<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>'
ASK_HOME = ('<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            '<d:prop><c:calendar-home-set/></d:prop></d:propfind>')
ASK_CALENDARS = ('<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:a="http://apple.com/ns/ical/">'
                 '<d:prop><d:resourcetype/><d:displayname/><a:calendar-color/><c:supported-calendar-component-set/>'
                 '</d:prop></d:propfind>')
ASK_EVENTS = ('<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
              '<d:prop><c:calendar-data/></d:prop><c:filter><c:comp-filter name="VCALENDAR">'
              '<c:comp-filter name="VEVENT"><c:time-range start="{start}" end="{end}"/></c:comp-filter>'
              '</c:comp-filter></c:filter></c:calendar-query>')


def unescape(text):
    return re.sub(r"\\([\\;,nN])", lambda m: "\n" if m[1] in "nN" else m[1], text)


def lines(text):
    """Unfolds an iCal file into (name, params, value) rows."""
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        head, _, value = line.partition(":")
        name, *params = head.split(";")
        values = {}
        for param in params:
            key, _, value_of = param.partition("=")
            values[key.upper()] = value_of
        yield name.upper(), values, value


def zone(name):
    name = (name or "").strip('"')
    return tz.gettz(WINDOWS_ZONES.get(name, name)) if name else None


def when(value, params):
    """Returns an aware datetime and whether it is a whole day."""
    value = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", value):
        day = dt.datetime.strptime(value[:8], "%Y%m%d")
        return day.replace(tzinfo=LOCAL), True
    moment = dt.datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
    if value.endswith("Z"):
        return moment.replace(tzinfo=dt.timezone.utc), False
    return moment.replace(tzinfo=zone(params.get("TZID")) or LOCAL), False


def duration(value):
    m = re.fullmatch(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value.strip())
    if not m:
        return dt.timedelta()
    weeks, days, hours, minutes, seconds = (int(x or 0) for x in m.groups()[1:])
    span = dt.timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)
    return -span if m[1] == "-" else span


def rule_text(rule, start):
    """dateutil wants UNTIL in UTC when the start has a time zone, which iCal doesn't promise."""
    parts = []
    for part in rule.split(";"):
        key, _, value = part.partition("=")
        if key.upper() == "UNTIL" and not value.endswith("Z"):
            if re.fullmatch(r"\d{8}", value):
                until = dt.datetime.strptime(value, "%Y%m%d").replace(hour=23, minute=59, second=59, tzinfo=LOCAL)
            else:
                until = dt.datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=start.tzinfo)
            value = until.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        parts.append(f"{key}={value}")
    return ";".join(parts)


def events_in(text, start, end):
    found, moved = [], {}
    event = None
    for name, params, value in lines(text):
        if name == "BEGIN" and value.upper() == "VEVENT":
            event = {"exdates": [], "rdates": []}
        elif name == "END" and value.upper() == "VEVENT" and event is not None:
            if "start" in event and event.get("status") != "CANCELLED":
                if "recurrence" in event:
                    moved.setdefault(event.get("uid"), []).append(event)
                else:
                    found.append(event)
            event = None
        elif event is None:
            continue
        elif name == "DTSTART":
            event["start"], event["all_day"] = when(value, params)
        elif name == "DTEND":
            event["end"] = when(value, params)[0]
        elif name == "DURATION":
            event["duration"] = duration(value)
        elif name == "SUMMARY":
            event["title"] = unescape(value)
        elif name == "LOCATION":
            event["location"] = unescape(value)
        elif name == "UID":
            event["uid"] = value
        elif name == "STATUS":
            event["status"] = value.upper()
        elif name == "RRULE":
            event["rule"] = value
        elif name == "RECURRENCE-ID":
            event["recurrence"] = when(value, params)[0]
        elif name in ("EXDATE", "RDATE"):
            for item in value.split(","):
                if item:
                    event["exdates" if name == "EXDATE" else "rdates"].append(when(item, params)[0])

    results = []
    for event in found:
        first = event["start"]
        length = (event["end"] - first) if "end" in event else event.get(
            "duration", dt.timedelta(days=1) if event["all_day"] else dt.timedelta())
        starts = [first]
        if "rule" in event or event["rdates"]:
            dates = rrule.rruleset()
            if "rule" in event:
                try:
                    dates.rrule(rrule.rrulestr(rule_text(event["rule"], first), dtstart=first))
                except (ValueError, TypeError):
                    dates.rdate(first)
            else:
                dates.rdate(first)
            for day in event["rdates"]:
                dates.rdate(day)
            for day in event["exdates"]:
                dates.exdate(day)
            starts = dates.between(start - length - dt.timedelta(days=1), end, inc=True)
        replaced = {o["recurrence"]: o for o in moved.get(event.get("uid"), [])}
        for begin in starts:
            if begin not in replaced:
                results.append((event, begin, begin + length))
        for item in replaced.values():
            item_length = (item["end"] - item["start"]) if "end" in item else item.get("duration", length)
            results.append(({**event, **item}, item["start"], item["start"] + item_length))
    return [(e, b, f) for e, b, f in results if f > start and b < end]


def fetch(url):
    url = re.sub(r"^webcals?://", "https://", url.strip())
    if not url.startswith(("https://", "http://")):
        raise ValueError("the link has to start with https:// or webcal://")
    request = urllib.request.Request(url, headers={"User-Agent": "desk-dashboard"})
    with urllib.request.urlopen(request, timeout=20) as reply:
        data = reply.read(SIZE_MAX + 1)
    if len(data) > SIZE_MAX:
        raise ValueError("the calendar is too large")
    return data.decode("utf-8", "replace")


class KeepMethod(urllib.request.HTTPRedirectHandler):
    """urllib turns redirects into GETs; CalDAV ones are followed by hand instead."""
    def redirect_request(self, *args):
        return None


dav_opener = urllib.request.build_opener(KeepMethod)


def dav(url, method, body, auth, depth):
    """Sends a WebDAV request and returns the final address and the parsed answer."""
    for _ in range(5):
        parts = urllib.parse.urlsplit(url)
        # The password travels with every request, so it only goes over https (or to this PC).
        if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in LOOPBACK):
            raise ValueError("the account's address has to start with https://")
        request = urllib.request.Request(url, data=body.encode(), method=method, headers={
            "Authorization": auth, "Depth": depth, "User-Agent": "desk-dashboard",
            "Content-Type": "application/xml; charset=utf-8",
        })
        try:
            with dav_opener.open(request, timeout=20) as reply:
                data = reply.read(SIZE_MAX + 1)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                url = urllib.parse.urljoin(url, e.headers["Location"])
                continue
            if e.code in (401, 403):
                raise ValueError("the server refused the username or app-specific password") from None
            raise
        if len(data) > SIZE_MAX:
            raise ValueError("the server's answer is too large")
        return url, ElementTree.fromstring(data)
    raise ValueError("the server redirected too many times")


def first_text(element, path):
    found = element.find(path, NS)
    return found.text.strip() if found is not None and found.text and found.text.strip() else None


def discover(base, auth):
    """Finds the calendars of a CalDAV account that hold events."""
    url, answer = dav(base, "PROPFIND", ASK_PRINCIPAL, auth, "0")
    principal = first_text(answer, ".//d:current-user-principal/d:href")
    if not principal:
        url, answer = dav(urllib.parse.urljoin(base, "/.well-known/caldav"), "PROPFIND", ASK_PRINCIPAL, auth, "0")
        principal = first_text(answer, ".//d:current-user-principal/d:href")
    if not principal:
        raise ValueError("the server didn't say where the account's calendars are")
    url, answer = dav(urllib.parse.urljoin(url, principal), "PROPFIND", ASK_HOME, auth, "0")
    home = first_text(answer, ".//c:calendar-home-set/d:href")
    if not home:
        raise ValueError("the server didn't say where the account's calendars are")
    url, answer = dav(urllib.parse.urljoin(url, home), "PROPFIND", ASK_CALENDARS, auth, "1")
    found = []
    for response in answer.findall("d:response", NS):
        if response.find(".//d:resourcetype/c:calendar", NS) is None:
            continue
        kinds = [c.get("name") for c in response.findall(".//c:supported-calendar-component-set/c:comp", NS)]
        if kinds and "VEVENT" not in kinds:
            continue
        path = first_text(response, "d:href")
        if not path:
            continue
        color = (first_text(response, ".//a:calendar-color") or "")[:7]
        found.append({
            "name": (first_text(response, ".//d:displayname") or path.rstrip("/").rsplit("/", 1)[-1])[:40],
            "url": urllib.parse.urljoin(url, path),
            "color": color if re.fullmatch(r"#[0-9a-fA-F]{6}", color) else None,
        })
    return found


def calendar_data(url, auth, start, end):
    """The events of one CalDAV calendar that touch the time range, as one iCal text."""
    utc = lambda moment: moment.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    _, answer = dav(url, "REPORT", ASK_EVENTS.format(start=utc(start), end=utc(end)), auth, "1")
    return "\n".join(e.text for e in answer.iter(f"{{{CALDAV}}}calendar-data") if e.text)


def password_of(entry):
    if isinstance(entry.get("password_command"), str):
        done = subprocess.run(shlex.split(entry["password_command"]), capture_output=True, text=True, timeout=15)
        if done.returncode != 0:
            raise ValueError("password_command failed")
        return done.stdout.strip()
    if isinstance(entry.get("password"), str):
        return entry["password"]
    raise ValueError("the account needs a password or password_command")


def short_error(error):
    text = str(getattr(error, "reason", "") or error)
    return text[:120] or type(error).__name__


class Calendars:
    def __init__(self, path):
        self.path = path
        self.state = {"configured": False, "calendars": [], "events": []}
        self.texts = {}
        self.found = {}
        self.wake = threading.Event()

    def settings(self):
        """Returns the iCal links and CalDAV accounts, or None when there is no calendars.toml."""
        try:
            with open(self.path, "rb") as f:
                config = tomllib.load(f)
        except FileNotFoundError:
            return None
        except (OSError, tomllib.TOMLDecodeError) as e:
            return [{"kind": "broken", "name": "calendars.toml", "error": short_error(e)}]
        entries = []
        feeds = config.get("calendar", [])
        for i, entry in enumerate(feeds if isinstance(feeds, list) else []):
            if isinstance(entry, dict) and isinstance(entry.get("url"), str):
                entries.append({"kind": "ics", "name": str(entry.get("name") or f"Calendar {i + 1}")[:40],
                                "url": entry["url"], "color": entry.get("color")})
        accounts = config.get("account", [])
        for i, entry in enumerate(accounts if isinstance(accounts, list) else []):
            if not isinstance(entry, dict):
                continue
            provider = str(entry.get("provider", "")).lower()
            label, known_url = PROVIDERS.get(provider, (provider.title(), None))
            url = entry.get("url") if isinstance(entry.get("url"), str) else known_url
            only = entry.get("calendars")
            entries.append({
                "kind": "caldav", "entry": entry, "url": url,
                "name": str(entry.get("name") or label or f"Account {i + 1}")[:40],
                "username": entry.get("username") if isinstance(entry.get("username"), str) else None,
                "only": {str(n) for n in only} if isinstance(only, list) else None,
                "color": entry.get("color"),
            })
        return entries

    def read(self, key, fetch_text):
        """Fetches a calendar's text, falling back to the last copy when the fetch fails."""
        try:
            self.texts[key] = fetch_text()
            return self.texts[key], None
        except Exception as e:  # noqa: BLE001 - one broken calendar must not stop the others
            return self.texts.get(key), short_error(e)

    def sources(self, entries, start, end):
        """Yields (name, color, text, error) for every calendar to show."""
        for entry in entries:
            if entry["kind"] == "broken":
                yield entry["name"], None, None, entry["error"]
            elif entry["kind"] == "ics":
                text, error = self.read(entry["url"], lambda: fetch(entry["url"]))
                yield entry["name"], entry["color"], text, error
            else:
                if not entry["url"]:
                    yield entry["name"], None, None, "set provider = \"icloud\" (or another) or the account's url"
                    continue
                if not entry["username"]:
                    yield entry["name"], None, None, "the account needs a username"
                    continue
                key = (entry["url"], entry["username"])
                try:
                    secret = f"{entry['username']}:{password_of(entry['entry'])}"
                    auth = "Basic " + base64.b64encode(secret.encode()).decode()
                    self.found[key] = discover(entry["url"], auth)
                except Exception as e:  # noqa: BLE001
                    if key not in self.found:
                        yield entry["name"], None, None, short_error(e)
                        continue
                    auth, problem = None, short_error(e)
                else:
                    problem = None
                shown = [c for c in self.found[key] if entry["only"] is None or c["name"] in entry["only"]]
                if not shown:
                    names = ", ".join(c["name"] for c in self.found[key]) or "none with events"
                    yield entry["name"], None, None, problem or f"no calendar by that name; it has {names}"
                    continue
                for calendar in shown:
                    if auth:
                        text, error = self.read(calendar["url"], lambda: calendar_data(calendar["url"], auth, start, end))
                    else:
                        text, error = self.texts.get(calendar["url"]), problem
                    yield calendar["name"], entry["color"] or calendar["color"], text, error

    def refresh(self):
        entries = self.settings()
        if entries is None:
            self.state = {"configured": False, "calendars": [], "events": []}
            return
        today = dt.datetime.now(LOCAL).replace(hour=0, minute=0, second=0, microsecond=0)
        start = today.replace(day=1) - dt.timedelta(days=7)
        end = today + dt.timedelta(days=max(DAYS_AHEAD, 42))
        calendars, events = [], []
        for i, (name, color, text, error) in enumerate(self.sources(entries, start, end)):
            if not (isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color)):
                color = COLORS[i % len(COLORS)]
            info = {"name": name, "color": color, "error": error}
            calendars.append(info)
            if not text:
                continue
            try:
                found = events_in(text, start, end)
            except Exception as e:  # noqa: BLE001
                info["error"] = f"couldn't read it: {short_error(e)}"
                continue
            for event, begin, finish in found:
                events.append({
                    "title": (event.get("title") or "(No title)")[:200],
                    "location": (event.get("location") or "")[:200],
                    "allDay": event["all_day"],
                    "start": begin.isoformat(), "end": finish.isoformat(),
                    "startTs": begin.timestamp(), "endTs": finish.timestamp(),
                    "calendar": name, "color": color,
                })
        events.sort(key=lambda e: (e["startTs"], not e["allDay"], e["title"]))
        self.state = {"configured": True, "calendars": calendars, "events": events[:400],
                      "updated": time.time()}

    def loop(self):
        while True:
            self.refresh()
            self.wake.wait(REFRESH)
            self.wake.clear()
