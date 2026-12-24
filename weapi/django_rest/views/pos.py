"""The sales counter API, mounted at /api/v1/we/pos.

Reading needs the sales feature. Selling needs `salesio.add_sale`, the same
right the invoice screen asks for. Everything is resolved with `company=`.
"""

from rest_framework import status
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response
from rest_framework.views import APIView

from common.django_rest.permissions.company_subscription import HaveSubscription
from customerio.models import Customer
from employeeio.services.salary_access import has_company_permission
from posio.models import PosParkedBill, PosSale, PosScanner
from posio.services import counter as pos
from posio.services import scanners
from posio.services.counter import PosRefused

from ..serializers.bd_employees import ui_errors


class PosView(APIView):
    permission_classes = [HaveSubscription]
    required_feature = "is_sales"

    def company(self):
        return self.request.user.get_active_company()

    def counter(self):
        uid = self.request.query_params.get("counter")
        if not uid and self.request.method != "GET":
            uid = self.request.data.get("counter")
        return pos.counter_of(self.company(), uid or None)

    def may_sell(self):
        return has_company_permission(self.request.user, self.company(), "add_sale", "salesio")

    def refuse_unless_seller(self):
        if not self.may_sell():
            raise PosRefused({"permission": ["Your role cannot make sales."]}, status=status.HTTP_403_FORBIDDEN)

    def customer(self, uid):
        if not uid:
            return None
        return get_object_or_404(Customer, uid=uid, company=self.company())

    def handle_exception(self, exc):
        if isinstance(exc, PosRefused):
            return Response(ui_errors(exc.errors), status=exc.status)
        return super().handle_exception(exc)


def counter_out(c):
    return {"uid": str(c.uid), "name": c.name, "shop": c.shop_name, "address": c.address, "bin": c.bin_number,
            "vatRate": str(c.vat_rate), "tenders": ["cash"] + [t for t in ("bkash", "nagad", "card")
                                                               if c.account_for(t)] + ["due"]}


class PosCounterView(PosView):
    def get(self, request):
        c = self.counter()
        return Response({"counter": counter_out(c), "styles": pos.catalog(self.company()),
                         "parked": [pos.parked_out(p) for p in PosParkedBill.objects.filter(counter=c)
                                    .select_related("customer")],
                         "can": {"sell": self.may_sell()}})


class PosScan(PosView):
    def get(self, request):
        found = pos.find_code(self.company(), request.query_params.get("code"))
        if found is None:
            return Response({"errors": [{"field": "code", "messages": ["No size found for that code."]}]},
                            status=status.HTTP_404_NOT_FOUND)
        return Response(found)


class PosCustomers(PosView):
    def get(self, request):
        return Response({"customers": pos.customers(self.counter(), request.query_params.get("q", ""))})

    def post(self, request):
        """A new customer from the counter: a name and a phone is enough."""
        self.refuse_unless_seller()
        name = (request.data.get("name") or "").strip()
        if not name:
            raise PosRefused({"name": ["A customer needs a name."]})
        c = Customer.objects.create(company=self.company(), first_name=name[:50], display_name=name[:50],
                                    telephone_number=(request.data.get("phone") or "").strip()[:20] or None)
        return Response({"uid": str(c.uid), "name": name, "phone": c.telephone_number, "due": "0"},
                        status=status.HTTP_201_CREATED)


class PosCheckout(PosView):
    def post(self, request):
        self.refuse_unless_seller()
        d = request.data
        body = pos.checkout(self.counter(), lines=d.get("lines"), discount=d.get("discount"),
                            tenders=d.get("tenders"), customer=self.customer(d.get("customer")), user=request.user,
                            parked=d.get("parked") or None)
        return Response(body, status=status.HTTP_201_CREATED)


class PosSales(PosView):
    def get(self, request):
        qs = PosSale.objects.filter(counter=self.counter()).select_related("sale__customer", "counter")[:30]
        return Response({"sales": [pos.receipt(p) for p in qs]})


class PosParked(PosView):
    def post(self, request):
        self.refuse_unless_seller()
        d = request.data
        p = pos.park(self.counter(), lines=d.get("lines"), discount=d.get("discount"),
                     customer=self.customer(d.get("customer")), user=request.user)
        return Response(pos.parked_out(p), status=status.HTTP_201_CREATED)


class PosParkedOne(PosView):
    def delete(self, request, uid):
        self.refuse_unless_seller()
        get_object_or_404(PosParkedBill, uid=uid, company=self.company()).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PosSizeOne(PosView):
    def patch(self, request, uid):
        self.refuse_unless_seller()
        return Response(pos.set_barcode(self.company(), uid, request.data.get("barcode")))


class PosScanners(PosView):
    def get(self, request):
        from posio.models import PosCounter
        counters = [{"uid": str(c.uid), "name": c.name} for c in PosCounter.objects.filter(company=self.company(),
                                                                                         is_active=True)]
        return Response({"scanners": scanners.listing(self.company()), "counters": counters,
                         "can": {"manage": self.may_sell()}})

    def post(self, request):
        self.refuse_unless_seller()
        s = scanners.add(self.company(), request.data, user=request.user)
        return Response(scanners.scanner_out(s), status=status.HTTP_201_CREATED)


class PosScannerOne(PosView):
    def scanner(self, uid):
        return get_object_or_404(PosScanner.objects.select_related("counter"), uid=uid, company=self.company())

    def patch(self, request, uid):
        self.refuse_unless_seller()
        return Response(scanners.scanner_out(scanners.edit(self.scanner(uid), request.data)))

    def delete(self, request, uid):
        self.refuse_unless_seller()
        self.scanner(uid).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PosScannerSeen(PosView):
    """A scan at the counter, or a test scan in setup. Any cashier may report one."""

    def post(self, request, uid):
        s = get_object_or_404(PosScanner.objects.select_related("counter"), uid=uid, company=self.company())
        if not s.is_active:
            raise PosRefused({"scanner": ["This scanner is switched off in setup."]}, status=409)
        return Response(scanners.scanner_out(scanners.seen(s, request.data.get("code"))))


class PosScannerPresence(PosView):
    """A till holding a serial scanner: plugged in or out, every minute and on change."""

    def post(self, request, uid):
        s = get_object_or_404(PosScanner.objects.select_related("counter"), uid=uid, company=self.company())
        d = request.data
        return Response(scanners.scanner_out(scanners.presence(s, d.get("pluggedIn"), d.get("usbVendorId"),
                                                               d.get("usbProductId"))))
