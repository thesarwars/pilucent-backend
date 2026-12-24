"""Live attendance devices: the Hikvision adapter, the webhook, and a live
punch's path into the register. Event values are those a DS-K1T8005EFWX-B
(V3.25.0) reports."""

import json
from datetime import date
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from employeeio.services.sites import default_site
from employeeio.test_support import ApiMixin, make_company, make_company_admin, make_employee, make_user, seed_rules
from timekeepingio.models import AttendancePeriod, Punch, PunchQuarantine, PunchVoid
from timekeepingio.services.base import ensure_period
from timekeepingio.test_support import assign, at, day_shift, night_shift, punch

from .models import AttendanceDevice, IntakeAudit, IntakePunch
from .services import devices, ops
from .services.adapters import Unreadable, hikvision

API = "/api/v1/we/attendance-intake/devices"
GATE = {"name": "Main gate", "brand": "HIKVISION", "model": "DS-K1T8005EFWX-B", "serialNumber": "fx0193-kq802"}


def event(when="2027-03-08T08:00:00+06:00", who="1", sub=0x26, serial=10, **acs):
    body = {"ipAddress": "192.168.0.105", "dateTime": when, "eventType": "AccessControllerEvent",
            "AccessControllerEvent": {"deviceName": "Access Controller", "majorEventType": 5, "subEventType": sub,
                                      "employeeNoString": who, "serialNo": serial,
                                      "currentVerifyMode": "cardOrFpOrPw", **acs}}
    if who is None:
        del body["AccessControllerEvent"]["employeeNoString"]
    return body


class HikvisionAdapterTests(TestCase):
    def read(self, body):
        return hikvision.punches(body if isinstance(body, bytes) else json.dumps(body).encode())

    def test_a_fingerprint_is_a_punch(self):
        (p,) = self.read(event())
        self.assertEqual((p.device_user_id, p.punched_at, p.direction, p.event_no),
                         ("1", at("2027-03-08 08:00"), None, 10))

    def test_multipart_with_a_photo(self):
        body = (b'--MIME_boundary\r\nContent-Disposition: form-data; name="event_log"\r\n'
                b"Content-Type: application/json\r\n\r\n" + json.dumps(event()).encode()
                + b"\r\n--MIME_boundary\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8{\x00\xff}\r\n--MIME_boundary--")
        self.assertEqual(len(self.read(body)), 1)

    def test_doors_failures_and_heartbeats_are_not_punches(self):
        for e in (event(who=None, sub=21), event(who=None, sub=22), event(sub=0x27), event(sub=0x4C),
                  {"eventType": "heartBeat", "dateTime": "2027-03-08T08:00:00+06:00"}):
            self.assertEqual(self.read(e), [])
        self.assertEqual(self.read(b"<EventNotificationAlert><eventType>heartBeat</eventType>"
                                   b"</EventNotificationAlert>"), [])

    def test_the_device_status_gives_the_direction(self):
        for status, want in (("checkIn", "IN"), ("checkOut", "OUT"), ("undefined", None)):
            self.assertEqual(self.read(event(attendanceStatus=status))[0].direction, want)

    def test_anything_else_is_unreadable(self):
        for body in (b"", b"hello", b'{"a": 1}', json.dumps(event(when="yesterday")).encode()):
            with self.assertRaises(Unreadable):
                self.read(body)


@override_settings(PUBLIC_API_URL="http://192.168.0.104:8000")
class LiveDeviceTests(ApiMixin, TestCase):
    def setUp(self):
        super().setUp()
        seed_rules()
        self.company = make_company("Live Co")
        self.admin = make_user(self.company, "live-admin@test.com")
        make_company_admin(self.admin, self.company)
        self.api = self.client_for(self.admin)
        self.emp = make_employee(self.company, "EMP-0001", "Rahima")
        assign(self.emp, day_shift(self.company))
        patcher = mock.patch.object(timezone, "now", return_value=at("2027-03-09 12:00"))
        patcher.start()
        self.addCleanup(patcher.stop)
        r = self.api.post(API, GATE, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.url = r.json()["address"]["path"]
        self.address = r.json()["address"]
        self.device = AttendanceDevice.objects.get()

    def send(self, *args, **kw):
        return self.client.post(self.url, json.dumps(event(*args, **kw)), content_type="application/json")

    def results(self, *args, **kw):
        r = self.send(*args, **kw)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()["results"]

    def map(self, employee=None, who="1"):
        return ops.create_mapping(self.company, device_label="Main gate", device_user_id=who,
                                  employee=employee or self.emp, effective_from=date(2027, 1, 1))

    def test_the_address_fits_the_device_and_is_not_kept(self):
        self.assertEqual((self.address["protocol"], self.address["host"], self.address["port"]),
                         ("HTTP", "192.168.0.104", 8000))
        self.assertLessEqual(len(self.url), 128)  # the terminal's URL field
        token = self.url.split("/")[-2]
        self.assertNotIn(token, json.dumps(self.api.get(API).json()))
        self.assertNotEqual(self.device.token_hash, token)

    def test_first_in_later_out(self):
        self.map()
        self.assertEqual(self.results(serial=1), ["IMPORTED"])
        self.assertEqual(self.results("2027-03-08T13:00:00+06:00", serial=2), ["IMPORTED"])
        self.assertEqual(self.results("2027-03-08T17:00:00+06:00", serial=3), ["IMPORTED"])
        self.assertEqual(list(Punch.objects.order_by("punched_at").values_list("direction", "source")),
                         [("IN", "DEVICE"), ("OUT", "DEVICE"), ("OUT", "DEVICE")])

    def test_a_night_shift_leaves_the_next_morning(self):
        guard = make_employee(self.company, "EMP-0002", "Karim")
        assign(guard, night_shift(self.company))
        self.map(guard, "2")
        self.results("2027-03-07T22:00:00+06:00", who="2")
        self.results("2027-03-08T06:00:00+06:00", who="2")
        self.assertEqual(list(Punch.objects.order_by("punched_at").values_list("direction", "business_date")),
                         [("IN", date(2027, 3, 7)), ("OUT", date(2027, 3, 7))])

    def test_a_second_touch_is_not_leaving(self):
        self.map()
        self.results()
        self.assertEqual(self.results("2027-03-08T08:00:15+06:00"), ["SKIPPED"])
        self.assertEqual(Punch.objects.count(), 1)
        self.assertIn("Repeat", IntakePunch.objects.get(state="SKIPPED").skip_reason)

    def test_a_resent_event_counts_once(self):
        self.map()
        self.results()
        self.assertEqual(self.results(), ["DUPLICATE"])
        self.assertEqual((IntakePunch.objects.count(), Punch.objects.count()), (1, 1))

    def test_an_unmapped_id_is_held_then_attached_in_order(self):
        self.assertEqual(self.results(), ["HELD"])
        self.assertEqual(self.results("2027-03-08T17:00:00+06:00"), ["HELD"])
        (row,) = ops.unmapped(self.company)
        self.assertEqual((row["deviceUserId"], row["punches"], row["batches"]), ("1", 2, ["Live"]))
        _, out = self.map()
        self.assertEqual(out["relinked"], 2)
        self.assertEqual(list(Punch.objects.order_by("punched_at").values_list("direction", flat=True)), ["IN", "OUT"])

    def test_a_locked_month_is_not_written(self):
        self.map()
        period = ensure_period(self.company, default_site(self.company), date(2027, 3, 1))
        AttendancePeriod.objects.filter(pk=period.pk).update(status="LOCKED")
        self.assertEqual(self.results(), ["SKIPPED"])
        self.assertEqual(Punch.objects.count(), 0)
        self.assertEqual(PunchQuarantine.objects.get().reason, "PERIOD_LOCKED")

    def test_a_fast_clock_is_caught(self):
        self.map()
        self.assertEqual(self.results("2027-03-10T08:00:00+06:00"), ["SKIPPED"])
        self.assertEqual(PunchQuarantine.objects.get().reason, "FUTURE_DATED")

    def test_wrong_switched_off_and_replaced_addresses(self):
        good = self.url
        self.url = devices.PATH.format("nope")
        self.assertEqual(self.send().status_code, 404)
        self.url = good
        one = f"{API}/{self.device.uid}"
        self.assertEqual(self.api.patch(one, {"isActive": False}, format="json").status_code, 200)
        self.assertEqual(self.send().status_code, 404)
        self.api.patch(one, {"isActive": True}, format="json")
        new = self.api.post(f"{one}/token").json()["address"]["path"]
        self.assertEqual(self.send().status_code, 404)
        self.url = new
        self.assertEqual(self.send().status_code, 200)

    def test_heartbeat_marks_it_seen_and_garbage_is_refused(self):
        self.assertIsNone(self.device.last_seen_at)
        self.assertEqual(self.client.post(self.url, '{"eventType": "heartBeat"}',
                                          content_type="application/json").json(), {"results": []})
        self.device.refresh_from_db()
        self.assertIsNotNone(self.device.last_seen_at)
        self.assertIsNone(self.device.last_punch_at)
        self.assertEqual(self.client.post(self.url, "x", content_type="text/plain").status_code, 400)
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_tenancy_and_permission(self):
        other = make_company("Other Co")
        outsider = make_user(other, "outsider@test.com")
        make_company_admin(outsider, other)
        api = self.client_for(outsider)
        self.assertEqual(api.get(API).json()["devices"], [])
        self.assertEqual(api.post(f"{API}/{self.device.uid}/token").status_code, 404)
        plain = self.client_for(make_user(self.company, "plain@test.com"))
        self.assertEqual(plain.post(API, {"name": "X", "brand": "HIKVISION"}, format="json").status_code, 403)

    def test_bad_devices_are_refused(self):
        self.assertEqual(self.api.post(API, {**GATE, "serialNumber": "OTHER-1"}, format="json").status_code, 409)
        self.assertEqual(self.api.post(API, {**GATE, "name": "Gate 2"}, format="json").status_code, 400)  # same serial
        self.assertEqual(self.api.post(API, {"name": "", "brand": "ACME"}, format="json").status_code, 400)

    def test_editing_changes_the_details_and_not_the_name(self):
        one = f"{API}/{self.device.uid}"
        r = self.api.patch(one, {**GATE, "name": "Renamed", "model": "DS-K1T341", "records": "IN"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()["name"], r.json()["model"], r.json()["records"], r.json()["serialNumber"]),
                         ("Main gate", "DS-K1T341", "IN", "FX0193-KQ802"))
        audit = IntakeAudit.objects.filter(action="DEVICE_CHANGED").get()
        self.assertEqual(audit.before_json["model_name"], "DS-K1T8005EFWX-B")
        self.assertEqual(self.send().status_code, 200)  # the address still works
        self.assertEqual(self.api.patch(one, {**GATE, "records": "MAYBE"}, format="json").status_code, 400)
        self.assertEqual(self.api.patch(one, {**GATE, "serialNumber": "x"}, format="json").status_code, 400)

    def test_a_device_at_an_exit_records_only_out(self):
        self.map()
        AttendanceDevice.objects.update(records="OUT")
        self.assertEqual(self.results("2027-03-08T17:00:00+06:00"), ["IMPORTED"])
        self.assertEqual(Punch.objects.get().direction, "OUT")

    def test_the_clock_is_read_from_any_event(self):
        for when, want in (("2027-03-09T12:07:00+06:00", 420), ("2027-03-09T11:00:00+06:00", -3600),
                           ("1970-01-01T00:00:00+06:00", -devices.YEAR)):
            self.send(when, who=None, sub=21)
            self.device.refresh_from_db()
            self.assertEqual(self.device.clock_offset_seconds, want)

    def test_the_list_counts_today_and_held(self):
        self.results("2027-03-09T08:00:00+06:00")
        self.results("2027-03-09T08:00:20+06:00")  # a repeat counts nowhere
        self.results("2027-03-08T08:00:00+06:00")
        body = self.api.get(API).json()
        (d,) = body["devices"]
        self.assertEqual((d["punchesToday"], d["punchesHeld"], d["idsHeld"]), (1, 2, 1))
        self.assertEqual((body["setup"]["host"], body["setup"]["path"]), ("192.168.0.104", None))

    def log(self, day="2027-03-08", **params):
        r = self.api.get("/api/v1/we/attendance-intake/punches", {"date": day, **params})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_the_log_says_how_each_punch_counted(self):
        self.map()
        for t in ("08:00:00", "08:00:30", "13:00:00", "17:00:00"):
            self.results(f"2027-03-08T{t}+06:00")
        self.results("2027-03-08T09:00:00+06:00", who="77")
        out = self.log()
        self.assertEqual([(r["at"][11:19], r["state"]) for r in out["rows"]],
                         [("17:00:00", "LAST_OUT"), ("13:00:00", "BETWEEN"), ("09:00:00", "HELD"),
                          ("08:00:30", "SKIPPED"), ("08:00:00", "FIRST_IN")])
        self.assertEqual((out["counts"]["all"], out["counts"]["counted"], out["counts"]["HELD"]), (5, 3, 1))
        self.assertEqual([r["deviceUserId"] for r in self.log(state="HELD")["rows"]], ["77"])
        self.assertEqual(self.log(q="rahima")["count"], 4)
        self.assertEqual(self.log("2027-03-07")["count"], 0)
        self.assertEqual(self.log("")["count"], 5)  # the frozen today

    def test_the_log_has_hand_and_voided_punches_and_keeps_to_its_company(self):
        by_hand = punch(self.emp, "2027-03-08 08:00", "IN")
        gone = punch(self.emp, "2027-03-08 07:00", "IN")
        PunchVoid.objects.create(company=self.company, punch=gone, reason="Entered twice", source_ref="TEST")
        other = make_company("Elsewhere")
        punch(make_employee(other, "EMP-0009", "Stranger"), "2027-03-08 08:00", "IN")
        rows = self.log()["rows"]
        self.assertEqual([(r["uid"], r["state"], r["source"], r["note"]) for r in rows],
                         [(str(by_hand.uid), "FIRST_IN", "MANUAL", None), (str(gone.uid), "VOID", "MANUAL", "Entered twice")])
        self.assertEqual(self.log(source="DEVICE")["count"], 0)
