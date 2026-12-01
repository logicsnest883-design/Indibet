from decimal import Decimal

from django.db import transaction

from .models import Transaction, Wallet
from .services import _lock_wallets, _log


@transaction.atomic
def credit_prize(user_id, amount, tournament_id):
    """Pay a tournament prize into a player's wallet.
    Safe to call twice for the same tournament: it only ever pays once. Returns True if it paid."""
    amount = Decimal(amount)
    if amount <= 0:
        return False
    reference = f"tprize:{tournament_id}:{user_id}"
    if Transaction.objects.filter(reference=reference).exists():
        return False  # already paid

    Wallet.objects.get_or_create(user_id=user_id)
    wallet = _lock_wallets([user_id])[user_id]
    wallet.available += amount
    wallet.save(update_fields=["available", "updated_at"])
    _log(wallet, Transaction.Kind.PAYOUT, amount, reference)  # shows in the wallet as "Winnings"
    return True