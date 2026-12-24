"""Hikvision access and attendance terminals, HTTP Listening.

The device posts every event -- doors opening, failed reads, heartbeats --
as JSON, either as the body or inside multipart/form-data beside a photo.
Only a successful verification of a known person is a punch. Built against a
DS-K1T8005EFWX-B, firmware V3.25.0, which reports no attendance status
unless its attendance mode is switched on.
"""

import json
from datetime import datetime

from timekeepingio.services.base import DHAKA

from .base import LivePunch, Unreadable

ACCESS_EVENT = 5  # majorEventType

# subEventType values that mean "verified". Their neighbours are the failures
# and timeouts of the same methods, so this is a list, never a range.
VERIFIED = {
    0x01,  # card
    0x02,  # card and password
    0x26,  # fingerprint
    0x28,  # card and fingerprint
    0x2B,  # card, fingerprint and password
    0x2E,  # fingerprint and password
    0x36,  # face and fingerprint
    0x39,  # face and password
    0x3C,  # face and card
    0x3F,  # face, password and fingerprint
    0x42,  # face, card and fingerprint
    0x45,  # employee number and fingerprint
    0x48,  # employee number, fingerprint and password
    0x4B,  # face
    0x4D,  # employee number and face
    0x65,  # employee number and password
}

DIRECTIONS = {"checkIn": "IN", "breakIn": "IN", "overtimeIn": "IN",
              "checkOut": "OUT", "breakOut": "OUT", "overtimeOut": "OUT"}


def _objects(body):
    """Every JSON object in the body that names an event type. Scanned rather
    than parsed as multipart: the part's name and headers vary by firmware."""
    text = body.decode("utf-8", "replace")
    decoder, at, out = json.JSONDecoder(), 0, []
    while (at := text.find("{", at)) != -1:
        try:
            obj, at = decoder.raw_decode(text, at)
        except ValueError:
            at += 1
            continue
        if isinstance(obj, dict) and ("eventType" in obj or "AccessControllerEvent" in obj):
            out.append(obj)
    return out


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _time(e):
    try:
        at = datetime.fromisoformat(str(e.get("dateTime") or ""))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=DHAKA)


def clock(body):
    """The device's time at its latest event of any kind, or None."""
    return max(filter(None, map(_time, _objects(body))), default=None)


def punches(body, content_type=""):
    events = _objects(body)
    if not events:
        # Some firmware sends its heartbeat as XML.
        if b"EventNotificationAlert" in body:
            return []
        raise Unreadable("No Hikvision event in the request.")
    out = []
    for e in events:
        acs = e.get("AccessControllerEvent")
        if not isinstance(acs, dict):
            continue
        who = str(acs.get("employeeNoString") or acs.get("employeeNo") or "").strip()
        if _int(acs.get("majorEventType")) != ACCESS_EVENT or _int(acs.get("subEventType")) not in VERIFIED or not who:
            continue
        at = _time(e)
        if at is None:
            raise Unreadable("The event has no readable dateTime.")
        out.append(LivePunch(device_user_id=who[:60], punched_at=at.replace(microsecond=0),
                             direction=DIRECTIONS.get(acs.get("attendanceStatus")),
                             event_no=max(_int(acs.get("serialNo")), 0),
                             terminal=str(acs.get("deviceName") or "")[:120],
                             raw=json.dumps(e, ensure_ascii=False)))
    return out
