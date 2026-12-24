"""Demo shoe styles for a counter to sell: the POS design's 18 styles.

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

from ..models import PosStyle, PosStyleSize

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
    return made
