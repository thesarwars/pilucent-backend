"""One day of a site, person by person: who is in, late, away or not here
yet. The same computation as the grid (`Window`), read while the day is still
running -- so it says "not in yet" where the grid says nothing, and never
calls anyone absent before someone has decided it."""

from django.db.models import Q
from django.utils import timezone

from common import clock

from ..choices import DayStatusChoices as S
from .base import DHAKA, ensure_period, month_start, shift_on, site_employees
from .engine import HALF, HOLIDAY, WEEKLY, WORKING, hhmm
from .ops import period_out, rules_of
from .window import Window

# Every row is in exactly one of these; LATE is a flag on those who are in.
IN, DUE, NOT_IN, ABSENT, LEAVE, OFF, MISSING, NO_SHIFT = (
    "IN", "DUE", "NOT_IN", "ABSENT", "LEAVE", "OFF", "MISSING", "NO_SHIFT")


def _state(r, shift, kind, running, minute):
    if r.status in (S.ABSENT, S.LEAVE_WITHOUT_PAY):
        return ABSENT
    if r.status == S.ON_LEAVE:
        return LEAVE
    if r.status in (S.PRESENT, S.PRESENT_OT, S.HALF_DAY, S.ON_DUTY) or (r.pending and r.in_min is not None):
        return IN
    if r.status in (S.HOLIDAY, S.WEEKLY_HOLIDAY) or (r.pending and kind in (HOLIDAY, WEEKLY)):
        return OFF
    if r.no_shift or shift is None:
        return NO_SHIFT
    if r.in_min is not None or r.out_min is not None:
        return MISSING
    if not running:
        return NOT_IN
    return DUE if minute <= shift.start_min + shift.late_grace_minutes else NOT_IN


def day(company, site, d, *, dept=None, q=""):
    period = ensure_period(company, site, month_start(d))
    people = site_employees(company, site)
    if dept:
        people = people.filter(department__uid=dept)
    if q:
        people = people.filter(Q(code__icontains=q) | Q(name_en__icontains=q) | Q(name_bn__icontains=q))
    people = list(people)
    today = clock.today()
    now = timezone.now().astimezone(DHAKA)
    w = Window(company, site, people, d, d, rules_of(period))
    kind, name = w.kind_of(d)
    rows = []
    for e in people:
        if not w.employed(e, d):
            continue
        r = w.record(e, d)
        shift = shift_on(w.assignments.get(e.pk), d)
        state = _state(r, shift, kind, d == today, now.hour * 60 + now.minute) if d <= today else (
            OFF if kind in (HOLIDAY, WEEKLY) else DUE if shift else NO_SHIFT)
        late = r.late
        if r.pending and r.in_min is not None and shift and kind in (WORKING, HALF):
            # The engine leaves a running day alone; lateness is already a fact.
            late = max(0, r.in_min - shift.start_min - shift.late_grace_minutes)
        rows.append({
            "code": e.code, "nameEn": e.name_en, "nameBn": e.name_bn,
            "department": e.department.title if e.department else None,
            "shift": {"code": shift.code, "label": shift.label, "start": hhmm(shift.start_min),
                      "end": hhmm(shift.end_min)} if shift else None,
            "state": state, "status": r.status, "late": late if state == IN else 0,
            "inTime": hhmm(r.in_min) if r.in_min is not None else None,
            "outTime": hhmm(r.out_min) if r.out_min is not None else None,
            "worked": r.worked, "overtime": r.overtime, "adjusted": r.adjusted,
            "openExceptions": len(w.open_kinds(e, d)),
        })
    count = {s: sum(1 for r in rows if r["state"] == s)
             for s in (IN, DUE, NOT_IN, ABSENT, LEAVE, OFF, MISSING, NO_SHIFT)}
    return {
        "date": d.isoformat(), "isToday": d == today, "asOf": now.strftime("%H:%M"), "dayKind": kind,
        "holidayName": name, "period": period_out(period), "rows": rows,
        "counts": {**count, "LATE": sum(1 for r in rows if r["late"]), "all": len(rows)},
    }
