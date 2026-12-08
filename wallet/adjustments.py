"""
Changing a wallet by hand, with the change written in the ledger.

The audit works out where all the money is from the ledger. A balance changed without a ledger entry
would look like missing money, so every manual change goes through here.
"""
import uuid
from decimal import Decimal

from django.db import transaction
from django.db.models import OuterRef, Subquery

from .models import Transaction, Wallet
from .services import _lock_wallets

ZERO = Decimal("0.00")


def _write_row(wallet, available, held, by):
    """The ledger row for a manual change: amount = how much the wallet's total moved (can be negative)."""
    return Transaction.objects.create(
        wallet=wallet,
        kind=Transaction.Kind.ADJUSTMENT,
        amount=available + held,
        reference=f"adj:{uuid.uuid4().hex}",
        provider_ref=f"admin:{by}",
        available_after=wallet.available,
        held_after=wallet.held,
    )


@transaction.atomic
def record_adjustment(user_id, available=ZERO, held=ZERO, by="admin"):
    """Add (or take away, if negative) money from a wallet and write it in the ledger.
    Returns the ledger row, or None if nothing changed."""
    available, held = Decimal(available), Decimal(held)
    if available == 0 and held == 0:
        return None

    Wallet.objects.get_or_create(user_id=user_id)
    wallet = _lock_wallets([user_id])[user_id]
    wallet.available += available
    wallet.held += held
    wallet.save(update_fields=["available", "held", "updated_at"])
    return _write_row(wallet, available, held, by)


@transaction.atomic
def record_opening_balances(by="system"):
    """For every wallet whose balance is not explained by the ledger, add a ledger row that explains it.
    The balances themselves do not change. Returns how many wallets were fixed."""
    last = Transaction.objects.filter(wallet=OuterRef("pk")).order_by("-id")
    wallets = Wallet.objects.select_for_update().annotate(
        led_available=Subquery(last.values("available_after")[:1]),
        led_held=Subquery(last.values("held_after")[:1]),
    )
    fixed = 0
    for wallet in wallets:
        available = wallet.available - (wallet.led_available or ZERO)
        held = wallet.held - (wallet.led_held or ZERO)
        if available != 0 or held != 0:
            _write_row(wallet, available, held, by)
            fixed += 1
    return fixed