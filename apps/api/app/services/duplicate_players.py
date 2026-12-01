"""Finding possible duplicate bowlers in a tournament.

A bowler may enter more than one squad, so two records only count as a possible
duplicate when they are in the same squad and share a name or a USBC number.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from sqlalchemy.orm import Session

from ..core import models


@dataclass(frozen=True)
class DuplicatePair:
    left: models.TournamentPlayer
    right: models.TournamentPlayer
    same_usbc: bool

    @property
    def reason(self) -> str:
        return "Matching USBC number" if self.same_usbc else "Matching player name"


def player_pair(left_id: int, right_id: int) -> tuple[int, int]:
    return (left_id, right_id) if left_id < right_id else (right_id, left_id)


def _normalized_name(player: models.TournamentPlayer) -> str:
    return " ".join((player.full_name or "").lower().split())


def _normalized_usbc(player: models.TournamentPlayer) -> str:
    return str(player.usbc_number or "").strip().lower()


def resolved_pairs(db: Session, tournament_id: int) -> set[tuple[int, int]]:
    rows = db.query(models.DuplicatePlayerResolution).filter_by(tournament_id=tournament_id).all()
    return {player_pair(row.left_player_id, row.right_player_id) for row in rows}


def find_duplicate_pairs(
    players: Iterable[models.TournamentPlayer],
    resolved: set[tuple[int, int]] | None = None,
) -> list[DuplicatePair]:
    """Same-squad records with a matching name or USBC number, skipping pairs marked "keep both"."""
    resolved = resolved or set()
    ordered = sorted(players, key=lambda player: player.id)
    pairs: list[DuplicatePair] = []
    for index, left in enumerate(ordered):
        for right in ordered[index + 1:]:
            if left.squad_id != right.squad_id:
                continue
            if player_pair(left.id, right.id) in resolved:
                continue
            left_usbc, right_usbc = _normalized_usbc(left), _normalized_usbc(right)
            same_usbc = bool(left_usbc and right_usbc and left_usbc == right_usbc)
            same_name = _normalized_name(left) == _normalized_name(right)
            if same_usbc or same_name:
                pairs.append(DuplicatePair(left=left, right=right, same_usbc=same_usbc))
    return pairs
