"""What each bowler owes: bracket entries plus side pots, minus what they paid.

One calculation for every screen that talks about money owed (Entries, Final review,
Payouts, and the "bowlers still owe" check before generating brackets). Bracket fees use
each program's entry fee; side pots use the side pot entry fee for each enabled pot the
bowler entered.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any, Iterable, Optional

from sqlalchemy.orm import Session

from ..core import models
from ..core.bracket_programs import normalize_bowler_bracket_entries, normalize_bracket_programs
from ..core.money import money_decimal, money_float
from .side_pots import load_side_pot_settings

PAID = "paid"
PARTIAL = "partial"
DUE = "due"
CREDIT = "credit"
NOTHING_DUE = "none"


@dataclass
class BowlerBalance:
    player_id: int
    full_name: str
    squad_id: Optional[int]
    bracket_cost: float
    side_pot_cost: float
    total_due: float
    amount_paid: float
    # Positive: the bowler still owes this much. Negative: a credit to refund.
    balance: float
    status: str
    bracket_entries: int
    side_pots_entered: list[str]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class BalanceCalculator:
    """Holds a tournament's fees so many bowlers can be priced without re-reading settings."""

    def __init__(self, db: Session, tournament_id: int):
        settings = db.query(models.BracketSettings).filter(
            models.BracketSettings.tournament_id == tournament_id
        ).first()
        default_fee = settings.cost_per_bracket if settings and settings.cost_per_bracket else 0
        programs = normalize_bracket_programs(settings.bracket_programs if settings else None, default_fee)
        self._program_fees = {
            program["key"]: money_decimal(program.get("entry_fee") or default_fee or 0) for program in programs
        }
        self._default_fee = money_decimal(default_fee or 0)
        side_pots = load_side_pot_settings(db, tournament_id)
        self._side_pot_fee = money_decimal(side_pots.get("entry_fee") or 0)
        self._enabled_pots = {
            str(pot.get("key")): str(pot.get("name") or pot.get("key"))
            for pot in side_pots.get("pots") or []
            if pot.get("enabled")
        }

    def for_player(self, player: models.TournamentPlayer) -> BowlerBalance:
        entries = normalize_bowler_bracket_entries(
            player.program_entry_counts,
            handicap_entries=player.handicap_entry_count,
            scratch_entries=player.scratch_entry_count,
        )
        bracket_cost = sum(
            (self._program_fees.get(key, self._default_fee) * count for key, count in entries.items() if count > 0),
            start=Decimal("0"),
        )
        entered_pots = [
            key for key, entered in (player.side_pot_entries or {}).items()
            if entered and key in self._enabled_pots
        ]
        side_pot_cost = self._side_pot_fee * len(entered_pots)
        total_due = bracket_cost + side_pot_cost
        paid = money_decimal(player.amount_paid)
        balance = total_due - paid
        return BowlerBalance(
            player_id=player.id,
            full_name=player.full_name,
            squad_id=player.squad_id,
            bracket_cost=money_float(bracket_cost),
            side_pot_cost=money_float(side_pot_cost),
            total_due=money_float(total_due),
            amount_paid=money_float(paid),
            balance=money_float(balance),
            status=payment_status(total_due, paid),
            bracket_entries=sum(count for count in entries.values() if count > 0),
            side_pots_entered=[self._enabled_pots[key] for key in entered_pots],
        )


def payment_status(total_due: Decimal, paid: Decimal) -> str:
    if paid > total_due:
        return CREDIT
    if total_due <= 0:
        return NOTHING_DUE
    if paid >= total_due:
        return PAID
    if paid > 0:
        return PARTIAL
    return DUE


def player_balances(
    db: Session,
    tournament_id: int,
    squad_id: Optional[int] = None,
    players: Optional[Iterable[models.TournamentPlayer]] = None,
) -> list[BowlerBalance]:
    if players is None:
        query = db.query(models.TournamentPlayer).filter(models.TournamentPlayer.tournament_id == tournament_id)
        if squad_id is not None:
            query = query.filter(models.TournamentPlayer.squad_id == squad_id)
        players = query.order_by(models.TournamentPlayer.full_name).all()
    calculator = BalanceCalculator(db, tournament_id)
    return [calculator.for_player(player) for player in players]


def balance_totals(balances: Iterable[BowlerBalance]) -> dict[str, Any]:
    owing = [item for item in balances if item.balance > 0.009]
    credits = [item for item in balances if item.balance < -0.009]
    return {
        "owed": money_float(sum((money_decimal(item.balance) for item in owing), start=Decimal("0"))),
        "owing_count": len(owing),
        "credits": money_float(sum((money_decimal(-item.balance) for item in credits), start=Decimal("0"))),
        "credit_count": len(credits),
    }
