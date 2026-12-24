"""The punch log: every punch of a day as it came in -- from devices, files
and by hand -- with how it counted. Read-only. Punches that never reached the
register (held for want of a mapping, or skipped) are in it with their
reason, so a missing punch can be told from one that was not counted."""

from datetime import datetime, time, timedelta

from django.db.models import Q

from timekeepingio.models import Punch
from timekeepingio.services.base import DHAKA

from ..models import IntakePunch
from .ops import Resolver

SOURCES = ("DEVICE", "FILE", "MANUAL")


def _uses(punches):
    """{punch id: FIRST_IN | LAST_OUT | BETWEEN} over each person's whole
    business date, which is how the register reads it."""
    keys = {(p.employee_id, p.business_date) for p in punches}
    days = {}
    for p in (Punch.objects.filter(employee_id__in={k[0] for k in keys}, business_date__in={k[1] for k in keys},
                                   void__isnull=True).order_by("punched_at", "pk")):
        days.setdefault((p.employee_id, p.business_date), []).append(p)
    out = {}
    for rows in days.values():
        first = next((p for p in rows if p.direction == "IN"), None)
        outs = [p for p in rows if p.direction == "OUT" and (first is None or p.punched_at > first.punched_at)]
        for p in rows:
            out[p.pk] = "FIRST_IN" if p is first else "LAST_OUT" if outs and p is outs[-1] else "BETWEEN"
    return out


def day(company, site, d, *, q="", source=None, state=None, page=1, limit=50):
    start = datetime.combine(d, time.min, tzinfo=DHAKA)
    span = dict(punched_at__gte=start, punched_at__lt=start + timedelta(days=1))
    intake = list(IntakePunch.objects.filter(company=company, **span)
                  .filter(Q(register_punch__site=site)
                          | Q(register_punch__isnull=True) & (Q(device__site=site) | Q(batch__site=site)))
                  .select_related("employee__department", "device", "batch", "profile", "register_punch__void"))
    # Register punches with no intake record: the register's own import, or by hand.
    direct = list(Punch.objects.filter(company=company, site=site, intake__isnull=True, **span)
                  .select_related("employee__department", "void"))
    uses = _uses([p.register_punch for p in intake if p.register_punch_id] + direct)

    resolvers = {}

    def owner(p):
        """Whose it is. A skipped punch is stored without its employee."""
        if p.employee_id or p.state != "SKIPPED":
            return p.employee
        of = p.device or p.profile
        key = (type(of), of.pk)
        if key not in resolvers:
            resolvers[key] = Resolver(company, of)
        return resolvers[key].employee(p.device_user_id, p.punch_date)

    def row(p, reg, src, label, ref):
        if reg is None:
            state, note = {"ORPHAN": ("HELD", f"Device ID {p.device_user_id} is not mapped to an employee"),
                           "REVERSED": ("VOID", "The import was reversed")}.get(p.state, ("SKIPPED", p.skip_reason))
        elif getattr(reg, "void", None) is not None:
            state, note = "VOID", reg.void.reason
        else:
            state, note = uses.get(reg.pk, "BETWEEN"), None
        e = owner(p) if reg is None else p.employee
        received = p.created_at.astimezone(DHAKA)
        return {"uid": str(p.uid), "at": p.punched_at.astimezone(DHAKA).isoformat(), "receivedAt": received.isoformat(),
                "employee": {"code": e.code, "nameEn": e.name_en,
                             "department": e.department.title if e.department else None} if e else None,
                "businessDate": reg.business_date.isoformat() if reg else None,
                "deviceUserId": getattr(p, "device_user_id", None), "source": src, "sourceLabel": label, "ref": ref,
                "direction": reg.direction if reg else p.direction, "state": state, "note": note or None}

    rows = [row(p, p.register_punch, "DEVICE" if p.device_id else "FILE", p.device_label,
                None if p.device_id else p.batch.reference) for p in intake]
    for p in direct:
        src = {"DEVICE": "DEVICE", "IMPORT": "FILE"}.get(p.source, "MANUAL")
        rows.append(row(p, p, src, p.get_source_display(), None))
    rows.sort(key=lambda r: (r["at"], r["uid"]), reverse=True)
    counts = {"all": len(rows), **{s: sum(r["source"] == s for r in rows) for s in SOURCES},
              **{s: sum(r["state"] == s for r in rows) for s in ("HELD", "SKIPPED", "VOID")}}
    counts["counted"] = len(rows) - counts["HELD"] - counts["SKIPPED"] - counts["VOID"]
    if source in SOURCES:
        rows = [r for r in rows if r["source"] == source]
    if state in ("HELD", "SKIPPED", "VOID"):
        rows = [r for r in rows if r["state"] == state]
    if q:
        needle = q.lower()
        rows = [r for r in rows if needle in " ".join(filter(None, (
            r["employee"] and r["employee"]["nameEn"], r["employee"] and r["employee"]["code"],
            r["deviceUserId"], r["sourceLabel"], r["ref"]))).lower()]
    total, pages = len(rows), max(1, -(-len(rows) // limit))
    page = max(1, min(page, pages))
    return {"date": d.isoformat(), "rows": rows[(page - 1) * limit: page * limit], "counts": counts, "count": total,
            "page": page, "pages": pages}
