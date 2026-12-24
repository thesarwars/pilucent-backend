"""The counter end to end: a bill posts like any invoice, and every journal it
writes balances -- summed off the connectors, since the poster only logs an
imbalance."""

from datetime import date
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase

from companyio.models import Company
from customerio.models import Customer
from employeeio.test_support import ApiMixin, make_company_admin, make_user
from journalio.models import JournalEntry
from salesio.models import Sale, SalePaymentReceive
from stockio.models import StockMovement

from .models import PosParkedBill, PosSale, PosScanner, PosStyleSize
from .services import counter as pos
from .services import demo


class CounterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("create_chart_of_account_category", verbosity=0)

    def setUp(self):
        self.company = Company.objects.create(name="Rahim Shoes", kind="ECOMMERCE")
        self.counter = pos.ensure_counter(self.company)
        demo.seed(self.company)
        self.oxford = PosStyleSize.objects.get(company=self.company, barcode="APX-MF-1201-42")
        self.sandal = PosStyleSize.objects.get(company=self.company, barcode="BAT-WS-4320-38")
        self.farhana = Customer.objects.create(company=self.company, first_name="Farhana", display_name="Farhana Akter")

    def bill(self, **kw):
        args = dict(lines=[{"size": str(self.oxford.uid), "qty": 1}, {"size": str(self.sandal.uid), "qty": 2}],
                    discount={"kind": "p", "value": 0}, tenders={"cash": 6270})
        args.update(kw)
        return pos.checkout(self.counter, **args)

    def assertBalanced(self, entry):
        rows = list(entry.journalentryconnector_set.all())
        debit = sum(Decimal(r.debit or 0) for r in rows)
        credit = sum(Decimal(r.credit or 0) for r in rows)
        self.assertEqual(debit, credit, f"{entry.kind}: debit {debit} credit {credit}: " + "; ".join(
            f"{r.account.title} {r.debit}/{r.credit}" for r in rows))

    def entries(self, sale):
        out = list(JournalEntry.objects.filter(sale=sale))
        for p in SalePaymentReceive.objects.filter(salepaymentreceiveitem__sale=sale):
            out += list(JournalEntry.objects.filter(sale_payment_receive=p))
        return out

    def test_the_design_bill(self):
        """Oxford 42 and two sandals, 3,490 + 2 x 1,390 = 6,270, VAT 7.5% inside."""
        before = self.oxford.product.quantity
        r = self.bill()
        self.assertEqual((r["total"], r["vat"], r["change"], r["due"]), ("6270", "437.44", "0", "0"))
        sale = Sale.objects.get(invoice_id=r["invoice"])
        self.assertEqual(sale.status, "PAID")
        entries = self.entries(sale)
        self.assertEqual(len(entries), 2)  # the invoice, and the cash received
        for e in entries:
            self.assertBalanced(e)
        self.oxford.product.refresh_from_db()
        self.assertEqual(self.oxford.product.quantity, before - 1)
        self.assertEqual(StockMovement.objects.filter(sale_item__sale=sale, movement_type="SALE").count(), 2)

    def test_a_split_payment_with_change(self):
        r = self.bill(discount={"kind": "p", "value": 10}, tenders={"bkash": 3000, "cash": 3000})
        # 6,270 less 627 = 5,643: bKash 3,000, cash 2,643 applied, 357 back.
        self.assertEqual((r["total"], r["discount"], r["change"]), ("5643", "627", "357"))
        sale = Sale.objects.get(invoice_id=r["invoice"])
        paid = {p.payment_method.title: p.total for p in SalePaymentReceive.objects.filter(
            salepaymentreceiveitem__sale=sale)}
        self.assertEqual(paid, {"bKash": Decimal("3000.000"), "Cash": Decimal("2643.000")})
        for e in self.entries(sale):
            self.assertBalanced(e)

    def test_due_needs_a_customer_and_stays_on_the_invoice(self):
        with self.assertRaises(pos.PosRefused):
            self.bill(tenders={"cash": 2000, "due": 4270})
        r = self.bill(tenders={"cash": 2000, "due": 4270}, customer=self.farhana)
        sale = Sale.objects.get(invoice_id=r["invoice"])
        self.assertEqual((sale.status, sale.due_total), ("OPEN", Decimal("4270.000")))
        self.assertEqual(pos.customers(self.counter)[0]["due"], "4270")
        for e in self.entries(sale):
            self.assertBalanced(e)

    def test_what_is_refused(self):
        with self.assertRaises(pos.PosRefused):  # short
            self.bill(tenders={"cash": 6000})
        with self.assertRaises(pos.PosRefused):  # change only from cash
            self.bill(tenders={"card": 7000})
        with self.assertRaises(pos.PosRefused) as caught:  # more than is on the shelf
            self.bill(lines=[{"size": str(self.oxford.uid), "qty": 99}], tenders={"cash": 999999})
        self.assertEqual(caught.exception.status, 409)
        self.assertFalse(Sale.objects.exists())

    def test_a_scan(self):
        self.assertEqual(pos.find_code(self.company, " apx-mf-1201-42 ")["size"]["uid"], str(self.oxford.uid))
        self.assertEqual(pos.find_code(self.company, "APX-MF-1201"), {"kind": "style", "style": "APX-MF-1201"})
        self.assertIsNone(pos.find_code(self.company, "NOPE"))

    def test_parking_and_resuming(self):
        bill = pos.park(self.counter, lines=[{"size": str(self.oxford.uid), "qty": 1}], discount={"kind": "p", "value": 5})
        self.bill(lines=bill.lines, discount=bill.discount, tenders={"cash": 3316}, parked=bill.uid)
        self.assertFalse(PosParkedBill.objects.exists())
        self.assertEqual(PosSale.objects.get().number, 1)

    def test_a_box_barcode(self):
        pos.set_barcode(self.company, self.oxford.uid, "8941100500016")
        self.assertEqual(pos.find_code(self.company, "8941100500016")["size"]["uid"], str(self.oxford.uid))
        with self.assertRaises(pos.PosRefused) as clash:
            pos.set_barcode(self.company, self.sandal.uid, "8941100500016")
        self.assertEqual(clash.exception.status, 409)
        self.assertEqual(pos.set_barcode(self.company, self.oxford.uid, "")["barcode"], "APX-MF-1201-42")

    def test_demo_is_idempotent_and_costed(self):
        self.assertEqual(demo.seed(self.company), 0)
        sizes = PosStyleSize.objects.filter(company=self.company, style__dept="S")
        self.assertEqual(sum(z.product.quantity for z in sizes), 759)
        for e in JournalEntry.objects.filter(kind="PRODUCT_PRURCHASE")[:5]:
            self.assertBalanced(e)


class GoodsTests(CounterTests):
    """Clothing, cosmetics, loose groceries by weight, and packed goods."""

    def sell(self, lines, cash):
        return pos.checkout(self.counter, lines=lines, discount={"kind": "p", "value": 0}, tenders={"cash": cash})

    def test_a_weight_label_names_the_loose_item_and_its_grams(self):
        code = pos.weight_code("00101", 2000)
        self.assertEqual(code, "2100101020001")
        hit = pos.find_code(self.company, code)
        self.assertEqual((hit["style"], hit["grams"]), ("PLU-00101", 2000))
        self.assertIsNone(pos.find_code(self.company, code[:-1] + "9"))  # a wrong check digit is not a label

    def test_loose_goods_sell_by_the_gram_and_the_books_balance(self):
        rice = PosStyleSize.objects.get(company=self.company, style__plu="00101")
        dal = PosStyleSize.objects.get(company=self.company, style__plu="00102")
        before = rice.product.quantity
        # 2 x 2 kg rice at 72 = 288; 500 g dal at 135 = 67.50: 355.50, taken as 355
        r = self.sell([{"size": str(rice.uid), "qty": 2, "grams": 2000}, {"size": str(dal.uid), "qty": 1, "grams": 500}],
                      355)
        self.assertEqual((r["gross"], r["total"], r["discount"]), ("355.50", "355.00", "0.50"))
        self.assertEqual([x["size"] for x in r["lines"]], ["2 kg", "500 g"])
        rice.product.refresh_from_db()
        self.assertEqual(before - rice.product.quantity, 4000)
        sale = Sale.objects.get(invoice_id=r["invoice"])
        for e in self.entries(sale):
            self.assertBalanced(e)
        with self.assertRaises(pos.PosRefused):  # loose goods need the grams
            self.sell([{"size": str(rice.uid), "qty": 1}], 100)

    def test_a_case_sells_at_its_own_price(self):
        case = PosStyleSize.objects.get(company=self.company, product__sku="SOD-250-X24")
        can = PosStyleSize.objects.get(company=self.company, product__sku="SOD-250")
        r = self.sell([{"size": str(case.uid), "qty": 1}, {"size": str(can.uid), "qty": 2}], 850)
        self.assertEqual(r["total"], "850")
        self.assertEqual(pos.find_code(self.company, can.barcode)["size"]["sku"], "SOD-250")  # the maker's EAN

    def test_clothing_and_cosmetics_details_reach_the_catalog(self):
        styles = {x["code"]: x for x in pos.catalog(self.company)}
        kurti = styles["KRT-2201"]
        self.assertEqual((kurti["dept"], len(kurti["sizes"])), ("C", 15))
        self.assertEqual({z["colour"] for z in kurti["sizes"]}, {"Maroon", "Teal", "Mustard"})
        self.assertEqual(styles["LIP-310"]["sizes"][0]["bestBefore"], "2028-08-01")
        self.assertEqual(styles["PLU-00101"]["weights"][0], {"g": 1000, "ready": 14})


class CounterApiTests(ApiMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("create_chart_of_account_category", verbosity=0)

    def setUp(self):
        super().setUp()
        self.company = Company.objects.create(name="Rahim Shoes", kind="ECOMMERCE")
        pos.ensure_counter(self.company)
        demo.seed(self.company)
        user = make_user(self.company, "cashier@test.com")
        make_company_admin(user, self.company)
        self.api = self.client_for(user)

    def test_scan_then_sell(self):
        got = self.api.get("/api/v1/we/pos").json()
        self.assertEqual((len(got["styles"]), got["can"]["sell"]), (28, True))  # 18 shoe styles, 10 other goods
        hit = self.api.get("/api/v1/we/pos/scan", {"code": "APX-MF-1201-42"}).json()
        self.assertEqual(hit["kind"], "size")
        self.assertEqual(self.api.get("/api/v1/we/pos/scan", {"code": "XYZ"}).status_code, 404)
        r = self.api.post("/api/v1/we/pos/checkout", {
            "lines": [{"size": hit["size"]["uid"], "qty": 1}], "discount": {"kind": "t", "value": 90},
            "tenders": {"cash": 3500}}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.json()["total"], r.json()["change"]), ("3400", "100"))
        short = self.api.post("/api/v1/we/pos/checkout", {
            "lines": [{"size": hit["size"]["uid"], "qty": 1}], "tenders": {"cash": 10}}, format="json")
        self.assertEqual(short.status_code, 400)
        self.assertIn("Still to pay", short.json()["errors"][0]["messages"][0])
        self.assertEqual(len(self.api.get("/api/v1/we/pos/sales").json()["sales"]), 1)


class ScannerTests(ApiMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("create_chart_of_account_category", verbosity=0)

    def setUp(self):
        super().setUp()
        self.company = Company.objects.create(name="Rahim Shoes", kind="ECOMMERCE")
        pos.ensure_counter(self.company)
        demo.seed(self.company)
        user = make_user(self.company, "owner@test.com")
        make_company_admin(user, self.company)
        self.api = self.client_for(user)

    def test_add_scan_and_see_it_live(self):
        r = self.api.post("/api/v1/we/pos/scanners", {"name": "Till 1 scanner", "brand": "Netum", "model": "C750",
                                                      "readsQr": True}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        uid = r.json()["uid"]
        self.assertEqual(r.json()["status"], "NEVER")
        seen = self.api.post(f"/api/v1/we/pos/scanners/{uid}/seen", {"code": "APX-MF-1201-42"}, format="json").json()
        self.assertEqual((seen["status"], seen["lastMatched"], seen["scansToday"]), ("LIVE", True, 1))
        seen = self.api.post(f"/api/v1/we/pos/scanners/{uid}/seen", {"code": "NOT-A-SHOE"}, format="json").json()
        self.assertEqual((seen["lastMatched"], seen["scansToday"], seen["totalScans"]), (False, 2, 2))

    def test_settings_are_checked(self):
        r = self.api.post("/api/v1/we/pos/scanners", {"name": "", "keyGapMs": 5}, format="json")
        self.assertEqual(r.status_code, 400)
        fields = {e["field"] for e in r.json()["errors"]}
        self.assertTrue({"name", "key_gap_ms"} <= fields or {"name", "keyGapMs"} <= fields, fields)

    def test_switched_off_and_status_ages(self):
        from datetime import timedelta

        from django.utils import timezone

        from .services import scanners
        uid = self.api.post("/api/v1/we/pos/scanners", {"name": "Spare"}, format="json").json()["uid"]
        self.api.patch(f"/api/v1/we/pos/scanners/{uid}", {"isActive": False}, format="json")
        r = self.api.post(f"/api/v1/we/pos/scanners/{uid}/seen", {"code": "X"}, format="json")
        self.assertEqual(r.status_code, 409)
        s = PosScanner.objects.get(uid=uid)
        s.is_active, s.last_seen_at = True, timezone.now() - timedelta(hours=2)
        self.assertEqual(scanners.status(s), "IDLE")
        s.last_seen_at = timezone.now() - timedelta(days=2)
        self.assertEqual(scanners.status(s), "STALE")


class SerialScannerTests(ScannerTests):
    def test_a_serial_scanner_reports_plugged_and_unplugged(self):
        from datetime import timedelta

        from django.utils import timezone

        from .services import scanners
        uid = self.api.post("/api/v1/we/pos/scanners", {"name": "Sunlux", "model": "RH10S"}, format="json").json()["uid"]
        url = f"/api/v1/we/pos/scanners/{uid}/presence"
        r = self.api.post(url, {"pluggedIn": True, "usbVendorId": 0xE851, "usbProductId": 0x1002}, format="json").json()
        self.assertEqual((r["status"], r["mode"], r["usbVendorId"], r["usbProductId"]),
                         ("CONNECTED", "SERIAL", 59473, 4098))
        self.assertEqual(self.api.post(url, {"pluggedIn": False}, format="json").json()["status"], "UNPLUGGED")
        s = PosScanner.objects.get(uid=uid)
        s.plugged_at = timezone.now() - timedelta(minutes=2)
        self.assertEqual(scanners.status(s), "UNKNOWN")
        self.assertEqual(self.api.post(url, {"pluggedIn": True, "usbVendorId": "x"}, format="json").status_code, 400)


class ProductSyncTests(CounterTests):
    """A product made in Products & services sells at the counter."""

    def product(self, **kw):
        from productio.models import Product
        from common.django_rest.helpers.chart_of_account_helpers import get_chart_of_account

        acc = get_chart_of_account(["Inventory Asset", "Sales of Product Income", "Cost of Goods Sold (COGS)"],
                                   self.company)
        values = dict(company=self.company, title="Jergens Lotion", sku="1910021938", quantity=20, date=date.today(),
                      sale_price=Decimal("650"), kind="PRODUCT", status="ACTIVE", is_inventory=True,
                      asset_account=acc["Inventory Asset"], income_account=acc["Sales of Product Income"],
                      cogs_account=acc["Cost of Goods Sold (COGS)"])
        values.update(kw)
        return Product.objects.create(**values)

    def test_a_new_product_shows_scans_and_sells(self):
        p = self.product()
        styles = {s["code"]: s for s in pos.catalog(self.company)}
        self.assertIn("1910021938", styles)
        s = styles["1910021938"]
        self.assertEqual((s["dept"], s["price"], s["stock"], s["sizes"][0]["size"]), ("O", "650", 20, "Each"))
        hit = pos.find_code(self.company, "1910021938")
        self.assertEqual(hit["kind"], "size")
        r = pos.checkout(self.counter, lines=[{"size": hit["size"]["uid"], "qty": 2}],
                         discount={"kind": "p", "value": 0}, tenders={"cash": 1300})
        self.assertEqual(r["total"], "1300")
        p.refresh_from_db()
        self.assertEqual(p.quantity, 18)

    def test_the_counter_follows_the_product(self):
        p = self.product()
        pos.catalog(self.company)
        p.title, p.sale_price = "Jergens Shea Butter", Decimal("700")
        p.save()
        s = next(x for x in pos.catalog(self.company) if x["code"] == "1910021938")
        self.assertEqual((s["name"], s["price"]), ("Jergens Shea Butter", "700"))
        p.status = "REMOVED"
        p.save()
        self.assertFalse(any(x["code"] == "1910021938" for x in pos.catalog(self.company)))

    def test_services_and_counter_goods_are_left_alone(self):
        self.product(sku="SRV-1", kind="SERVICE", is_inventory=False)
        before = len(pos.catalog(self.company))
        self.assertEqual(len(pos.catalog(self.company)), before)
        self.assertFalse(any(x["code"] == "SRV-1" for x in pos.catalog(self.company)))
