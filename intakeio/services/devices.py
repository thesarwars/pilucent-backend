"""Live attendance devices: the device record, its secret address, and the
path of a live punch into the register. Brand-neutral: the brand's adapter
(`services/adapters`) has already turned the request into `LivePunch`es.

A live punch follows the rules of an imported one (`services/ops`): kept as
reported, held when its device ID is unmapped, never written into a locked
month, never counted twice. Nothing is discarded silently -- a punch that does
not count is stored as skipped, with its reason.
"""

import hashlib
import re
import secrets
from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.utils import timezone

from employeeio.services.sites import site_of
from timekeepingio.models import PunchQuarantine
from timekeepingio.services.base import DHAKA, AttendanceRefused

from ..choices import DeviceBrandChoices, DeviceRecordsChoices, MatchingChoices
from ..models import AttendanceDevice, IntakePunch
from . import ops
from .adapters import ADAPTERS

# A second touch within this of a counted punch is the same punch: without
# it, touching the reader twice on arrival would read as leaving.
REPEAT = timedelta(minutes=2)
CLOCK_SLACK = timedelta(minutes=10)
YEAR = 366 * 24 * 3600
# Hikvision's runs the model, date and firmware together, so it is long.
SERIAL = re.compile(r"[A-Z0-9-]{6,60}")
PATH = "/api/v1/public/attendance-devices/{}/events"


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


# ------------------------------------------------------------------ devices


def brands():
    return [{"value": v, "label": label} for v, label in DeviceBrandChoices.choices if v in ADAPTERS]


def address(token=None):
    """What to type into the device, field by field. Without a token, the part
    known before the device is added."""
    base = urlsplit(settings.PUBLIC_API_URL)
    return {"protocol": (base.scheme or "https").upper(), "host": base.hostname,
            "port": base.port or (80 if base.scheme == "http" else 443), "path": PATH.format(token) if token else None}


def device_out(d):
    return {"uid": str(d.uid), "name": d.device_label, "brand": d.brand, "brandLabel": d.get_brand_display(),
            "model": d.model_name or None, "serialNumber": d.serial_number or None, "records": d.records,
            "clockOffsetSeconds": d.clock_offset_seconds, "employeeMatching": d.employee_matching,
            "site": {"uid": str(d.site.uid), "name": d.site.name}, "isActive": d.is_active,
            "lastSeenAt": d.last_seen_at.isoformat() if d.last_seen_at else None,
            "lastPunchAt": d.last_punch_at.isoformat() if d.last_punch_at else None,
            "createdBy": d.created_by_name or None, "createdAt": d.created_at.isoformat()}


def punch_out(p):
    return {"uid": str(p.uid), "deviceUserId": p.device_user_id,
            "at": p.punched_at.astimezone(DHAKA).isoformat(), "state": p.state, "skipReason": p.skip_reason or None,
            "direction": p.register_punch.direction if p.register_punch_id else p.direction,
            "employee": {"code": p.employee.code, "nameEn": p.employee.name_en} if p.employee_id else None}


def listing(company, recent=10):
    out = []
    today = timezone.now().astimezone(DHAKA).date()
    for d in AttendanceDevice.objects.filter(company=company).select_related("site"):
        rows = d.punches.select_related("employee", "register_punch").order_by("-punched_at")[:recent]
        counts = d.punches.aggregate(
            today=Count("pk", filter=Q(punch_date=today, state__in=("ACTIVE", "ORPHAN"))),
            held=Count("pk", filter=Q(state="ORPHAN")),
            unmapped=Count("device_user_id", filter=Q(state="ORPHAN"), distinct=True))
        out.append({**device_out(d), "punchesToday": counts["today"], "punchesHeld": counts["held"],
                    "idsHeld": counts["unmapped"], "recent": [punch_out(p) for p in rows]})
    return out


def _details(company, site, data, current=None):
    """What both adding and editing set: the checked fields, and what is
    wrong with them."""
    f = {"site": site, "model_name": str(data.get("model") or "").strip(),
         "serial_number": str(data.get("serialNumber") or "").strip().upper(),
         "records": data.get("records") or DeviceRecordsChoices.BOTH,
         "employee_matching": data.get("employeeMatching") or MatchingChoices.DEVICE_ID_MAP}
    errors = {}
    if site is None:
        errors["site"] = ["Choose the site the device is at."]
    if not 2 <= len(f["model_name"]) <= 120:
        errors["model"] = ["Enter the model, as printed on the device."]
    if not SERIAL.fullmatch(f["serial_number"]):
        errors["serialNumber"] = ["Enter the serial number: 6 to 60 letters, digits and dashes."]
    elif (AttendanceDevice.objects.filter(company=company, serial_number=f["serial_number"])
          .exclude(pk=current.pk if current else None).exists()):
        errors["serialNumber"] = ["Another device already has this serial number."]
    if f["records"] not in DeviceRecordsChoices.values:
        errors["records"] = ["Choose what the device records."]
    if f["employee_matching"] not in MatchingChoices.values:
        errors["employeeMatching"] = ["Choose how device users are matched to employees."]
    return f, errors


def add(company, site, data, *, user=None):
    name = str(data.get("name") or "").strip()
    brand = data.get("brand")
    fields, errors = _details(company, site, data)
    if not name or len(name) > 120:
        errors["name"] = ["Give the device a name of up to 120 characters, such as 'Main gate'."]
    if brand not in ADAPTERS:
        errors["brand"] = ["Choose a supported device brand."]
    if errors:
        raise ops.IntakeRefused(errors, status=400)
    token = secrets.token_urlsafe(24)
    try:
        with transaction.atomic():
            d = AttendanceDevice.objects.create(
                company=company, brand=brand, device_label=name, token_hash=_hash(token), **fields,
                created_by=ops._who(user), created_by_name=ops._name(user))
            ops.audit(company, "DEVICE_ADDED", user, site=site, after={"device": name, "brand": brand})
    except IntegrityError:
        raise ops.IntakeRefused({"name": [f"A device named {name} already exists."]}, status=409) from None
    return d, token


def edit(d, site, data, *, user=None):
    """Change a device's details. Punches already received stay as they are.
    The name is not among them: ID mappings and imports are kept under it."""
    fields, errors = _details(d.company, site, data, current=d)
    if errors:
        raise ops.IntakeRefused(errors, status=400)
    changed = {k: v for k, v in fields.items() if getattr(d, k) != v}
    if changed:
        show = lambda values: {k: v.name if k == "site" else v for k, v in values.items()}  # noqa: E731
        before = show({k: getattr(d, k) for k in changed})
        for k, v in changed.items():
            setattr(d, k, v)
        d.save(update_fields=[*changed, "updated_at"])
        ops.audit(d.company, "DEVICE_CHANGED", user, site=d.site, before={"device": d.device_label, **before},
                  after={"device": d.device_label, **show(changed)})
    return d


def set_active(d, active, *, user=None):
    if not isinstance(active, bool):
        raise ops.IntakeRefused({"isActive": ["isActive must be true or false."]}, status=400)
    d.is_active = active
    d.save(update_fields=["is_active", "updated_at"])
    ops.audit(d.company, "DEVICE_CHANGED", user, site=d.site, after={"device": d.device_label, "isActive": active})
    return d


def new_token(d, *, user=None):
    token = secrets.token_urlsafe(24)
    d.token_hash = _hash(token)
    d.save(update_fields=["token_hash", "updated_at"])
    ops.audit(d.company, "DEVICE_CHANGED", user, site=d.site, after={"device": d.device_label, "newAddress": True})
    return token


def by_token(token):
    return (AttendanceDevice.objects.filter(token_hash=_hash(token), is_active=True)
            .select_related("company", "site").first())


# ------------------------------------------------------------------ punches


def receive(d, body, content_type=""):
    """One request from the device. Raises `Unreadable` for a body the
    brand's adapter does not recognise."""
    now = timezone.now()
    seen = {"last_seen_at": now}
    if at := ADAPTERS[d.brand].clock(body):
        # Clamped to a year: a terminal that lost its battery says 1970.
        seen["clock_offset_seconds"] = max(-YEAR, min(YEAR, round((at - now).total_seconds())))
    AttendanceDevice.objects.filter(pk=d.pk).update(**seen)
    return [ingest(d, x) for x in ADAPTERS[d.brand].punches(body, content_type)]


def ingest(d, x):
    """Store one live punch. Answers IMPORTED, HELD, SKIPPED or DUPLICATE."""
    company = d.company
    direction = x.direction if d.records == DeviceRecordsChoices.BOTH else d.records
    local = x.punched_at.astimezone(DHAKA)
    with transaction.atomic():
        # One punch of a device at a time: a retry racing its original is a
        # duplicate, and IN/OUT is decided in turn.
        AttendanceDevice.objects.select_for_update().get(pk=d.pk)
        theirs = IntakePunch.objects.filter(company=company, device_label=d.device_label,
                                            device_user_id=x.device_user_id)
        if theirs.filter(punched_at=x.punched_at).exists():
            return "DUPLICATE"
        AttendanceDevice.objects.filter(pk=d.pk).update(last_punch_at=timezone.now())
        common = dict(company=company, device=d, device_label=d.device_label, device_user_id=x.device_user_id,
                      terminal=x.terminal, punched_at=x.punched_at, punch_date=local.date(),
                      punch_time=local.time(), direction=direction,
                      direction_source="EXPLICIT" if direction else "FIRST_IN", source_row=x.event_no,
                      raw_row=x.raw)

        def skip(reason, quarantine=None):
            IntakePunch.objects.create(**common, state="SKIPPED", skip_reason=reason[:255])
            if quarantine:
                PunchQuarantine.objects.create(company=company, site=d.site, device_id=d.device_label[:80],
                                               raw_payload={"deviceUserId": x.device_user_id, "raw": x.raw},
                                               reason=quarantine, detail=reason[:255])
            return "SKIPPED"

        if x.punched_at > timezone.now() + CLOCK_SLACK:
            return skip("Dated in the future: check the device's clock.", "FUTURE_DATED")
        near = theirs.filter(state__in=("ACTIVE", "ORPHAN"), punched_at__gt=x.punched_at - REPEAT,
                             punched_at__lt=x.punched_at + REPEAT)
        if direction:
            near = near.filter(direction=direction)
        if near.exists():
            return skip("Repeat: within two minutes of a counted punch.")

        e = ops.Resolver(company, d).employee(x.device_user_id, local.date())
        if e is None:
            first = not theirs.filter(state="ORPHAN").exists()
            IntakePunch.objects.create(**common, state="ORPHAN")
            if first:
                ops.event(company, "OrphanPunchesDetected", device=d.device_label, deviceIds={x.device_user_id: 1},
                          message=f"{d.device_label}: device ID {x.device_user_id} is not mapped to an employee")
            return "HELD"
        p = IntakePunch(**common, employee=e, state="ACTIVE")
        bd, _ = ops._business_date(e, p)
        if ops.Periods(company).is_locked(site_of(e), bd):
            return skip(f"{bd:%B %Y} is locked. Unlock it and upload the device's export to bring this punch in.",
                        "PERIOD_LOCKED")
        try:
            with transaction.atomic():
                p.save()
                p.register_punch = ops._register_write(company, p, e, None)
                p.save(update_fields=["register_punch", "updated_at"])
        except (ops.IntakeRefused, AttendanceRefused) as exc:
            return skip(f"The register refused it: {exc}")
    return "IMPORTED"
