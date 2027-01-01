"""Upcoming events from iCal (.ics) links: Google, iCloud, Outlook, Fastmail, Proton and others.

The links are listed in ~/.config/omarchy-tablet/calendars.toml and read every 15 minutes.
"""
import datetime as dt
import re
import threading
import time
import tomllib
import urllib.request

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


def short_error(error):
    text = str(getattr(error, "reason", "") or error)
    return text[:120] or type(error).__name__


class Calendars:
    def __init__(self, path):
        self.path = path
        self.state = {"configured": False, "calendars": [], "events": []}
        self.texts = {}
        self.wake = threading.Event()

    def settings(self):
        try:
            with open(self.path, "rb") as f:
                entries = tomllib.load(f).get("calendar", [])
        except FileNotFoundError:
            return None
        except (OSError, tomllib.TOMLDecodeError) as e:
            return [{"name": "calendars.toml", "error": short_error(e)}]
        feeds = []
        for i, entry in enumerate(entries if isinstance(entries, list) else []):
            if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
                continue
            color = entry.get("color")
            feeds.append({
                "name": str(entry.get("name") or f"Calendar {i + 1}")[:40], "url": entry["url"],
                "color": color if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color) else COLORS[i % len(COLORS)],
            })
        return feeds

    def refresh(self):
        feeds = self.settings()
        if feeds is None:
            self.state = {"configured": False, "calendars": [], "events": []}
            return
        today = dt.datetime.now(LOCAL).replace(hour=0, minute=0, second=0, microsecond=0)
        start = today.replace(day=1) - dt.timedelta(days=7)
        end = today + dt.timedelta(days=max(DAYS_AHEAD, 42))
        calendars, events = [], []
        for feed in feeds:
            info = {"name": feed["name"], "color": feed.get("color"), "error": feed.get("error")}
            calendars.append(info)
            if "url" not in feed:
                continue
            try:
                self.texts[feed["url"]] = fetch(feed["url"])
            except Exception as e:  # noqa: BLE001 - one broken feed must not stop the others
                info["error"] = short_error(e)
            text = self.texts.get(feed["url"])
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
                    "calendar": feed["name"], "color": feed["color"],
                })
        events.sort(key=lambda e: (e["startTs"], not e["allDay"], e["title"]))
        self.state = {"configured": True, "calendars": calendars, "events": events[:400],
                      "updated": time.time()}

    def loop(self):
        while True:
            self.refresh()
            self.wake.wait(REFRESH)
            self.wake.clear()
