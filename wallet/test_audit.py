from datetime import timedelta
from decimal import Decimal

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from django.urls import reverse

from matches.models import Match
from matches.services import activate_match, create_match, join_match
from tournaments.prizes import pay_prizes
from tournaments.results import record_finished_matches
from tournaments.runner import resolve_expired_checkins, start_due_rounds
from tournaments.test_prizes import play_to_the_end
from tournaments.test_results import play_out
from tournaments.test_runner import matches_of, round_start, started_tournament

from .admin import WalletAdmin
from .adjustments import record_adjustment, record_opening_balances
from .audit import build_report
from .models import Transaction, Wallet
from .services import settle_match

User = get_user_model()


class MoneyReport(TestCase):
    def test_a_staked_match_balances_the_books(self):
        a = User.objects.create_user("a", password="x")
        b = User.objects.create_user("b", password="x")
        record_adjustment(a.id, available=Decimal("100"), by="test")
        record_adjustment(b.id, available=Decimal("100"), by="test")

        match = create_match(a, "checkers", Decimal("50"))  # K50 stake + K2 fee each
        join_match(b, match.id)
        activate_match(match.id)
        settle_match(match.id, a.id, b.id, Decimal("50"))

        r = build_report("all")
        self.assertEqual(r["players"]["total"], Decimal("196.00"))  # the winner took K100, K4 went in fees
        self.assertEqual(r["figures"]["staked_fees"], Decimal("4.00"))
        self.assertEqual(r["figures"]["after_prizes"], Decimal("4.00"))
        self.assertEqual(r["money_in"]["net"], Decimal("200.00"))
        self.assertEqual(r["books"]["difference"], Decimal("0.00"))
        self.assertTrue(r["books"]["balanced"])
        self.assertEqual(r["fees_by_game"], [{"game": "Checkers", "total": Decimal("4.00")}])

    def test_held_money_matches_the_stakes_locked_in_live_matches(self):
        a = User.objects.create_user("a", password="x")
        record_adjustment(a.id, available=Decimal("100"), by="test")
        create_match(a, "checkers", Decimal("50"))  # an open match: one stake locked

        check = build_report()["held_check"]
        self.assertEqual((check["expected"], check["actual"], check["difference"]), (Decimal("50.00"),) * 2 + (Decimal("0.00"),))

    def test_cancelling_gives_the_fee_back_and_the_books_still_balance(self):
        from matches.services import cancel_match

        a = User.objects.create_user("a", password="x")
        record_adjustment(a.id, available=Decimal("100"), by="test")
        match = create_match(a, "checkers", Decimal("50"))
        cancel_match(a, match.id)

        r = build_report()
        self.assertEqual(r["figures"]["net_received"], Decimal("0.00"))
        self.assertEqual(r["players"]["total"], Decimal("100.00"))
        self.assertTrue(r["books"]["balanced"])


class TournamentMoney(TestCase):
    def test_match_fees_and_prizes_balance_the_books(self):
        t, users = started_tournament(4, prize_per_player=Decimal("25"))  # prize pool K100
        record_opening_balances()  # the test players' K100 each was typed in, so record it
        play_to_the_end(t)
        pay_prizes(t.id)

        r = build_report()
        self.assertEqual(r["figures"]["tournament_match_fees"], Decimal("6.00"))  # 4 semi-final + 2 final fees
        self.assertEqual(r["figures"]["prizes_paid"], Decimal("100.00"))
        self.assertEqual(r["books"]["indibet_balance"], Decimal("-94.00"))  # IndiBet paid K94 more than it received
        self.assertEqual(r["players"]["total"], Decimal("494.00"))
        self.assertTrue(r["books"]["balanced"])
        self.assertEqual(r["leftovers"]["kept"], Decimal("0.00"))

    def test_the_cents_lost_to_rounding_are_shown(self):
        t, users = started_tournament(2, prize_per_player=Decimal("10"))  # prize pool K20 split 66.67% / 33.33%
        record_opening_balances()
        start_due_rounds(now=round_start(t, 1))
        (match,) = matches_of(t)
        start = round_start(t, 1)
        play_out(match, match.creator_id, now=start + timedelta(seconds=30))
        record_finished_matches(now=start + timedelta(minutes=1))
        pay_prizes(t.id)

        left = build_report()["leftovers"]
        self.assertEqual(left["rounding"], Decimal("0.01"))  # K13.33 + K6.66 = K19.99 paid out of K20
        self.assertEqual(left["unclaimed"], Decimal("0.00"))
        self.assertEqual(left["kept"], Decimal("0.01"))
        self.assertTrue(build_report()["books"]["balanced"])

    def test_a_share_nobody_could_claim_is_shown(self):
        t, users = started_tournament(4, prize_per_player=Decimal("25"))
        record_opening_balances()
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
        pay_prizes(t.id)

        r = build_report()
        self.assertEqual(r["leftovers"]["unclaimed"], Decimal("12.50"))  # the absent player's semi-final share
        self.assertEqual(r["leftovers"]["rounding"], Decimal("0.00"))
        self.assertEqual(r["leftovers"]["kept"], Decimal("12.50"))
        self.assertTrue(r["books"]["balanced"])

    def test_prizes_that_are_owed_but_not_paid_yet_are_listed(self):
        t, users = started_tournament(4, prize_per_player=Decimal("25"))
        play_to_the_end(t)  # finished, but pay_prizes has not been run

        owed = build_report()["owed"]
        self.assertEqual(owed["total"], Decimal("100.00"))
        self.assertEqual(owed["rows"][0]["name"], t.name)


class ManualChanges(TestCase):
    def test_a_balance_typed_without_the_ledger_is_flagged_and_can_be_recorded(self):
        a = User.objects.create_user("a", password="x")
        Wallet.objects.filter(user=a).update(available=Decimal("40"))  # typed in, not recorded

        r = build_report()
        self.assertEqual(r["unrecorded"]["available"], Decimal("40.00"))
        self.assertFalse(r["books"]["balanced"])
        self.assertEqual(r["books"]["difference"], Decimal("-40.00"))

        self.assertEqual(record_opening_balances(), 1)

        r = build_report()
        self.assertEqual(r["unrecorded"]["count"], 0)
        self.assertTrue(r["books"]["balanced"])
        self.assertEqual(Wallet.objects.get(user=a).available, Decimal("40.00"))  # the balance did not change

    def test_adjustments_add_and_take_away_money_and_are_recorded(self):
        a = User.objects.create_user("a", password="x")
        record_adjustment(a.id, available=Decimal("100"), by="boss")
        record_adjustment(a.id, available=Decimal("-15"), by="boss")

        r = build_report()
        self.assertEqual(r["money_in"]["adjustments_in"], Decimal("100.00"))
        self.assertEqual(r["money_in"]["adjustments_out"], Decimal("-15.00"))
        self.assertEqual(r["players"]["total"], Decimal("85.00"))
        self.assertTrue(r["books"]["balanced"])
        self.assertEqual(Transaction.objects.filter(provider_ref="admin:boss").count(), 2)

    def test_editing_a_wallet_in_the_admin_writes_the_ledger(self):
        boss = User.objects.create_superuser("boss", password="x")
        a = User.objects.create_user("a", password="x")
        wallet = Wallet.objects.get(user=a)
        wallet.available = Decimal("70")  # what the admin typed

        request = RequestFactory().post("/admin/")
        request.user = boss
        WalletAdmin(Wallet, AdminSite()).save_model(request, wallet, None, True)

        self.assertEqual(Wallet.objects.get(user=a).available, Decimal("70.00"))
        row = Transaction.objects.get(wallet__user=a)
        self.assertEqual((row.kind, row.amount, row.provider_ref), ("adjustment", Decimal("70.00"), "admin:boss"))
        self.assertTrue(build_report()["books"]["balanced"])


class AuditPageAccess(TestCase):
    def test_only_the_admin_can_see_it(self):
        url = reverse("wallet:audit")
        self.assertEqual(self.client.get(url).status_code, 404)  # not logged in

        User.objects.create_user("player", password="x")
        self.client.login(username="player", password="x")
        self.assertEqual(self.client.get(url).status_code, 404)  # an ordinary player
        self.client.logout()

        User.objects.create_user("staff", password="x", is_staff=True)
        self.client.login(username="staff", password="x")
        self.assertEqual(self.client.get(url).status_code, 404)  # staff who is not the admin
        self.client.logout()

        User.objects.create_superuser("boss", password="x")
        self.client.login(username="boss", password="x")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Money that belongs to the players")

    def test_every_period_opens(self):
        User.objects.create_superuser("boss", password="x")
        self.client.login(username="boss", password="x")
        for period in ("all", "today", "week", "month", "nonsense"):
            self.assertEqual(self.client.get(reverse("wallet:audit"), {"period": period}).status_code, 200)