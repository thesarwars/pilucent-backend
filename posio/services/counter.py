"""The sales counter: what it sells, a scanned code, and a completed bill.

Money is posted by the accounting engine, never here. A bill becomes an
ordinary invoice (`post_sale_document`: revenue, VAT, discount, cost of sales,
stock) and each tender an ordinary payment received against it
(`post_payment_receive`). Whatever is left on "due" stays on the invoice as the
customer's receivable. So the counter's sales are in the sales list, the
customer's dues, the stock ledger and the books like any other sale.

Prices are VAT-inclusive, as a Bangladesh shop marks them: the VAT is backed
out of the amount paid, after the discount.
"""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Max

from addressio.choices import AddressConnectorKindCoices
from addressio.models import Address, AddressConnector
from common.choices import CurrencyChoices, DiscountKind, TaxKindChoices
from common.django_rest.helpers.chart_of_account_helpers import get_chart_of_account
from common.django_rest.helpers.id_generator import get_unique_id
from currencyio.choices import CurrencyConnectorModelKind
from currencyio.models import Currency, CurrencyConnector
from customerio.models import Customer
from paymentio.choices import PaymentMethodStatusChoices
from paymentio.models import PaymentMethod
from productio.models import Product
from salesio.choices import (
    SaleItemStatusChoices,
    SalePaymentReceiveItemModelKindChoices,
    SalePaymentReceiveItemModelStatusChoices,
    SalePaymentReceiveStatusChoices,
    SaleReceptKindChoices,
    SalesStatusChoices,
)
from salesio.models import Sale, SaleItem, SalePaymentReceive, SalePaymentReceiveItem
from weapi.django_rest.helpers.payment_posting import post_payment_receive
from weapi.django_rest.helpers.sale_posting import post_sale_document

from ..models import (PosCategoryChoices, PosCounter, PosDeptChoices, PosParkedBill, PosSale, PosStyle,
                      PosStyleKindChoices, PosStyleSize, PosTenderChoices)

TENDERS = [t.value for t in PosTenderChoices]
METHOD_TITLE = {"cash": "Cash", "bkash": "bKash", "nagad": "Nagad", "card": "Card"}
ONE = Decimal("1")
CENT = Decimal("0.01")


class PosRefused(Exception):
    def __init__(self, errors, status=400):
        super().__init__(errors)
        self.errors, self.status = errors, status


def money(v):
    try:
        return Decimal(str(v if v not in (None, "") else 0))
    except Exception:
        raise PosRefused({"amount": [f"{v!r} is not an amount."]}) from None


def taka(v):
    """Whole taka: a counter does not give change in paisa."""
    return Decimal(v).quantize(ONE, rounding=ROUND_HALF_UP)


# ------------------------------------------------------------------ setup


def counter_of(company, uid=None):
    qs = PosCounter.objects.filter(company=company, is_active=True)
    found = qs.filter(uid=uid).first() if uid else qs.first()
    if found is None:
        raise PosRefused({"counter": ["No sales counter is set up for this company."]}, status=409)
    return found


def ensure_counter(company, *, name="Counter 1", shop_name="", vat_rate=Decimal("7.5")):
    """The company's first counter, with a walk-in customer and a money
    account for each tender. bKash and Nagad get wallet accounts of their own;
    a card lands in the bank, as the terminal settles there."""
    existing = PosCounter.objects.filter(company=company).first()
    if existing:
        return existing
    from accounts.models import ChartOfAccount

    cash = ChartOfAccount.objects.filter(company=company, title="Cash on Hand").first()
    bank = ChartOfAccount.objects.filter(company=company, title="Checking Account").first()
    if cash is None:
        raise PosRefused({"counter": ["This company's chart has no Cash on Hand account."]}, status=409)

    def wallet(title, code):
        found = ChartOfAccount.objects.filter(company=company, title=title).first()
        if found:
            return found
        like = bank or cash
        return ChartOfAccount.objects.create(
            company=company, title=title, code=code, kind=like.kind, status="ACTIVE",
            account_type=like.account_type, detail_type=like.detail_type, currency=like.currency,
            is_money_account=True)

    walk_in = Customer.objects.create(company=company, first_name="Walk-in", display_name="Walk-in customer")
    return PosCounter.objects.create(
        company=company, name=name, shop_name=shop_name or company.name, vat_rate=vat_rate, walk_in=walk_in,
        cash_account=cash, card_account=bank, bkash_account=wallet("bKash wallet", "1015"),
        nagad_account=wallet("Nagad wallet", "1016"))


# ----------------------------------------------------------------- catalog


LOOSE = PosStyleKindChoices.LOOSE
WEIGHT_PREFIX = "21"  # in-store EAN-13: 21 + PLU (5) + grams (5) + check


def ean_check(digits12):
    return str((10 - sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(digits12)) % 10) % 10)


def weight_code(plu, grams):
    body = WEIGHT_PREFIX + plu.zfill(5) + str(int(grams)).zfill(5)
    return body + ean_check(body)


def read_weight_code(code):
    """(plu, grams) from a weight label's EAN-13, or None."""
    if len(code) != 13 or not code.isdigit() or not code.startswith(WEIGHT_PREFIX):
        return None
    if ean_check(code[:12]) != code[12]:
        return None
    grams = int(code[7:12])
    return (code[2:7], grams) if grams > 0 else None


def item_price(z):
    """A case or multipack has its own price; anything else sells at its style's."""
    return taka(z.product.sale_price if z.pack_count > 1 else z.style.price)


def size_out(z):
    return {"uid": str(z.uid), "size": z.size, "barcode": z.barcode, "sku": z.product.sku,
            "stock": int(z.product.quantity or 0), "colour": z.colour, "swatch": z.swatch, "batch": z.batch,
            "expiresOn": z.expires_on.isoformat() if z.expires_on else None,
            "bestBefore": z.best_before.isoformat() if z.best_before else None, "packCount": z.pack_count,
            "price": str(item_price(z)) if z.pack_count > 1 else None}


def style_out(s, sizes):
    stock = sum(z["stock"] for z in sizes)
    return {"uid": str(s.uid), "code": s.code, "name": s.name, "brand": s.brand, "category": s.category,
            "dept": s.dept, "kind": s.kind, "shortName": s.short_name, "line2": s.line2, "unitNote": s.unit_note,
            "plu": s.plu, "weights": s.weights or [],
            "price": str(s.price.normalize() if s.kind == LOOSE else taka(s.price)),
            "image": s.image_url or None, "stock": stock, "sizes": sizes}


def _picture(product):
    c = product.fileitemconnector_set.select_related("file_item").order_by("id").first()
    f = c and c.file_item.file
    if not f:
        return ""
    url = f.url
    return url if url.startswith("http") else settings.PUBLIC_API_URL.rstrip("/") + url


def sync_products(company):
    """Every active stocked product from Products & services sells at the
    counter: one that has no counter item gets one ("Other", a single size,
    its SKU as the barcode), and those already made follow their product."""
    from productio.choices import ProductKindChoices, ProductStatusChoices

    live = Product.objects.filter(company=company, kind=ProductKindChoices.PRODUCT, status=ProductStatusChoices.ACTIVE,
                                  is_inventory=True)
    for p in live.filter(pos_size__isnull=True):
        code = (p.sku or "").strip() or f"P-{p.pk}"
        if PosStyle.objects.filter(company=company, code=code).exists():
            code = f"{code}-{p.pk}"
        style = PosStyle.objects.create(company=company, code=code, name=p.title[:160], dept=PosDeptChoices.OTHER,
                                        category=PosCategoryChoices.OTHER, price=p.sale_price or 0,
                                        image_url=_picture(p), from_product=True)
        PosStyleSize.objects.create(company=company, style=style, size="Each", product=p, barcode=code)
    for z in (PosStyleSize.objects.filter(company=company, style__from_product=True)
              .select_related("style", "product")):
        s, p = z.style, z.product
        want = {"name": p.title[:160], "price": p.sale_price or 0, "image_url": _picture(p),
                "is_active": p.status == "ACTIVE" and p.is_inventory}
        if any(getattr(s, k) != v for k, v in want.items()):
            for k, v in want.items():
                setattr(s, k, v)
            s.save(update_fields=[*want, "updated_at"])


def catalog(company):
    sync_products(company)
    sizes = {}
    for z in (PosStyleSize.objects.filter(company=company, style__is_active=True)
              .select_related("product").order_by("position")):
        sizes.setdefault(z.style_id, []).append(size_out(z))
    return [style_out(s, sizes.get(s.pk, [])) for s in PosStyle.objects.filter(company=company, is_active=True)]


def find_code(company, code):
    """What a scanned or typed code names: one size, or a whole style.

    A label's barcode names a size. A style code (no size) opens its size
    tray. Matching ignores case and stray spaces, which a keyboard wedge on
    the wrong layout or a shop's hand-typed label both produce."""
    code = (code or "").strip().upper()
    sync_products(company)  # a product added a moment ago scans too
    if not code:
        return None
    weighed = read_weight_code(code)
    if weighed:
        plu, grams = weighed
        z = (PosStyleSize.objects.filter(company=company, style__plu=plu, style__kind=LOOSE)
             .select_related("style", "product").first())
        if z is not None:
            return {"kind": "size", "style": z.style.code, "size": size_out(z), "grams": grams}
    z = (PosStyleSize.objects.filter(company=company, barcode__iexact=code).select_related("style", "product")
         .first())
    if z is None:
        z = PosStyleSize.objects.filter(company=company, product__sku__iexact=code).select_related(
            "style", "product").first()
    if z is not None:
        return {"kind": "size", "style": z.style.code, "size": size_out(z)}
    s = PosStyle.objects.filter(company=company, code__iexact=code, is_active=True).first()
    if s is not None:
        return {"kind": "style", "style": s.code}
    return None


# ------------------------------------------------------------------- bills


@dataclass
class Line:
    """A bill line. A loose line is `qty` packs of `grams` each, priced per kg."""

    size: PosStyleSize
    qty: int
    grams: int = 0

    @property
    def loose(self):
        return bool(self.grams)

    @property
    def price(self):
        """One pack's or one item's price."""
        if self.loose:
            return (self.size.style.price * self.grams / 1000).quantize(CENT, rounding=ROUND_HALF_UP)
        return item_price(self.size)

    @property
    def amount(self):
        return self.price * self.qty

    @property
    def units(self):
        """What leaves the stock: items, or grams."""
        return self.qty * self.grams if self.loose else self.qty

    @property
    def unit_price(self):
        """Per stock unit, as the invoice line carries it: a gram's price for loose goods."""
        return (self.size.style.price / 1000) if self.loose else self.price

    @property
    def label(self):
        z = self.size
        if self.loose:
            return kg(self.grams)
        return f"{z.colour} {z.size}".strip()


def kg(grams):
    return f"{grams / 1000:g} kg" if grams >= 1000 else f"{grams} g"


def read_lines(company, raw, *, lock=False):
    if not isinstance(raw, list) or not raw:
        raise PosRefused({"lines": ["The bill is empty."]})
    wanted = {}
    for r in raw:
        uid, qty, grams = (r or {}).get("size"), (r or {}).get("qty"), (r or {}).get("grams") or 0
        try:
            qty, grams = int(qty), int(grams)
        except (TypeError, ValueError):
            raise PosRefused({"lines": ["Each line needs a whole quantity."]}) from None
        if qty < 1:
            raise PosRefused({"lines": ["A quantity is at least 1."]})
        if not 0 <= grams <= 99999:
            raise PosRefused({"lines": ["A weight is up to 99999 g."]})
        key = (str(uid), grams)
        wanted[key] = wanted.get(key, 0) + qty
    uids = list({u for u, _ in wanted})
    qs = PosStyleSize.objects.filter(company=company, uid__in=uids).select_related("style", "product")
    found = {str(z.uid): z for z in qs}
    if any(u not in found for u in uids):
        raise PosRefused({"lines": ["A line names an item this shop does not sell."]})
    for (u, g) in wanted:
        if (found[u].style.kind == LOOSE) != bool(g):
            raise PosRefused({"lines": [f"{found[u].style.name} is sold "
                                        + ("by weight: give the grams." if not g else "by the piece.")]})
    if lock:  # stock is checked against rows nobody else can sell from meanwhile
        Product.objects.select_for_update().filter(pk__in=[z.product_id for z in found.values()]).count()
        for z in found.values():
            z.product.refresh_from_db(fields=["quantity"])
    return [Line(found[u], q, g) for (u, g), q in wanted.items()]


def quote(counter, lines, discount):
    """The bill's figures. A percentage is of the gross; taka are capped at it."""
    gross = sum((ln.amount for ln in lines), Decimal(0))
    kind, value = (discount or {}).get("kind", "p"), money((discount or {}).get("value", 0))
    if value < 0:
        raise PosRefused({"discount": ["A discount cannot be negative."]})
    if kind == "p":
        if value > 100:
            raise PosRefused({"discount": ["A discount is at most 100%."]})
        off = taka(gross * value / 100)
    else:
        off = min(taka(value), gross)
    # Weighed goods can come to paisa; the counter takes whole taka, rounded down.
    off += (gross - off) - (gross - off).quantize(ONE, rounding="ROUND_FLOOR")
    total = gross - off
    rate = Decimal(counter.vat_rate or 0)
    vat = (total * rate / (100 + rate)).quantize(CENT, rounding=ROUND_HALF_UP) if rate else Decimal(0)
    return {"gross": gross, "discount": off, "total": total, "vat": vat, "rate": rate,
            "items": sum(ln.qty for ln in lines)}  # packs of loose goods count as one each


def settle(total, tenders, *, may_owe):
    """Split what was handed over into what each tender pays, and the change.

    Only cash gives change: a bKash or card payment is keyed to the taka, so
    more than the bill on one of them is a mistake, not a tip."""
    keyed = {}
    for k, v in (tenders or {}).items():
        if k not in TENDERS:
            raise PosRefused({"tenders": [f"{k} is not a way to pay here."]})
        amount = taka(money(v))
        if amount < 0:
            raise PosRefused({"tenders": ["A payment cannot be negative."]})
        if amount:
            keyed[k] = amount
    if keyed.get("due") and not may_owe:
        raise PosRefused({"tenders": ["Pick the customer before putting any of it on due."]})
    paid = sum(keyed.values(), Decimal(0))
    if paid < total:
        raise PosRefused({"tenders": [f"Still to pay: ৳{total - paid:,.0f}."]})
    change = paid - total
    if change > keyed.get("cash", 0):
        raise PosRefused({"tenders": ["Only cash gives change. The other payments come to more than the bill."]})
    applied = dict(keyed)
    if change:
        applied["cash"] -= change
        if not applied["cash"]:
            del applied["cash"]
    return keyed, applied, change


def _currency(company):
    currency, _ = Currency.objects.get_or_create(kind=CurrencyChoices.BDT, exchange_rate=1, company=company)
    return currency


def _method(company, tender):
    m = PaymentMethod.objects.filter(company=company, title=METHOD_TITLE[tender]).exclude(
        status=PaymentMethodStatusChoices.REMOVED).first()
    return m or PaymentMethod.objects.create(company=company, title=METHOD_TITLE[tender],
                                             status=PaymentMethodStatusChoices.ACTIVE)


@transaction.atomic
def checkout(counter, *, lines, discount, tenders, customer=None, user=None, parked=None):
    company = counter.company
    customer = customer or counter.walk_in
    lines = read_lines(company, lines, lock=True)
    need = {}
    for ln in lines:
        need[ln.size.pk] = need.get(ln.size.pk, 0) + ln.units
    short = []
    for ln in {ln.size.pk: ln for ln in lines}.values():
        have = int(ln.size.product.quantity or 0)
        if need[ln.size.pk] > have:
            left = kg(have) if ln.loose else str(have)
            short.append(f"{ln.size.style.name} {'' if ln.loose else ln.label}: {left} left".replace("  ", " "))
    if short:
        raise PosRefused({"lines": ["Not enough stock. " + "; ".join(short)]}, status=409)
    q = quote(counter, lines, discount)
    keyed, applied, change = settle(q["total"], tenders, may_owe=customer.pk != counter.walk_in_id)
    employee = user.get_employee() if user is not None else None

    number = (PosSale.objects.select_for_update().filter(counter=counter).aggregate(n=Max("number"))["n"] or 0) + 1
    invoice_id = get_unique_id(Sale, company.id, "tracking_number", "INV")
    sale = Sale.objects.create(
        company=company, customer=customer, created_by=employee, invoice_id=invoice_id, tracking_number=invoice_id,
        reference_number=f"{counter.name} #{number}", date=date.today(), invoice_date=date.today(),
        due_date=date.today(), status=SalesStatusChoices.OPEN, kind=SaleReceptKindChoices.SALE, is_invoice=True,
        tax_kind=TaxKindChoices.INCLUSIVE if q["vat"] else TaxKindChoices.NO_TAX, discount_kind=DiscountKind.FLAT,
        discount=q["discount"], total=q["total"], total_tax=q["vat"], total_vat=q["vat"], deposit=0,
        due_total=q["total"], description=f"Sold at {counter.name}")
    CurrencyConnector.objects.create(currency=_currency(company), model_kind=CurrencyConnectorModelKind.SALE, sale=sale)
    AddressConnector.objects.create(address=Address.objects.create(full_address=None, company=company), sale=sale,
                                    kind=AddressConnectorKindCoices.SALE)
    SaleItem.objects.bulk_create([SaleItem(
        sale=sale, product=ln.size.product, quantity=ln.units, sale_price=ln.unit_price, total=ln.amount,
        status=SaleItemStatusChoices.PUBLISHED,
        description=f"{ln.size.style.name}, {ln.qty} × {ln.label}" if ln.loose else f"{ln.size.style.name}, {ln.label}",
    ) for ln in lines])
    post_sale_document(sale, created_by=employee)

    receivable = get_chart_of_account(["Accounts Receivable (A/R)"], company)["Accounts Receivable (A/R)"]
    for tender, amount in applied.items():
        if tender == "due":
            continue  # stays on the invoice: the customer's receivable
        payment = SalePaymentReceive.objects.create(
            company=company, customer=customer, created_by=employee, payment_method=_method(company, tender),
            deposit_to=counter.account_for(tender), total=amount, deposit=amount, due_total=0,
            status=SalePaymentReceiveStatusChoices.COMPLETED, reference_number=f"{invoice_id} {METHOD_TITLE[tender]}",
            description=f"{METHOD_TITLE[tender]} at {counter.name}")
        CurrencyConnector.objects.create(currency=_currency(company),
                                         model_kind=CurrencyConnectorModelKind.SALE_PAYMENT_RECEIVE,
                                         sale_payment_receive=payment)
        sale.apply_sale_payment(amount)
        SalePaymentReceiveItem.objects.create(
            sale_payment_receive=payment, sale=sale, model_kind=SalePaymentReceiveItemModelKindChoices.SALE,
            total=amount, used_total=amount,
            status=(SalePaymentReceiveItemModelStatusChoices.COMPLETED if sale.due_total == 0
                    else SalePaymentReceiveItemModelStatusChoices.PARTIALLY))
        post_payment_receive(payment, receivable_account=receivable, created_by=employee)
    if sale.due_total == 0:
        sale.status = SalesStatusChoices.PAID
        sale.save(update_fields=["status", "updated_at"])

    pos = PosSale.objects.create(company=company, counter=counter, sale=sale, number=number, cashier=user,
                                 tenders={k: str(v) for k, v in keyed.items()}, change_given=change)
    if parked is not None:
        PosParkedBill.objects.filter(counter=counter, uid=parked).delete()
    return receipt(pos, lines=lines, figures=q)


def receipt(pos, *, lines=None, figures=None):
    sale = pos.sale
    if lines is None:
        items = list(SaleItem.objects.filter(sale=sale).select_related("product__pos_size__style"))
        rows = []
        for i in items:
            z = i.product.pos_size
            if z.style.kind == LOOSE:
                rows.append({"name": z.style.name, "size": kg(i.quantity), "qty": 1, "price": str(i.total),
                             "amount": str(i.total)})
            else:
                rows.append({"name": z.style.name, "size": f"{z.colour} {z.size}".strip(), "qty": i.quantity,
                             "price": str(taka(i.sale_price)), "amount": str(taka(i.total))})
        gross = sum((Decimal(r["amount"]) for r in rows), Decimal(0))
        figures = {"gross": gross, "discount": taka(sale.discount), "total": taka(sale.total),
                   "vat": Decimal(sale.total_tax), "rate": pos.counter.vat_rate}
    else:
        rows = [{"name": ln.size.style.name, "size": ln.label, "qty": ln.qty, "price": str(ln.price),
                 "amount": str(ln.amount)} for ln in lines]
    walk_in = sale.customer_id == pos.counter.walk_in_id
    return {
        "uid": str(pos.uid), "number": pos.number, "invoice": sale.invoice_id, "at": pos.created_at.isoformat(),
        "counter": pos.counter.name, "customer": None if walk_in else {
            "uid": str(sale.customer.uid), "name": sale.customer.display_name or sale.customer.first_name},
        "lines": rows, "gross": str(figures["gross"]), "discount": str(figures["discount"]),
        "total": str(figures["total"]), "vat": str(figures["vat"]), "vatRate": str(figures["rate"]),
        "tenders": pos.tenders, "change": str(taka(pos.change_given)), "due": str(taka(sale.due_total)),
    }


# ------------------------------------------------------------------ parked


def parked_out(p):
    return {"uid": str(p.uid), "at": p.created_at.isoformat(), "lines": p.lines, "discount": p.discount,
            "customer": None if p.customer_id is None else {
                "uid": str(p.customer.uid), "name": p.customer.display_name or p.customer.first_name}}


def park(counter, *, lines, discount, customer=None, user=None):
    read_lines(counter.company, lines)  # every line still names a size
    if customer is not None and customer.pk == counter.walk_in_id:
        customer = None
    return PosParkedBill.objects.create(company=counter.company, counter=counter, customer=customer,
                                        lines=[{"size": str(r["size"]), "qty": int(r["qty"]),
                                                **({"grams": int(r["grams"])} if r.get("grams") else {})}
                                               for r in lines],
                                        discount=discount or {}, parked_by=user)


# --------------------------------------------------------------- customers


def customers(counter, q=""):
    qs = Customer.objects.filter(company=counter.company).exclude(pk=counter.walk_in_id).exclude(status="REMOVED")
    if q:
        from django.db.models import Q
        qs = qs.filter(Q(display_name__icontains=q) | Q(first_name__icontains=q) | Q(telephone_number__icontains=q))
    # What they owe is what their open invoices still carry.
    from django.db.models import Sum
    dues = dict(Sale.objects.filter(company=counter.company, is_invoice=True, customer__in=qs)
                .exclude(status__in=["REMOVED", "DRAFT"]).values_list("customer").annotate(d=Sum("due_total")))
    return [{"uid": str(c.uid), "name": c.display_name or c.first_name, "phone": c.telephone_number or None,
             "due": str(taka(dues.get(c.pk) or 0))} for c in qs.order_by("display_name")[:50]]


def set_barcode(company, uid, barcode):
    """Use a code already on the box (an EAN, a supplier's label) instead of
    the SKU. Blank returns the size to its SKU."""
    z = PosStyleSize.objects.select_related("product").filter(company=company, uid=uid).first()
    if z is None:
        raise PosRefused({"barcode": ["No such size."]}, status=404)
    code = (barcode or "").strip() or z.product.sku
    if len(code) > 64 or any(not (32 <= ord(c) <= 126) for c in code):
        raise PosRefused({"barcode": ["A barcode is up to 64 plain letters, digits and symbols."]})
    clash = PosStyleSize.objects.filter(company=company, barcode__iexact=code).exclude(pk=z.pk).select_related(
        "style").first()
    if clash:
        raise PosRefused({"barcode": [f"{code} is already {clash.style.name} size {clash.size}."]}, status=409)
    z.barcode = code
    z.save(update_fields=["barcode", "updated_at"])
    return size_out(z)
