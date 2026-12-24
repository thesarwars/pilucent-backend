"""Demo goods for a counter to sell: the POS design's 18 shoe styles, and its
clothing, cosmetics, loose groceries and packed drinks.

Each size is a product with opening stock, costed at 60% of its price, and the
stock is in the books: Inventory Asset debited, Opening Balance Equity
credited, as opening stock always is. Running it twice adds nothing.
"""

from datetime import date
from decimal import Decimal

from django.db import transaction

from common.django_rest.helpers.balance_helpers import (
    action_for_side,
    balance_operation_for_action,
    update_opening_balance,
)
from common.django_rest.helpers.chart_of_account_helpers import get_chart_of_account
from journalio.choices import (
    JournalEntryConnectorKindChoices,
    JournalEntryConnectorRequestKindChoices,
    JournalEntryKindChoices,
    JournalEntryStatusChoices,
)
from journalio.django_rest.services.journals import JournalEntryService
from productio.choices import ProductKindChoices, ProductStatusChoices
from productio.models import Product
from stockio.django_rest.services.stock_movement import record_opening_stock

from ..models import PosStyle, PosStyleKindChoices, PosStyleSize
from .counter import ean_check

STYLES = [
    ("ADI-MS-9120", "Adidas Galaxy Trainer", 8290, 19, "M"),
    ("APX-KC-8820", "Apex Kids Casual", 1150, 46, "K"),
    ("APX-MF-1208", "Apex Men Formal Derby", 3890, 49, "M"),
    ("APX-MF-1201", "Apex Men Formal Oxford", 3490, 44, "M"),
    ("APX-WF-2101", "Apex Women Formal Pump", 2890, 26, "W"),
    ("APX-WS-2240", "Apex Women Heeled Sandal", 2450, 40, "W"),
    ("BAT-KS-8810", "Bata Kids School Shoe", 1290, 42, "K"),
    ("BAT-MC-3310", "Bata Men Casual Sneaker", 2690, 74, "M"),
    ("BAT-MS-3420", "Bata Men Comfit Sandal", 1590, 39, "M"),
    ("BAT-WC-4210", "Bata Women Casual Loafer", 2290, 40, "W"),
    ("BAT-WS-4320", "Bata Women Sandal", 1390, 103, "W"),
    ("LOC-KSL-8830", "Local Kids Sandal", 590, 68, "K"),
    ("LOC-WSL-6610", "Local Women Slipper", 350, 88, "W"),
    ("LOT-MS-7702", "Lotto Men Sports Trainer", 2990, 22, "M"),
    ("NIK-MS-9001", "Nike Revolution Run", 8990, 14, "M"),
    ("PUM-MC-9230", "Puma Smash Casual", 5490, 17, "M"),
    ("WLK-MB-5620", "Walkar Men Boot", 3290, 0, "M"),
    ("WLK-MS-5501", "Walkar Men Sports Runner", 2790, 28, "M"),
]
RANGES = {"M": [39, 40, 41, 42, 43, 44, 45], "W": [36, 37, 38, 39, 40, 41], "K": [26, 27, 28, 29, 30, 31, 32, 33]}


def spread(total, sizes, i):
    """The design's spread: most pairs in the middle sizes, some sizes sold out."""
    w = [0 if (i % 3 == 0 and k == len(sizes) - 1) else 1 + min(k, len(sizes) - 1 - k) * 0.8
         for k in range(len(sizes))]
    q = [int(total * x / sum(w)) for x in w]
    left, k = total - sum(q), 2
    while left > 0:
        q[k % (len(sizes) - 1)] += 1
        left -= 1
        k += 1
    return q


def _open_stock(product, cost, user):
    """Opening stock in the books, the same pair the product screen posts."""
    amount = Decimal(product.quantity) * cost
    if not amount:
        return
    company = product.company
    equity = get_chart_of_account(["Opening Balance Equity"], company)["Opening Balance Equity"]
    data = []
    for account, side in ((product.asset_account, JournalEntryConnectorKindChoices.DEBIT),
                          (equity, JournalEntryConnectorKindChoices.CREDIT)):
        action = action_for_side(account.kind, side)
        update_opening_balance(account, balance_operation_for_action(action), amount, 0)
        data.append((account, action, amount, account.opening_balance, None))
    entry = JournalEntryService.create_journal_entry(
        amount=amount, status=JournalEntryStatusChoices.PUBLISHED, kind=JournalEntryKindChoices.PRODUCT_PRURCHASE,
        is_transaction=True, is_journal_entry=True, company=company, object=product)
    JournalEntryService.create_journal_entry_connector(
        connector_data=data, total=amount, request_kind=JournalEntryConnectorRequestKindChoices.CREATED,
        journal_entry=entry, created_by=user.get_employee() if user else None)


def ean(body12):
    return body12 + ean_check(body12)


# The design's other goods (LabelTemplates / Labels): (code, name, dept, who, kind, price, extra)
CLOTHES = [
    ("KRT-2201", "Cotton Kurti", "Cotton Kurti", "W", 1450, ["S", "M", "L", "XL", "XXL"],
     [("Maroon", "#96203a", "MR", [4, 7, 9, 5, 2]), ("Teal", "#11706f", "TL", [3, 6, 6, 4, 0]),
      ("Mustard", "#d79a1e", "MS", [2, 5, 4, 3, 1])]),
    ("SHT-1105", "Men Oxford Shirt", "Oxford Shirt", "M", 1250, ["M", "L", "XL", "XXL"],
     [("Sky", "#9ebee2", "SK", [8, 10, 6, 3]), ("White", "#ffffff", "WH", [6, 9, 7, 2]),
      ("Navy", "#24304f", "NV", [5, 4, 0, 2])]),
]
SHADES = ("LIP-310", "Matte Lipstick", 420, date(2028, 8, 1),
          [("Rosewood", "#a4343f", "RSW", 12), ("Brick", "#9c3a22", "BRK", 8), ("Nude", "#c98a72", "NUD", 15),
           ("Plum", "#6a2247", "PLM", 5), ("Coral", "#ee6a50", "CRL", 0)])
BATCHES = ("CRM-050", "Face Cream 50 g", "Face Cream", "50 g", 350,
           [("B2409", date(2027, 2, 1), 6), ("B2417", date(2027, 6, 1), 18), ("B2423", date(2027, 11, 1), 24)])
LOOSE = [("00101", "Miniket Rice", 72, [(1000, 14), (2000, 10), (5000, 6), (10000, 3)], 80000),
         ("00102", "Masoor Dal", 135, [(500, 16), (1000, 12), (2000, 5)], 40000)]
# (code, name, line2, dept, gtin12, price, unit note, [(count, label, stock, price)], stock)
PACKS = [
    ("SOD-250", "Orange Soda", "250 ml", "D", "952123450001", 35, "৳ 14 per 100 ml",
     [(6, "6 cans", 8, 200), (24, "24 cans", 3, 780)], 120),
    ("OIL-1L", "Soybean Oil", "1 litre", "G", "952123450002", 195, "৳ 19.5 per 100 ml",
     [(12, "12 bottles", 4, 2300)], 60),
    ("WTR-500", "Drinking Water", "500 ml", "D", "952123450003", 20, "৳ 4 per 100 ml", [(24, "24 bottles", 5, 460)], 200),
    ("MLK-397", "Condensed Milk", "397 g", "D", "952123450004", 90, "৳ 22.7 per 100 g", [(6, "6 tins", 7, 525)], 48),
]


def _variant(style, accounts, user, *, label, pos, qty, price, cost, sku, barcode, **fields):
    product = Product.objects.create(
        company=style.company, title=f"{style.name} {fields.get('colour', '')} {label}".replace("  ", " ").strip(),
        sku=sku, code=sku, quantity=qty, date=date.today(), sale_price=Decimal(price), kind=ProductKindChoices.PRODUCT,
        status=ProductStatusChoices.ACTIVE, is_stock=True, is_inventory=True, asset_account=accounts["Inventory Asset"],
        income_account=accounts["Sales of Product Income"], cogs_account=accounts["Cost of Goods Sold (COGS)"])
    record_opening_stock(product, rate=cost, created_by=user.get_employee() if user else None)
    _open_stock(product, cost, user)
    return PosStyleSize.objects.create(company=style.company, style=style, size=label, position=pos, product=product,
                                       barcode=barcode, **fields)


def _cost(price):
    return (Decimal(price) * Decimal("0.6")).quantize(Decimal("0.001"))


def seed_goods(company, accounts, user=None):
    """Clothing, cosmetics, loose groceries and packed drinks. Idempotent."""
    made = 0

    def new(code, **kw):
        nonlocal made
        if PosStyle.objects.filter(company=company, code=code).exists():
            return None
        made += 1
        return PosStyle.objects.create(company=company, code=code, **kw)

    for code, name, short, who, price, sizes, colours in CLOTHES:
        st = new(code, name=name, short_name=short, brand=name.split()[0], category=who, dept="C",
                 price=Decimal(price))
        if st is None:
            continue
        pos = 0
        for colour, swatch, key, qtys in colours:
            for z, q in zip(sizes, qtys):
                sku = f"{code}-{key}-{z}"
                _variant(st, accounts, user, label=z, pos=pos, qty=q, price=price, cost=_cost(price), sku=sku,
                         barcode=sku, colour=colour, swatch=swatch)
                pos += 1

    code, name, price, bb, shades = SHADES
    st = new(code, name=name, short_name=name, brand="", category="W", dept="B", price=Decimal(price))
    if st:
        for pos, (shade, swatch, key, q) in enumerate(shades):
            sku = f"{code}-{key}"
            _variant(st, accounts, user, label=shade, pos=pos, qty=q, price=price, cost=_cost(price), sku=sku,
                     barcode=sku, swatch=swatch, best_before=bb)

    code, name, short, line2, price, batches = BATCHES
    st = new(code, name=name, short_name=short, line2=line2, brand="", category="O", dept="B", price=Decimal(price))
    if st:
        for pos, (batch, exp, q) in enumerate(batches):
            sku = f"{code}-{batch}"
            _variant(st, accounts, user, label=f"Exp {exp:%m/%y}", pos=pos, qty=q, price=price, cost=_cost(price),
                     sku=sku, barcode=sku, batch=batch, expires_on=exp)

    for plu, name, per_kg, packs, grams in LOOSE:
        st = new(f"PLU-{plu}", name=name, short_name=name, kind=PosStyleKindChoices.LOOSE, plu=plu, category="O",
                 dept="G", price=Decimal(per_kg), weights=[{"g": g, "ready": r} for g, r in packs])
        if st:
            # Stock in grams, a gram's price and cost.
            _variant(st, accounts, user, label="per kg", pos=0, qty=grams, price=Decimal(per_kg) / 1000,
                     cost=_cost(Decimal(per_kg) / 1000), sku=f"PLU-{plu}", barcode=f"PLU-{plu}")

    for code, name, line2, dept, gtin, price, note, packs, stock in PACKS:
        st = new(code, name=f"{name} {line2}", short_name=name, line2=line2, unit_note=note, category="O", dept=dept,
                 kind=PosStyleKindChoices.PACKED, price=Decimal(price))
        if st is None:
            continue
        # One unit carries the maker's barcode; each case or multipack gets a shop code and its own price.
        _variant(st, accounts, user, label="Single", pos=0, qty=stock, price=price, cost=_cost(price), sku=code,
                 barcode=ean(gtin))
        for pos, (count, label, q, pr) in enumerate(packs, start=1):
            _variant(st, accounts, user, label=label, pos=pos, qty=q, price=pr, cost=_cost(pr), sku=f"{code}-X{count}",
                     barcode=ean("20" + gtin[6:] + "00" + str(count).zfill(2)), pack_count=count)
    return made


@transaction.atomic
def seed(company, user=None):
    accounts = get_chart_of_account(["Inventory Asset", "Sales of Product Income", "Cost of Goods Sold (COGS)"],
                                    company)
    made = 0
    for i, (code, name, price, stock, cat) in enumerate(STYLES):
        if PosStyle.objects.filter(company=company, code=code).exists():
            continue
        style = PosStyle.objects.create(company=company, code=code, name=name, brand=name.split()[0], category=cat,
                                        price=Decimal(price))
        sizes = RANGES[cat]
        cost = (Decimal(price) * Decimal("0.6")).quantize(Decimal("1"))
        for pos, (size, qty) in enumerate(zip(sizes, spread(stock, sizes, i))):
            sku = f"{code}-{size}"
            product = Product.objects.create(
                company=company, title=f"{name} {size}", sku=sku, code=sku, quantity=qty, date=date.today(),
                sale_price=Decimal(price), kind=ProductKindChoices.PRODUCT, status=ProductStatusChoices.ACTIVE,
                is_stock=True, is_inventory=True, asset_account=accounts["Inventory Asset"],
                income_account=accounts["Sales of Product Income"], cogs_account=accounts["Cost of Goods Sold (COGS)"])
            record_opening_stock(product, rate=cost, created_by=user.get_employee() if user else None)
            _open_stock(product, cost, user)
            PosStyleSize.objects.create(company=company, style=style, size=str(size), position=pos, product=product,
                                        barcode=sku)
        made += 1
    return made + seed_goods(company, accounts, user)
