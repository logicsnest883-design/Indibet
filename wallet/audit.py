"""
The financial audit (for the admin only).

Every number here is worked out from the ledger (the Transaction table) and the wallets. Nothing is typed in.

The idea: all the money that has come into IndiBet is, at any moment, either
  - in the players' wallets (it belongs to the players), or
  - IndiBet's own balance: the fees it has received, minus the tournament prizes it has paid out.
So   money in  =  players' money + IndiBet's balance.   The audit checks that this adds up exactly.
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import F, OuterRef, Q, Subquery, Sum
from django.utils import timezone

from matches.models import Match

from .models import Transaction, Wallet

ZERO = Decimal("0.00")
CENT = Decimal("0.01")

PERIODS = {
    "all": "All time",
    "today": "Today",
    "week": "Last 7 days",
    "month": "Last 30 days",
}


def period_start(period, now=None):
    """When the chosen period began, or None for all time."""
    now = now or timezone.now()
    if period == "today":
        return timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        return now - timedelta(days=7)
    if period == "month":
        return now - timedelta(days=30)
    return None


def _sum(queryset, field="amount"):
    return queryset.aggregate(total=Sum(field))["total"] or ZERO


def _transactions(since=None):
    qs = Transaction.objects.all()
    if since is not None:
        qs = qs.filter(created_at__gte=since)
    return qs


# ---------- money coming in and going out of IndiBet's side ----------
def money_figures(since=None):
    """Fees received, refunds and prizes paid, for the period (or all time when since is None)."""
    tx = _transactions(since)
    Kind = Transaction.Kind

    staked_fees = _sum(tx.filter(kind=Kind.FEE, reference__startswith="fee:"))
    tournament_match_fees = _sum(tx.filter(kind=Kind.FEE, reference__startswith="tmfee:"))
    tournament_entry_fees = _sum(tx.filter(kind=Kind.TOURNAMENT_ENTRY))
    fee_refunds = _sum(tx.filter(kind=Kind.STAKE_REFUND, reference__startswith="feerefund:"))
    entry_refunds = _sum(tx.filter(kind=Kind.TOURNAMENT_REFUND))
    prizes_paid = _sum(tx.filter(kind=Kind.PAYOUT, reference__startswith="tprize:"))

    gross = staked_fees + tournament_match_fees + tournament_entry_fees
    refunds = fee_refunds + entry_refunds
    net = gross - refunds
    return {
        "staked_fees": staked_fees,
        "tournament_match_fees": tournament_match_fees,
        "tournament_entry_fees": tournament_entry_fees,
        "gross_received": gross,
        "fee_refunds": fee_refunds,
        "entry_refunds": entry_refunds,
        "refunds": refunds,
        "net_received": net,
        "prizes_paid": prizes_paid,
        "after_prizes": net - prizes_paid,
    }


def fees_by_game(since=None):
    """Match fees received, split by game (checkers, chess)."""
    game = Subquery(Match.objects.filter(pk=OuterRef("match_id")).values("game")[:1])
    qs = (
        _transactions(since)
        .filter(kind=Transaction.Kind.FEE)
        .filter(Q(reference__startswith="fee:") | Q(reference__startswith="tmfee:"))
        .annotate(game=game)
        .values("game")
        .annotate(total=Sum("amount"))
        .order_by("game")
    )
    labels = dict(Match.Game.choices)
    return [{"game": labels.get(row["game"], "Other"), "total": row["total"]} for row in qs]


# ---------- the cents and prize money IndiBet kept ----------
def prize_leftovers(since=None):
    """For every tournament whose prizes were paid: how much of the prize pool IndiBet kept, and why.
    rounding  = cents lost because each prize is rounded down to the cent
    unclaimed = shares nobody could claim (a place that was empty because a player did not show up)"""
    from tournaments.bracket import placings
    from tournaments.models import Tournament
    from tournaments.prizes import place_shares

    tournaments = Tournament.objects.filter(prizes_paid_at__isnull=False)
    if since is not None:
        tournaments = tournaments.filter(prizes_paid_at__gte=since)

    rows = []
    for t in tournaments.order_by("-prizes_paid_at"):
        pool = t.final_prize_pool or ZERO
        paid = _sum(Transaction.objects.filter(reference__startswith=f"tprize:{t.id}:"))
        shares = place_shares(t, t.bracket)
        got = placings(t.bracket)

        winners = [(got["champion"], "champion"), (got["runner_up"], "runner_up")]
        winners += [(user_id, "semifinalist") for user_id in got["semifinalists"]]
        winners += [(user_id, "quarterfinalist") for user_id in got["quarterfinalists"]]
        exact = sum(
            (pool * shares.get(place, Decimal("0")) / 100 for user_id, place in winners if user_id is not None),
            Decimal("0"),
        )  # what the winners would get if nothing were rounded

        rows.append(
            {
                "name": t.name,
                "paid_on": t.prizes_paid_at,
                "pool": pool,
                "paid": paid,
                "rounding": (exact - paid).quantize(CENT),
                "unclaimed": (pool - exact).quantize(CENT),
                "kept": pool - paid,
            }
        )

    return {
        "rows": rows,
        "rounding": sum((r["rounding"] for r in rows), ZERO),
        "unclaimed": sum((r["unclaimed"] for r in rows), ZERO),
        "kept": sum((r["kept"] for r in rows), ZERO),
    }


def prizes_owed():
    """Finished tournaments whose prizes have not been paid yet: money IndiBet still owes."""
    from tournaments.models import Tournament
    from tournaments.prizes import prize_plan

    rows = []
    for t in Tournament.objects.filter(status=Tournament.Status.FINISHED, prizes_paid_at__isnull=True):
        total = sum((item["amount"] for item in prize_plan(t)), ZERO)
        if total:
            rows.append({"name": t.name, "total": total})
    return {"rows": rows, "total": sum((r["total"] for r in rows), ZERO)}


# ---------- the players' money ----------
def player_money():
    sums = Wallet.objects.aggregate(available=Sum("available"), held=Sum("held"))
    available = sums["available"] or ZERO
    held = sums["held"] or ZERO
    top = (
        Wallet.objects.select_related("user")
        .annotate(total=F("available") + F("held"))
        .order_by("-total")[:10]
    )
    return {
        "wallets": Wallet.objects.count(),
        "available": available,
        "held": held,
        "total": available + held,
        "top": list(top),
    }


def held_check(actual_held):
    """The held money should be exactly the stakes locked in live matches."""
    staked = Match.objects.filter(tournament__isnull=True)
    waiting_for_opponent = _sum(staked.filter(status=Match.Status.OPEN), "stake")  # one stake locked
    being_played = _sum(
        staked.filter(status__in=[Match.Status.STARTING, Match.Status.ACTIVE]), "stake"
    )  # both stakes locked
    expected = waiting_for_opponent + 2 * being_played
    return {"expected": expected, "actual": actual_held, "difference": actual_held - expected}


def unrecorded_changes(limit=15):
    """Wallets whose balance is not what the ledger says it should be, for example because
    someone typed a balance before manual changes were recorded."""
    last = Transaction.objects.filter(wallet=OuterRef("pk")).order_by("-id")
    wallets = Wallet.objects.select_related("user").annotate(
        led_available=Subquery(last.values("available_after")[:1]),
        led_held=Subquery(last.values("held_after")[:1]),
    )
    rows, total_available, total_held = [], ZERO, ZERO
    for wallet in wallets:
        available = wallet.available - (wallet.led_available or ZERO)
        held = wallet.held - (wallet.led_held or ZERO)
        if available != 0 or held != 0:
            rows.append({"user": wallet.user.username, "available": available, "held": held})
            total_available += available
            total_held += held
    return {
        "count": len(rows),
        "rows": rows[:limit],
        "available": total_available,
        "held": total_held,
    }


# ---------- the whole report ----------
def build_report(period="all", now=None):
    if period not in PERIODS:
        period = "all"
    now = now or timezone.now()
    since = period_start(period, now)
    Kind = Transaction.Kind

    players = player_money()

    # Money that has come into or left the platform (deposits and withdrawals will be added here)
    everything = money_figures(None)
    all_tx = Transaction.objects.all()
    deposits = _sum(all_tx.filter(kind=Kind.DEPOSIT))
    adjustments_in = _sum(all_tx.filter(kind=Kind.ADJUSTMENT, amount__gt=0))
    adjustments_out = _sum(all_tx.filter(kind=Kind.ADJUSTMENT, amount__lt=0))  # a negative number
    net_in = deposits + adjustments_in + adjustments_out

    indibet_balance = everything["after_prizes"]
    difference = net_in - indibet_balance - players["total"]

    return {
        "period": period,
        "period_label": PERIODS[period],
        "players": players,
        "held_check": held_check(players["held"]),
        "figures": money_figures(since),
        "fees_by_game": fees_by_game(since),
        "leftovers": prize_leftovers(since),
        "owed": prizes_owed(),
        "money_in": {
            "deposits": deposits,
            "adjustments_in": adjustments_in,
            "adjustments_out": adjustments_out,
            "net": net_in,
        },
        "books": {
            "net_in": net_in,
            "indibet_balance": indibet_balance,
            "players_total": players["total"],
            "difference": difference,
            "balanced": difference == 0,
        },
        "unrecorded": unrecorded_changes(),
    }