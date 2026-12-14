"""The day board: who is in, late, not here yet or away, while the day runs."""

from datetime import date
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from common import clock
from employeeio.services.sites import default_site
from employeeio.test_support import ApiMixin, make_company, make_company_admin, make_employee, make_user, seed_rules

from .services import ops, today
from .test_support import assign, at, day_shift, publish, punch, worked_day

MON, FRI = date(2027, 3, 8), date(2027, 3, 12)


class TodayTests(ApiMixin, TestCase):
    def setUp(self):
        super().setUp()
        seed_rules()
        self.company = make_company("Day Co")
        self.site = default_site(self.company)
        self.shift = day_shift(self.company)  # 08:00-17:00, 10 minutes' grace
        self.emp = self.person(1)
        publish(self.company, 2027)

    def person(self, n, shift=True):
        e = make_employee(self.company, f"EMP-000{n}", f"Person {n}", doj=date(2025, 1, 1))
        if shift:
            assign(e, self.shift)
        return e

    def board(self, d=MON, now="09:00", **kw):
        with clock.frozen(MON), mock.patch.object(timezone, "now", return_value=at(f"{MON} {now}")):
            return today.day(self.company, self.site, d, **kw)

    def state(self, *args, **kw):
        return self.board(*args, **kw)["rows"][0]["state"]

    def test_nobody_is_called_absent_while_the_day_runs(self):
        self.assertEqual(self.state(now="07:30"), "DUE")
        self.assertEqual(self.state(now="08:10"), "DUE")  # within the grace
        self.assertEqual(self.state(now="08:11"), "NOT_IN")
        self.assertEqual(self.state(now="23:00"), "NOT_IN")
        with clock.frozen(MON):
            ops.adjust(self.company, self.emp, MON, new_status="ABSENT", reason="Did not come, confirmed by phone")
        self.assertEqual(self.state(), "ABSENT")

    def test_late_shows_before_the_day_ends(self):
        punch(self.emp, "2027-03-08 08:30", "IN")
        out = self.board()
        (r,) = out["rows"]
        self.assertEqual((r["state"], r["late"], r["inTime"], r["outTime"]), ("IN", 20, "08:30", None))
        self.assertEqual((out["counts"]["IN"], out["counts"]["LATE"]), (1, 1))
        punch(self.emp, "2027-03-08 13:00", "OUT")
        (r,) = self.board(now="13:30")["rows"]
        self.assertEqual((r["state"], r["late"], r["outTime"]), ("IN", 20, "13:00"))

    def test_a_day_off_expects_nobody(self):
        with clock.frozen(FRI), mock.patch.object(timezone, "now", return_value=at("2027-03-12 11:00")):
            self.assertEqual(today.day(self.company, self.site, FRI)["rows"][0]["state"], "OFF")
            punch(self.emp, "2027-03-12 10:00", "IN")
            (r,) = today.day(self.company, self.site, FRI)["rows"]
            self.assertEqual((r["state"], r["late"]), ("IN", 0))

    def test_a_past_day(self):
        self.assertEqual(self.state(date(2027, 3, 7)), "NOT_IN")
        punch(self.emp, "2027-03-07 08:00", "IN")
        self.assertEqual(self.state(date(2027, 3, 7)), "MISSING")  # never left
        worked_day(self.emp, "2027-03-04")
        self.assertEqual(self.state(date(2027, 3, 4)), "IN")
        self.assertEqual(self.state(date(2027, 3, 9)), "DUE")  # tomorrow

    def test_no_shift_and_search(self):
        self.person(2, shift=False)
        self.assertEqual([r["state"] for r in self.board(now="07:30")["rows"]], ["DUE", "NO_SHIFT"])
        self.assertEqual([r["code"] for r in self.board(q="person 2")["rows"]], ["EMP-0002"])

    def test_the_api(self):
        admin = make_user(self.company, "day-admin@test.com")
        make_company_admin(admin, self.company)
        api = self.client_for(admin)
        r = api.get("/api/v1/we/attendance/today?date=2027-03-04")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()["date"], len(r.json()["rows"]), r.json()["can"]["write"]), ("2027-03-04", 1, True))
        self.assertEqual(api.get("/api/v1/we/attendance/today?date=x").status_code, 400)
        self.assertEqual(api.get("/api/v1/we/attendance/today?date=2031-01-01").status_code, 409)  # no calendar
