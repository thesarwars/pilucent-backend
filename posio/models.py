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


class PosDeptChoices(models.TextChoices):
    """The kind of goods, which decides how a label reads."""
    SHOES = "S", "Shoes"
    CLOTHING = "C", "Clothing"
    COSMETICS = "B", "Cosmetics"
    GROCERY = "G", "Grocery"
    DRINKS = "D", "Drinks & cans"
    OTHER = "O", "Other"


class PosStyleKindChoices(models.TextChoices):
    ITEM = "ITEM", "Counted items, a shop code each"
    LOOSE = "LOOSE", "Sold by weight, the weight inside the code"
    PACKED = "PACKED", "Packed goods with the maker's barcode"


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
    dept = models.CharField(max_length=1, choices=PosDeptChoices.choices, default=PosDeptChoices.SHOES)
    kind = models.CharField(max_length=6, choices=PosStyleKindChoices.choices, default=PosStyleKindChoices.ITEM)
    # A loose style's price is per kg, and its stock is held in grams.
    price = models.DecimalField(max_digits=19, decimal_places=3)
    short_name = models.CharField(max_length=40, blank=True, default="")  # a label's first line
    line2 = models.CharField(max_length=40, blank=True, default="")  # "250 ml", "50 g"
    unit_note = models.CharField(max_length=40, blank=True, default="")  # "৳ 14 per 100 ml"
    plu = models.CharField(max_length=5, blank=True, default="")  # loose goods: inside the weight code
    weights = models.JSONField(default=list, blank=True)  # loose goods: [{"g": 1000, "ready": 14}]
    image_url = models.CharField(max_length=500, blank=True, default="")
    is_active = models.BooleanField(default=True)
    # Made by the counter from a plain product (Products & services): its name,
    # price and picture follow the product.
    from_product = models.BooleanField(default=False)

    class Meta:
        ordering = ("name",)
        constraints = [models.UniqueConstraint(fields=["company", "code"], name="posio_style_code_unique")]


class PosStyleSize(BaseModelWithUID):
    """A size of a style, and the product that carries its stock."""

    company = models.ForeignKey("companyio.Company", on_delete=models.CASCADE, related_name="+")
    style = models.ForeignKey(PosStyle, on_delete=models.CASCADE, related_name="sizes")
    # What tells it apart: a size, a shade, "Exp 02/27", "24 cans", "per kg".
    size = models.CharField(max_length=24)
    colour = models.CharField(max_length=40, blank=True, default="")
    swatch = models.CharField(max_length=9, blank=True, default="")  # #rrggbb
    batch = models.CharField(max_length=40, blank=True, default="")
    expires_on = models.DateField(null=True, blank=True)
    best_before = models.DateField(null=True, blank=True)
    pack_count = models.PositiveIntegerField(default=1)  # a case or multipack of this many
    position = models.PositiveSmallIntegerField(default=0)
    product = models.OneToOneField("productio.Product", on_delete=models.PROTECT, related_name="pos_size")
    # What the scanner reads. Printed labels carry the SKU by default.
    barcode = models.CharField(max_length=64)

    class Meta:
        ordering = ("style", "position")
        constraints = [
            models.UniqueConstraint(fields=["company", "barcode"], name="posio_size_barcode_unique"),
            models.UniqueConstraint(fields=["style", "colour", "size"], name="posio_size_once_per_style"),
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


class PosScannerConnectionChoices(models.TextChoices):
    USB = "USB", "USB cable"
    WIRELESS = "WIRELESS", "2.4 GHz wireless dongle"
    BLUETOOTH = "BLUETOOTH", "Bluetooth"


class PosScannerModeChoices(models.TextChoices):
    KEYBOARD = "KEYBOARD", "Keyboard (types the code)"
    SERIAL = "SERIAL", "USB serial (Virtual COM)"


class PosScanner(BaseModelWithUID):
    """A barcode scanner at a counter.

    A scanner is a keyboard to the computer, and a browser may not read a
    keyboard's identity, so what it is (brand, model) is entered by the shop and
    which one a till has is remembered by that till's browser, linked by a test
    scan. Its status is what it has done: every scan at the counter is a
    heartbeat. The read settings are applied by the counter when telling a scan
    from typing.
    """

    company = models.ForeignKey("companyio.Company", on_delete=models.CASCADE, related_name="+")
    counter = models.ForeignKey(PosCounter, on_delete=models.CASCADE, related_name="scanners")
    name = models.CharField(max_length=120)
    brand = models.CharField(max_length=80, blank=True, default="")
    model = models.CharField(max_length=80, blank=True, default="")
    serial_number = models.CharField(max_length=80, blank=True, default="")
    connection = models.CharField(max_length=10, choices=PosScannerConnectionChoices.choices,
                                  default=PosScannerConnectionChoices.USB)
    reads_qr = models.BooleanField(default=False)
    # How the counter tells this scanner's burst from a person typing.
    key_gap_ms = models.PositiveSmallIntegerField(default=50)
    min_length = models.PositiveSmallIntegerField(default=4)
    prefix = models.CharField(max_length=10, blank=True, default="")
    suffix = models.CharField(max_length=10, blank=True, default="")
    # In serial mode the till's browser holds the port, so it can say when the
    # scanner is plugged in or pulled out; keyboard mode cannot know.
    mode = models.CharField(max_length=10, choices=PosScannerModeChoices.choices, default=PosScannerModeChoices.KEYBOARD)
    usb_vendor_id = models.PositiveIntegerField(null=True, blank=True)
    usb_product_id = models.PositiveIntegerField(null=True, blank=True)
    plugged_in = models.BooleanField(default=False)
    plugged_at = models.DateTimeField(null=True, blank=True)  # the till's last word on it
    is_active = models.BooleanField(default=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    last_code = models.CharField(max_length=64, blank=True, default="")
    last_matched = models.BooleanField(default=False)
    scans_on = models.DateField(null=True, blank=True)
    scans_that_day = models.PositiveIntegerField(default=0)
    total_scans = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")

    class Meta:
        ordering = ("counter", "name")
