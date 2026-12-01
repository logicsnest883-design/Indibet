from datetime import timedelta
from decimal import Decimal

from django.test import SimpleTestCase, TestCase

from matches.models import Match
from wallet.models import Transaction
from wallet.prizes import credit_prize

from .bracket_data import bracket_json
from .prizes import PayoutError, pay_prizes, place_shares, prize_plan
from .results import record_finished_matches
from .runner import resolve_expired_checkins, start_due_rounds
from .test_results import play_out
from .test_runner import matches_of, round_start, started_tournament
from .tests import balance, make


def bracket_of(*matches_per_round):
    return {"rounds": [[None] * n for n in matches_per_round]}


class Shares(SimpleTestCase):
    def test_a_full_size_bracket_uses_the_shares_as_set(self):
        shares = place_shares(make(), bracket_of(4, 2, 1))  # 8 players
        self.assertEqual(
            shares,
            {
                "champion": Decimal("40"),
                "runner_up": Decimal("20"),
                "semifinalist": Decimal("10"),
                "quarterfinalist": Decimal("5"),
            },
        )

    def test_places_a_small_bracket_cannot_have_are_spread_over_the_rest(self):
        shares = place_shares(make(), bracket_of(2, 1))  # 4 players: no quarter-finals
        self.assertEqual(shares["champion"], Decimal("50"))
        self.assertEqual(shares["runner_up"], Decimal("25"))
        self.assertEqual(shares["semifinalist"], Decimal("12.5"))
        self.assertNotIn("quarterfinalist", shares)

    def test_a_final_only_bracket(self):
        shares = place_shares(make(), bracket_of(1))  # 2 players
        self.assertAlmostEqual(float(shares["champion"]), 66.6667, places=3)
        self.assertAlmostEqual(float(shares["runner_up"]), 33.3333, places=3)

    def test_prizes_that_stop_at_the_final(self):
        t = make(share_champion=70, share_runner_up=30, share_semifinalist=0, share_quarterfinalist=0)
        shares = place_shares(t, bracket_of(8, 4, 2, 1))  # 16 players
        self.assertEqual((shares["champion"], shares["runner_up"]), (Decimal("70"), Decimal("30")))
        self.assertEqual(shares["semifinalist"], Decimal("0"))


def play_to_the_end(t):
    """Play a 4-player tournament through: the creators win both semi-finals and the final."""
    start_due_rounds(now=round_start(t, 1))
    a, b = matches_of(t)
    start = round_start(t, 1)
    play_out(a, a.creator_id, now=start + timedelta(seconds=30))
    play_out(b, b.creator_id, now=start + timedelta(seconds=30))
    record_finished_matches(now=start + timedelta(minutes=1))

    created = start_due_rounds(now=round_start(t, 2))
    final = Match.objects.get(pk=created[0])
    final_at = round_start(t, 2) + timedelta(seconds=30)
    play_out(final, final.creator_id, now=final_at)
    record_finished_matches(now=final_at + timedelta(seconds=30))
    t.refresh_from_db()
    return a, b, final


class Payouts(TestCase):
    def test_prizes_are_paid_into_the_wallets(self):
        t, users = started_tournament(4, prize_per_player=Decimal("25"))  # prize pool K100
        a, b, final = play_to_the_end(t)

        plan = {item["place"]: item["amount"] for item in prize_plan(t) if item["place"] != "semifinalist"}
        self.assertEqual(plan, {"champion": Decimal("50.00"), "runner_up": Decimal("25.00")})
        semis = [item for item in prize_plan(t) if item["place"] == "semifinalist"]
        self.assertEqual([s["amount"] for s in semis], [Decimal("12.50"), Decimal("12.50")])

        paid = pay_prizes(t.id)

        self.assertEqual(sum(item["amount"] for item in paid), Decimal("100.00"))
        by_id = {u.id: u for u in users}
        # everybody paid a K1 fee for the semi-final; the finalists paid K1 more for the final
        self.assertEqual(balance(by_id[final.creator_id]), Decimal("148.00"))   # 100 - 2 + 50
        self.assertEqual(balance(by_id[final.opponent_id]), Decimal("123.00"))  # 100 - 2 + 25
        for loser_id in (a.opponent_id, b.opponent_id):
            self.assertEqual(balance(by_id[loser_id]), Decimal("111.50"))       # 100 - 1 + 12.50
        t.refresh_from_db()
        self.assertIsNotNone(t.prizes_paid_at)

    def test_prizes_are_paid_only_once(self):
        t, users = started_tournament(4, prize_per_player=Decimal("25"))
        play_to_the_end(t)
        pay_prizes(t.id)
        before = {u.id: balance(u) for u in users}

        with self.assertRaises(PayoutError):
            pay_prizes(t.id)

        self.assertEqual({u.id: balance(u) for u in users}, before)

    def test_an_unfinished_tournament_pays_nothing(self):
        t, _ = started_tournament(4, prize_per_player=Decimal("25"))
        with self.assertRaises(PayoutError):
            pay_prizes(t.id)

    def test_a_player_who_lost_by_not_showing_up_gets_no_prize(self):
        t, users = started_tournament(4, prize_per_player=Decimal("25"))
        start_due_rounds(now=round_start(t, 1))
        a, b = matches_of(t)
        start = round_start(t, 1)
        play_out(a, a.creator_id, now=start + timedelta(seconds=30))
        Match.objects.filter(pk=b.pk).update(present=[b.creator_id])  # b's opponent never arrives
        resolve_expired_checkins(now=start + timedelta(minutes=4))
        record_finished_matches(now=start + timedelta(minutes=5))

        created = start_due_rounds(now=round_start(t, 2))
        final = Match.objects.get(pk=created[0])
        final_at = round_start(t, 2) + timedelta(seconds=30)
        play_out(final, final.creator_id, now=final_at)
        record_finished_matches(now=final_at + timedelta(seconds=30))
        t.refresh_from_db()

        plan = prize_plan(t)
        semis = [item for item in plan if item["place"] == "semifinalist"]
        self.assertEqual([s["user_id"] for s in semis], [a.opponent_id])  # only the one who really played
        self.assertEqual(sum(item["amount"] for item in plan), Decimal("87.50"))  # the absent player's K12.50 stays with IndiBet

    def test_no_prize_money_means_nothing_to_pay(self):
        t, _ = started_tournament(2)  # prize pool K0
        start_due_rounds(now=round_start(t, 1))
        (match,) = matches_of(t)
        start = round_start(t, 1)
        play_out(match, match.creator_id, now=start + timedelta(seconds=30))
        record_finished_matches(now=start + timedelta(minutes=1))
        t.refresh_from_db()

        self.assertEqual(pay_prizes(t.id), [])
        t.refresh_from_db()
        self.assertIsNotNone(t.prizes_paid_at)

    def test_a_prize_is_credited_only_once(self):
        t, users = started_tournament(2)
        credit_prize(users[0].id, Decimal("10"), t.id)
        credit_prize(users[0].id, Decimal("10"), t.id)
        self.assertEqual(balance(users[0]), Decimal("110.00"))
        self.assertEqual(Transaction.objects.filter(reference=f"tprize:{t.id}:{users[0].id}").count(), 1)


class ResultsOnTheBracketPage(TestCase):
    def test_a_finished_tournament_lists_its_results_and_prizes(self):
        t, _ = started_tournament(2, prize_per_player=Decimal("10"))  # prize pool K20
        start_due_rounds(now=round_start(t, 1))
        (match,) = matches_of(t)
        start = round_start(t, 1)
        play_out(match, match.creator_id, now=start + timedelta(seconds=30))
        record_finished_matches(now=start + timedelta(minutes=1))
        t.refresh_from_db()

        data = bracket_json(t)

        self.assertEqual(data["status"], "finished")
        self.assertFalse(data["prizes_paid"])
        champion, runner_up = data["results"]
        self.assertEqual((champion["label"], champion["prize"]), ("Champion", "13.33"))
        self.assertEqual((runner_up["label"], runner_up["prize"]), ("Runner-up", "6.66"))  # cents round down
        self.assertEqual(data["champion"], champion["name"])