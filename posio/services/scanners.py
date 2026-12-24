"""Barcode scanners at the counters: what they are, how they read, and what
they last did. See `PosScanner` for why the identity is entered, not read."""

from datetime import timedelta

from django.db.models import F
from django.utils import timezone

from ..models import PosCounter, PosScanner, PosScannerConnectionChoices
from .counter import PosRefused, find_code

LIVE = timedelta(minutes=10)  # a scan within this is "Connected"
IDLE = timedelta(hours=12)  # within this is "Idle"; older is "Not seen"
FIELDS = {"name": "name", "brand": "brand", "model": "model", "serialNumber": "serial_number",
          "connection": "connection", "readsQr": "reads_qr", "keyGapMs": "key_gap_ms", "minLength": "min_length",
          "prefix": "prefix", "suffix": "suffix"}


def status(s, now=None):
    if not s.is_active:
        return "OFF"
    if s.last_seen_at is None:
        return "NEVER"
    age = (now or timezone.now()) - s.last_seen_at
    return "LIVE" if age <= LIVE else "IDLE" if age <= IDLE else "STALE"


def scanner_out(s, now=None):
    now = now or timezone.now()
    today = timezone.localdate(now)
    return {
        "uid": str(s.uid), "name": s.name, "brand": s.brand, "model": s.model, "serialNumber": s.serial_number,
        "connection": s.connection, "readsQr": s.reads_qr, "keyGapMs": s.key_gap_ms, "minLength": s.min_length,
        "prefix": s.prefix, "suffix": s.suffix, "isActive": s.is_active,
        "counter": {"uid": str(s.counter.uid), "name": s.counter.name},
        "status": status(s, now), "lastSeenAt": s.last_seen_at.isoformat() if s.last_seen_at else None,
        "lastCode": s.last_code or None, "lastMatched": s.last_matched,
        "scansToday": s.scans_that_day if s.scans_on == today else 0, "totalScans": s.total_scans,
    }


def listing(company):
    now = timezone.now()
    return [scanner_out(s, now) for s in PosScanner.objects.filter(company=company).select_related("counter")]


def _clean(data, partial):
    out, errors = {}, {}
    for key, field in FIELDS.items():
        if key not in data:
            continue
        v = data[key]
        if field in ("name", "brand", "model", "serial_number", "prefix", "suffix"):
            v = (v or "").strip()
            limit = {"name": 120, "prefix": 10, "suffix": 10}.get(field, 80)
            if len(v) > limit:
                errors[key] = [f"At most {limit} characters."]
        elif field == "connection":
            if v not in PosScannerConnectionChoices.values:
                errors[key] = ["Pick USB, wireless dongle or Bluetooth."]
        elif field == "reads_qr":
            v = bool(v)
        else:
            try:
                v = int(v)
            except (TypeError, ValueError):
                errors[key] = ["A whole number."]
                continue
            lo, hi = (10, 300) if field == "key_gap_ms" else (1, 64)
            if not lo <= v <= hi:
                errors[key] = [f"Between {lo} and {hi}."]
        out[field] = v
    if not partial and not out.get("name"):
        errors["name"] = ["Give the scanner a name, such as “Till 1 scanner”."]
    if partial and "name" in out and not out["name"]:
        errors["name"] = ["A scanner needs a name."]
    if errors:
        raise PosRefused(errors)
    return out


def _counter(company, uid):
    qs = PosCounter.objects.filter(company=company, is_active=True)
    c = qs.filter(uid=uid).first() if uid else qs.first()
    if c is None:
        raise PosRefused({"counter": ["Pick a counter."]})
    return c


def add(company, data, user=None):
    fields = _clean(data, partial=False)
    return PosScanner.objects.create(company=company, counter=_counter(company, data.get("counter")),
                                     created_by=user, **fields)


def edit(s, data):
    fields = _clean(data, partial=True)
    if "counter" in data:
        fields["counter"] = _counter(s.company, data["counter"])
    if "isActive" in data:
        fields["is_active"] = bool(data["isActive"])
    for k, v in fields.items():
        setattr(s, k, v)
    s.save()
    return s


def seen(s, code):
    """One scan. Counted atomically, so two tabs at one till cannot lose one."""
    code = (code or "").strip()[:64]
    if not code:
        raise PosRefused({"code": ["Nothing was scanned."]})
    now = timezone.now()
    today = timezone.localdate(now)
    matched = find_code(s.company, code) is not None
    same_day = s.scans_on == today
    PosScanner.objects.filter(pk=s.pk).update(
        last_seen_at=now, last_code=code, last_matched=matched, scans_on=today, total_scans=F("total_scans") + 1,
        scans_that_day=(F("scans_that_day") + 1) if same_day else 1)
    s.refresh_from_db()
    return s
