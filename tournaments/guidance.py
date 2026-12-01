"""
Countdown timers and "what do I do now?" guidance for the tournament pages.

Pure logic with no database and no Django in it, so it is easy to test. The views gather the facts
(who is looking, what state the tournament is in) and the templates show the result.
"""
from decimal import Decimal

from .schedule import round_name

# The tournament statuses (the same words as Tournament.Status)
REGISTRATION = "registration"
RUNNING = "running"
FINISHED = "finished"
CANCELLED = "cancelled"


def _money(amount):
    return f"K{Decimal(amount):.2f}"


def _round_label(bracket, number):
    return round_name(len(bracket["rounds"][number - 1]))


def _start_phrase(label):
    """'Semi-finals start' or 'Final starts'."""
    return f"{label} {'start' if label.endswith('s') else 'starts'}"


# ---------- where is a player in the bracket? ----------
def player_state(bracket, user_id):
    """'not_in', 'alive', 'out' or 'champion'."""
    seen = False
    for matches in bracket["rounds"]:
        for m in matches:
            if user_id in (m["p1"], m["p2"]):
                seen = True
                if m["winner"] is not None and m["winner"] != user_id:
                    return "out"  # lost, was absent, or both players were absent
    if not seen:
        return "not_in"
    if bracket["rounds"][-1][0]["winner"] == user_id:
        return "champion"
    return "alive"


def next_round_number(bracket, user_id):
    """The round in which this player's next match will be played, or None."""
    for matches in bracket["rounds"]:
        for m in matches:
            if user_id in (m["p1"], m["p2"]) and m["winner"] is None:
                return m["round"]
    return None


# ---------- countdown timers ----------
def countdown_timers(tournament, now, rounds, bracket=None):
    """The countdown boxes for a tournament page: [{'label', 'target'}].
    'target' is a datetime to count down to, or None when there is nothing to count to.
    `rounds` are objects with number, starts_at and started_at."""
    status = tournament.status

    if status == REGISTRATION:
        if now < tournament.registration_closes_at:
            return [
                {"label": "Registration closes in", "target": tournament.registration_closes_at},
                {"label": "Round 1 starts in", "target": tournament.starts_at},
            ]
        return [{"label": "Registration has closed. The draw is happening now.", "target": None}]

    if status == RUNNING:
        upcoming = sorted((r for r in rounds if r.started_at is None), key=lambda r: r.number)
        if not upcoming:
            return [{"label": "The last round is being played", "target": None}]
        nxt = upcoming[0]
        label = _start_phrase(_round_label(bracket, nxt.number)) if bracket else f"Round {nxt.number} starts"
        if nxt.starts_at > now:
            return [{"label": f"{label} in", "target": nxt.starts_at}]
        return [{"label": f"{label} as soon as the round before has finished", "target": None}]

    return []


# ---------- what should the player do now? ----------
def guide_for(t, *, user, enrolled, urls):
    """What the person looking at the page should do: {'tone', 'title', 'lines', 'numbered', 'button'}.

    t: the tournament (status, entry_fee, match_fee, checkin_minutes, max_players).
    user: a dict with logged_in, entered, registration_open, full, needed, have, balance,
          state (from player_state, or None), next_round (a label, or None), waiting_match_url (or None).
    urls: login, referrals, wallet, bracket."""

    def guide(tone, title, lines, button=None, numbered=False):
        return {"tone": tone, "title": title, "lines": lines, "numbered": numbered, "button": button}

    status = t.status
    entry_fee = Decimal(t.entry_fee)
    match_fee = Decimal(t.match_fee)
    max_matches = max(1, (t.max_players - 1).bit_length())  # one match per round, at most
    matches_word = "match" if max_matches == 1 else "matches"
    bracket_button = {"label": "Watch the bracket", "url": urls["bracket"]}

    fee_line = (
        f"Each match costs {_money(match_fee)}, taken from your wallet when your match is created. "
        f"If you go all the way you play at most {max_matches} {matches_word}."
        if match_fee > 0
        else "Matches in this tournament are free."
    )
    checkin = t.checkin_minutes

    if status == CANCELLED:
        return guide("info", "This tournament was cancelled", ["Any entry fees were refunded to the players."])

    if status == FINISHED:
        if user["state"] == "champion":
            return guide(
                "good",
                "You are the champion!",
                ["Well played. Prizes are paid into wallets after the organisers have checked the results."],
                bracket_button,
            )
        return guide("info", "This tournament has finished", ["The final results are on the bracket page."], bracket_button)

    if status == RUNNING:
        if not user["logged_in"] or not user["entered"]:
            return guide(
                "info",
                "Registration is closed",
                ["This tournament is under way. You can follow every match live on the bracket page."],
                bracket_button,
            )
        if user["waiting_match_url"]:
            return guide(
                "good",
                "Your match is ready!",
                [f"Open it now. You have {checkin} minutes from when the round started, or you count as absent."],
                {"label": "Open my match", "url": user["waiting_match_url"]},
            )
        if user["state"] == "out":
            return guide(
                "info",
                "You are out of this tournament",
                ["Thanks for playing. You can still follow the rest of it on the bracket page."],
                bracket_button,
            )
        if user["state"] == "champion":
            return guide("good", "You are the champion!", ["Prizes are paid after the organisers check the results."], bracket_button)
        lines = []
        if user["next_round"]:
            lines.append(f"Your next match is in the {user['next_round']}. The timer above shows when the next round starts.")
        lines.append("Stay on IndiBet. A banner appears at the top of the page when your match is ready: tap Open match.")
        lines.append(f"Open it within {checkin} minutes, or you count as absent and your opponent goes through.")
        if match_fee > 0:
            lines.append(f"Keep at least {_money(match_fee)} in your wallet for the match fee.")
        return guide("good", "You are still in the tournament", lines, bracket_button)

    # ----- registration -----
    if not user["logged_in"]:
        return guide("info", "Want to take part?", ["Log in or create an account to enrol."], {"label": "Log in", "url": urls["login"]})

    if user["entered"]:
        leave = "you can still leave and get your entry fee back" if entry_fee > 0 else "you can still leave"
        lines = [
            f"Registration is open until the first timer reaches zero. Until then {leave}.",
            "When registration closes, the bracket is drawn at random and you are told who you play.",
            "Be on IndiBet when round 1 starts (the second timer). A banner appears at the top of the page when your match is ready: tap Open match.",
            f"Open your match within {checkin} minutes, or you count as absent and your opponent goes through.",
        ]
        if match_fee > 0:
            lines.append(f"Keep at least {_money(match_fee)} in your wallet for each match.")
        return guide("good", "You are in! Here is what happens next", lines, numbered=True)

    if not user["registration_open"]:
        return guide("info", "Registration has closed", ["The draw is about to happen. Come back in a moment to follow the bracket."])

    if user["full"]:
        return guide("info", "This tournament is full", ["All places are taken. Keep an eye on the tournaments page for the next one."])

    if user["needed"] > user["have"]:
        missing = user["needed"] - user["have"]
        plural = "" if missing == 1 else "s"
        return guide(
            "warn",
            f"Invite {missing} more friend{plural} to unlock this tournament",
            [
                f"You need {user['needed']} referral{'s' if user['needed'] != 1 else ''} and you have {user['have']}.",
                "Share your invite link. Every friend who signs up with it counts as a referral.",
                "Then come back here and press Enrol.",
            ],
            {"label": "Get my invite link", "url": urls["referrals"]},
        )

    lines = []
    lines.append("Press Enrol below." if entry_fee == 0 else f"Press Enrol below. The entry fee of {_money(entry_fee)} is taken from your wallet.")
    lines.append(fee_line)
    lines.append("Be on IndiBet when the timers above reach zero. You are told when your match is ready.")
    needed_money = entry_fee + match_fee
    balance = user["balance"]
    if balance is not None and Decimal(balance) < needed_money:
        lines.append(f"Your wallet has {_money(balance)}. You need at least {_money(needed_money)}, so add funds first.")
        return guide("warn", "You can enrol, but your wallet is low", lines, {"label": "Open my wallet", "url": urls["wallet"]})
    return guide("good", "You can enrol now", lines)