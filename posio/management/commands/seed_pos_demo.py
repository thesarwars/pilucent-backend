"""A counter and the 18 demo shoe styles for a company.

    manage.py seed_pos_demo --company 1
"""

from django.core.management.base import BaseCommand, CommandError

from common.tenant import use_company_id
from companyio.models import Company
from posio.services import counter, demo


class Command(BaseCommand):
    help = "Set up a sales counter with demo shoe styles, sizes, stock and barcodes."

    def add_arguments(self, parser):
        parser.add_argument("--company", type=int, required=True)
        parser.add_argument("--shop", default="")

    def handle(self, *args, company, shop, **_):
        found = Company.objects.filter(pk=company).first()
        if found is None:
            raise CommandError(f"No company {company}.")
        with use_company_id(found.pk):
            c = counter.ensure_counter(found, shop_name=shop)
            made = demo.seed(found)
        self.stdout.write(f"{c.name} ready at {found.name}; {made} styles added.")
