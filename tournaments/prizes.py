"""
Working out and paying a finished tournament's prizes.

The prize pool was locked when the tournament started (final_prize_pool). It is split by place:
champion, runner-up, the 2 semi-finalists and the 4 quarter-finalists, using the percentages set on
the tournament.

Rules
- A place that cannot exist in a small bracket (a 4-player bracket has no quarter-finals) gives its
  share to the places that do exist, in proportion.
- A player who lost only by not showing up has no placing and gets nothing. That share stays with
  IndiBet.
- Amounts are rounded down to the cent, so IndiBet never pays out more than the pool.
- Prizes are paid once, by an admin action.
"""
from decimal import ROUND_DOWN, Decimal

from django.db import transaction
from django.utils import timezone

from wallet.prizes import credit_prize

from .bracket import placings
from .models import Tournament

PLACE_LABELS = {
    "champion": "Champion",
    "runner_up": "Runner-up",
    "semifinalist": "Semi-finalist",
    "quarterfinalist": "Quarter-finalist",
}


class PayoutError(Exception):
    pass


def place_shares(tournament, bracket):
    """The % each player at a place earns, after spreading the places a small bracket cannot have.
    Returns {place: percent for EACH player at that place}."""
    sizes = {len(matches) for matches in bracket["rounds"]}  # matches per round: 1 = final, 2 = semis, 4 = quarters
    places = [
        ("champion", 1, tournament.share_champion),
        ("runner_up", 1, tournament.share_runner_up),
    ]
    if 2 in sizes:
        places.append(("semifinalist", 2, tournament.share_semifinalist))
    if 4 in sizes:
        places.append(("quarterfinalist", 4, tournament.share_quarterfinalist))

    total = sum(count * percent for _, count, percent in places)
    if total == 0:
        return {}
    return {name: Decimal(percent) * 100 / total for name, _, percent in places}


def prize_plan(tournament):
    """Who gets what: [{'user_id', 'place', 'amount'}]. Nothing is paid by calling this."""
    pool = tournament.final_prize_pool or Decimal("0.00")
    shares = place_shares(tournament, tournament.bracket)
    got = placings(tournament.bracket)

    winners = []
    if got["champion"] is not None:
        winners.append((got["champion"], "champion"))
    if got["runner_up"] is not None:
        winners.append((got["runner_up"], "runner_up"))
    winners += [(user_id, "semifinalist") for user_id in got["semifinalists"]]
    winners += [(user_id, "quarterfinalist") for user_id in got["quarterfinalists"]]

    plan = []
    for user_id, place in winners:
        percent = shares.get(place, Decimal("0"))
        amount = (pool * percent / 100).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        if amount > 0:
            plan.append({"user_id": user_id, "place": place, "amount": amount})
    return plan


def results_rows(tournament):
    """Final standings for display: [{'place', 'label', 'user_id', 'prize'}]."""
    got = placings(tournament.bracket)
    amounts = {item["user_id"]: item["amount"] for item in prize_plan(tournament)}

    rows = []

    def add(place, user_id):
        rows.append(
            {"place": place, "label": PLACE_LABELS[place], "user_id": user_id, "prize": amounts.get(user_id)}
        )

    if got["champion"] is not None:
        add("champion", got["champion"])
    if got["runner_up"] is not None:
        add("runner_up", got["runner_up"])
    for user_id in got["semifinalists"]:
        add("semifinalist", user_id)
    for user_id in got["quarterfinalists"]:
        add("quarterfinalist", user_id)
    return rows


@transaction.atomic
def pay_prizes(tournament_id):
    """Pay a finished tournament's prizes into the winners' wallets. Works only once per tournament.
    Returns the plan that was paid."""
    try:
        tournament = Tournament.objects.select_for_update().get(pk=tournament_id)
    except Tournament.DoesNotExist:
        raise PayoutError("That tournament does not exist.")

    if tournament.status != Tournament.Status.FINISHED:
        raise PayoutError("The tournament has not finished yet.")
    if tournament.prizes_paid_at:
        raise PayoutError("The prizes have already been paid.")

    plan = prize_plan(tournament)
    for item in plan:
        credit_prize(item["user_id"], item["amount"], tournament.id)

    tournament.prizes_paid_at = timezone.now()
    tournament.save(update_fields=["prizes_paid_at"])
    return plan