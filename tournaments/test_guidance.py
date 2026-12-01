import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from .guidance import countdown_timers, guide_for, next_round_number, player_state

NOW = datetime(2030, 1, 10, 8, 0, tzinfo=timezone.utc)
URLS = {"login": "/login", "referrals": "/refs", "wallet": "/wallet", "bracket": "/bracket"}


def m(round_number, number, p1, p2, winner=None):
    return {"round": round_number, "number": number, "p1": p1, "p2": p2, "winner": winner, "loser": None, "how": None}


def four_player_bracket(**winners):
    """Semi-finals: 1 v 2 and 3 v 4. winners = {'a': 1, 'b': 3, 'final': 1}"""
    a, b, final = winners.get("a"), winners.get("b"), winners.get("final")
    return {
        "size": 4,
        "entrants": 4,
        "rounds": [
            [m(1, 0, 1, 2, a), m(1, 1, 3, 4, b)],
            [m(2, 0, a, b, final)],
        ],
    }


def tournament(**kwargs):
    data = dict(
        status="registration",
        registration_closes_at=NOW + timedelta(days=1),
        starts_at=NOW + timedelta(days=1, hours=2),
        entry_fee=Decimal("0"),
        match_fee=Decimal("1"),
        checkin_minutes=3,
        max_players=128,
    )
    data.update(kwargs)
    return SimpleNamespace(**data)


def user(**kwargs):
    data = dict(
        logged_in=True, entered=False, registration_open=True, full=False, needed=0, have=0,
        balance=Decimal("50"), state=None, next_round=None, waiting_match_url=None,
    )
    data.update(kwargs)
    return data


class PlayersInTheBracket(unittest.TestCase):
    def test_states(self):
        self.assertEqual(player_state(four_player_bracket(), 99), "not_in")
        self.assertEqual(player_state(four_player_bracket(), 1), "alive")
        self.assertEqual(player_state(four_player_bracket(a=1, b=3), 1), "alive")
        self.assertEqual(player_state(four_player_bracket(a=1, b=3), 2), "out")
        self.assertEqual(player_state(four_player_bracket(a=1, b=3, final=1), 1), "champion")
        self.assertEqual(player_state(four_player_bracket(a=1, b=3, final=1), 3), "out")

    def test_both_players_absent_means_both_are_out(self):
        bracket = four_player_bracket(a="bye")  # a double no-show: the place became a bye
        self.assertEqual(player_state(bracket, 1), "out")
        self.assertEqual(player_state(bracket, 2), "out")

    def test_the_next_round_of_a_player(self):
        self.assertEqual(next_round_number(four_player_bracket(), 1), 1)
        self.assertEqual(next_round_number(four_player_bracket(a=1, b=3), 1), 2)
        self.assertIsNone(next_round_number(four_player_bracket(a=1, b=3), 2))  # knocked out
        self.assertIsNone(next_round_number(four_player_bracket(a=1, b=3, final=1), 1))  # all done


class Timers(unittest.TestCase):
    def test_open_registration_has_two_timers(self):
        t = tournament()
        timers = countdown_timers(t, NOW, [])
        self.assertEqual([x["label"] for x in timers], ["Registration closes in", "Round 1 starts in"])
        self.assertEqual(timers[0]["target"], t.registration_closes_at)
        self.assertEqual(timers[1]["target"], t.starts_at)

    def test_registration_that_has_just_closed(self):
        t = tournament(registration_closes_at=NOW - timedelta(minutes=1))
        (timer,) = countdown_timers(t, NOW, [])
        self.assertIsNone(timer["target"])
        self.assertIn("draw", timer["label"])

    def test_a_running_tournament_counts_down_to_the_next_round(self):
        bracket = four_player_bracket()
        rounds = [
            SimpleNamespace(number=1, starts_at=NOW - timedelta(hours=1), started_at=NOW - timedelta(hours=1)),
            SimpleNamespace(number=2, starts_at=NOW + timedelta(hours=1), started_at=None),
        ]
        (timer,) = countdown_timers(tournament(status="running"), NOW, rounds, bracket)
        self.assertEqual(timer["label"], "Final starts in")
        self.assertEqual(timer["target"], NOW + timedelta(hours=1))

    def test_plural_round_names_read_correctly(self):
        rounds = [SimpleNamespace(number=1, starts_at=NOW + timedelta(hours=1), started_at=None)]
        (timer,) = countdown_timers(tournament(status="running"), NOW, rounds, four_player_bracket())
        self.assertEqual(timer["label"], "Semi-finals start in")

    def test_a_round_that_is_late_waits_for_the_round_before(self):
        rounds = [SimpleNamespace(number=2, starts_at=NOW - timedelta(minutes=5), started_at=None)]
        (timer,) = countdown_timers(tournament(status="running"), NOW, rounds, four_player_bracket())
        self.assertIsNone(timer["target"])
        self.assertIn("as soon as the round before has finished", timer["label"])

    def test_nothing_to_count_when_the_last_round_is_on(self):
        rounds = [SimpleNamespace(number=1, starts_at=NOW, started_at=NOW)]
        (timer,) = countdown_timers(tournament(status="running"), NOW, rounds, four_player_bracket())
        self.assertIsNone(timer["target"])

    def test_finished_and_cancelled_have_no_timers(self):
        self.assertEqual(countdown_timers(tournament(status="finished"), NOW, []), [])
        self.assertEqual(countdown_timers(tournament(status="cancelled"), NOW, []), [])


class Guidance(unittest.TestCase):
    def test_a_visitor_is_asked_to_log_in(self):
        g = guide_for(tournament(), user=user(logged_in=False), enrolled=0, urls=URLS)
        self.assertEqual(g["button"]["url"], "/login")

    def test_missing_referrals_say_how_many_and_where_to_get_them(self):
        g = guide_for(tournament(), user=user(needed=2, have=1), enrolled=0, urls=URLS)
        self.assertEqual(g["tone"], "warn")
        self.assertIn("Invite 1 more friend", g["title"])
        self.assertEqual(g["button"]["url"], "/refs")

    def test_a_player_who_can_enrol_is_told_the_costs(self):
        g = guide_for(tournament(entry_fee=Decimal("10")), user=user(), enrolled=0, urls=URLS)
        self.assertEqual(g["title"], "You can enrol now")
        text = " ".join(g["lines"])
        self.assertIn("K10.00", text)
        self.assertIn("K1.00", text)
        self.assertIn("at most 7 matches", text)  # a 128-player bracket has 7 rounds

    def test_a_low_wallet_is_flagged(self):
        g = guide_for(tournament(entry_fee=Decimal("10")), user=user(balance=Decimal("5")), enrolled=0, urls=URLS)
        self.assertEqual(g["tone"], "warn")
        self.assertEqual(g["button"]["url"], "/wallet")

    def test_an_enrolled_player_gets_numbered_steps(self):
        g = guide_for(tournament(), user=user(entered=True), enrolled=5, urls=URLS)
        self.assertTrue(g["numbered"])
        text = " ".join(g["lines"])
        self.assertIn("3 minutes", text)
        self.assertIn("banner", text)

    def test_full_and_closed_registration(self):
        self.assertEqual(guide_for(tournament(), user=user(full=True), enrolled=128, urls=URLS)["title"], "This tournament is full")
        self.assertEqual(
            guide_for(tournament(), user=user(registration_open=False), enrolled=5, urls=URLS)["title"],
            "Registration has closed",
        )

    def test_a_running_tournament(self):
        t = tournament(status="running")
        ready = guide_for(t, user=user(entered=True, state="alive", waiting_match_url="/room/1"), enrolled=4, urls=URLS)
        self.assertEqual((ready["title"], ready["button"]["url"]), ("Your match is ready!", "/room/1"))

        alive = guide_for(t, user=user(entered=True, state="alive", next_round="Final"), enrolled=4, urls=URLS)
        self.assertEqual(alive["title"], "You are still in the tournament")
        self.assertIn("Final", " ".join(alive["lines"]))

        out = guide_for(t, user=user(entered=True, state="out"), enrolled=4, urls=URLS)
        self.assertEqual(out["title"], "You are out of this tournament")

        outsider = guide_for(t, user=user(entered=False), enrolled=4, urls=URLS)
        self.assertEqual(outsider["title"], "Registration is closed")
        self.assertEqual(outsider["button"]["url"], "/bracket")

    def test_finished_and_cancelled(self):
        won = guide_for(tournament(status="finished"), user=user(entered=True, state="champion"), enrolled=4, urls=URLS)
        self.assertEqual(won["title"], "You are the champion!")
        done = guide_for(tournament(status="finished"), user=user(entered=True, state="out"), enrolled=4, urls=URLS)
        self.assertEqual(done["title"], "This tournament has finished")
        cancelled = guide_for(tournament(status="cancelled"), user=user(), enrolled=1, urls=URLS)
        self.assertEqual(cancelled["title"], "This tournament was cancelled")


if __name__ == "__main__":
    unittest.main()