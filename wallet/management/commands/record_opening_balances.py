from django.core.management.base import BaseCommand

from wallet.adjustments import record_opening_balances


class Command(BaseCommand):
    help = (
        "Write a ledger entry for every wallet whose balance is not explained by the ledger "
        "(for example balances that were typed in before manual changes were recorded)."
    )

    def handle(self, *args, **options):
        fixed = record_opening_balances(by="opening-balances")
        self.stdout.write(self.style.SUCCESS(f"Recorded {fixed} wallet(s). Balances were not changed."))