"""The point of sale: a counter, the styles it sells, and its bills.

A style is what the shopper sees -- "Apex Men Formal Oxford" -- and each of its
sizes is an ordinary `productio.Product` with its own SKU and barcode. Stock,
cost layers, VAT and the journal therefore work exactly as they do for any
product: the POS adds a way to find and sell them, not a second inventory.

A completed bill is an ordinary `salesio.Sale` (an invoice, paid on the spot by
one payment received per tender). `PosSale` only remembers what the counter
needs on top: which counter, the tenders as the cashier keyed them, and the
change given.
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from common.models import BaseModelWithUID


class PosCategoryChoices(models.TextChoices):
    MEN = "M", "Men"
    WOMEN = "W", "Women"
    KIDS = "K", "Kids"
    OTHER = "O", "Other"


class PosTenderChoices(models.TextChoices):
    CASH = "cash", "Cash"
    BKASH = "bkash", "bKash"
    NAGAD = "nagad", "Nagad"
    CARD = "card", "Card"
    DUE = "due", "On due"


class PosCounter(BaseModelWithUID):
    """One till. Where each tender lands, and the VAT the prices include."""

    company = models.ForeignKey("companyio.Company", on_delete=models.CASCADE, related_name="+")
    name = models.CharField(max_length=120)
    shop_name = models.CharField(max_length=160, blank=True, default="")
    address = models.CharField(max_length=255, blank=True, default="")
    bin_number = models.CharField(max_length=40, blank=True, default="")
    # Prices are VAT-inclusive (Mushak); the rate backs the VAT out of the total.
    vat_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    walk_in = models.ForeignKey("customerio.Customer", on_delete=models.PROTECT, related_name="+")
    cash_account = models.ForeignKey("accounts.ChartOfAccount", on_delete=models.PROTECT, related_name="+")
    bkash_account = models.ForeignKey("accounts.ChartOfAccount", on_delete=models.PROTECT, null=True, blank=True,
                                      related_name="+")
    nagad_account = models.ForeignKey("accounts.ChartOfAccount", on_delete=models.PROTECT, null=True, blank=True,
                                      related_name="+")
    card_account = models.ForeignKey("accounts.ChartOfAccount", on_delete=models.PROTECT, null=True, blank=True,
                                     related_name="+")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("name",)

    def account_for(self, tender):
        return {"cash": self.cash_account, "bkash": self.bkash_account, "nagad": self.nagad_account,
                "card": self.card_account}.get(tender)


class PosStyle(BaseModelWithUID):
    company = models.ForeignKey("companyio.Company", on_delete=models.CASCADE, related_name="+")
    code = models.CharField(max_length=60)
    name = models.CharField(max_length=160)
    brand = models.CharField(max_length=80, blank=True, default="")
    category = models.CharField(max_length=1, choices=PosCategoryChoices.choices, default=PosCategoryChoices.OTHER)
    price = models.DecimalField(max_digits=19, decimal_places=3)
    image_url = models.CharField(max_length=500, blank=True, default="")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("name",)
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="posio_style_code_unique")]


class PosStyleSize(BaseModelWithUID):
    """A size of a style, and the product that carries its stock."""

    company = models.ForeignKey("companyio.Company", on_delete=models.CASCADE, related_name="+")
    style = models.ForeignKey(PosStyle, on_delete=models.CASCADE, related_name="sizes")
    size = models.CharField(max_length=12)
    position = models.PositiveSmallIntegerField(default=0)
    product = models.OneToOneField("productio.Product", on_delete=models.PROTECT, related_name="pos_size")
    # What the scanner reads. Printed labels carry the SKU by default.
    barcode = models.CharField(max_length=64)

    class Meta:
        ordering = ("style", "position")
        constraints = [
            models.UniqueConstraint(fields=["company", "barcode"], name="posio_size_barcode_unique"),
            models.UniqueConstraint(fields=["style", "size"], name="posio_size_once_per_style"),
        ]


class PosSale(BaseModelWithUID):
    company = models.ForeignKey("companyio.Company", on_delete=models.CASCADE, related_name="+")
    counter = models.ForeignKey(PosCounter, on_delete=models.PROTECT, related_name="sales")
    sale = models.OneToOneField("salesio.Sale", on_delete=models.PROTECT, related_name="pos")
    number = models.PositiveIntegerField()
    cashier = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    # {"cash": "3500.00", "bkash": "3000.00"} as keyed, before change.
    tenders = models.JSONField(default=dict)
    change_given = models.DecimalField(max_digits=19, decimal_places=3, default=0)

    class Meta:
        ordering = ("-created_at",)
        constraints = [models.UniqueConstraint(fields=["counter", "number"], name="posio_sale_number_unique")]


class PosParkedBill(BaseModelWithUID):
    """A bill on hold. Kept on the server so a reload, or another till, can resume it."""

    company = models.ForeignKey("companyio.Company", on_delete=models.CASCADE, related_name="+")
    counter = models.ForeignKey(PosCounter, on_delete=models.CASCADE, related_name="parked")
    customer = models.ForeignKey("customerio.Customer", on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name="+")
    # [{"barcode": "...", "qty": 1}], and the discount {"kind": "p"|"t", "value": 5}.
    lines = models.JSONField(default=list)
    discount = models.JSONField(default=dict)
    parked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")

    class Meta:
        ordering = ("created_at",)
