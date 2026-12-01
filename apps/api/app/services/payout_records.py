"""
Saved payout records: the single place payouts are calculated, stored,
cleared and read back.

Workflow (decided 2026-11-30):
- Payouts are calculated and saved when scores are locked ("Calculate
  payouts" on the Scores page). There is no unsaved preview.
- Every payout screen (Payouts page, per-bowler winnings, Final review,
  exports) reads the saved rows.
- Unlocking scores clears the saved payouts until they are calculated again.
- 1st and 2nd are paid the fixed Bracket Settings amounts; the house keeps
  the rest of each bracket, including any shortfall from an unfilled bracket.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from datetime import UTC, datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from ..core import models
from ..core.bracket_programs import normalize_bracket_programs
from ..core.money import money_decimal, money_float
from .bracket_persistence_simple import load_generated_brackets
from .payouts import (
    DEFAULT_ENTRY_FEES,
    calculate_tournament_payouts,
    prize_structure_from_settings,
)
from .tournament_audit import record_tournament_event
from .tournament_lifecycle import advance_status
from app.core.utc import utc_isoformat

logger = logging.getLogger(__name__)

NOT_CALCULATED_DETAIL = "Payouts have not been calculated"


class PayoutSaveError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def get_entry_fees(
    db: Session,
    tournament_id: int,
    scratch_fee: Optional[float] = None,
    handicap_fee: Optional[float] = None,
) -> Dict[str, float]:
    """Resolve entry fees: explicit params > tournament BracketSettings > global defaults."""
    bracket_settings = db.query(models.BracketSettings).filter(
        models.BracketSettings.tournament_id == tournament_id
    ).first()

    fallback_entry_fee = None
    if bracket_settings and bracket_settings.cost_per_bracket is not None:
        fallback_entry_fee = float(bracket_settings.cost_per_bracket)

    resolved_fees: Dict[str, float] = {
        "scratch": scratch_fee if scratch_fee is not None else DEFAULT_ENTRY_FEES["scratch"],
        "handicap": handicap_fee if handicap_fee is not None else DEFAULT_ENTRY_FEES["handicap"],
    }

    if fallback_entry_fee is not None:
        resolved_fees["scratch"] = scratch_fee if scratch_fee is not None else fallback_entry_fee
        resolved_fees["handicap"] = handicap_fee if handicap_fee is not None else fallback_entry_fee

    if bracket_settings:
        programs = normalize_bracket_programs(bracket_settings.bracket_programs, fallback_entry_fee)
        for program in programs:
            key = str(program.get("key") or "").strip().lower()
            if not key:
                continue
            entry_fee = program.get("entry_fee")
            if entry_fee is not None:
                resolved_fees[key] = float(entry_fee)

    return resolved_fees


def compute_payouts(
    db: Session,
    tournament_id: int,
    squad_id: Optional[int],
    *,
    scratch_fee: Optional[float] = None,
    handicap_fee: Optional[float] = None,
    house_percentage: float = 0.0,
) -> tuple[Optional[dict[str, Any]], Dict[str, float]]:
    """Calculate payouts for one squad's active brackets. Returns (payout_data or None, entry_fees)."""
    entry_fees = get_entry_fees(db, tournament_id, scratch_fee, handicap_fee)
    brackets_data = load_generated_brackets(db, tournament_id, squad_id)
    if not brackets_data:
        return None, entry_fees
    settings = db.query(models.BracketSettings).filter(
        models.BracketSettings.tournament_id == tournament_id
    ).first()
    prize_structure = prize_structure_from_settings(settings)
    payout_data = calculate_tournament_payouts(
        brackets_data,
        entry_fees,
        house_percentage,
        prize_structure=prize_structure,
    )
    return payout_data, entry_fees


def _squad_filter(column, squad_id: Optional[int]):
    return column == squad_id if squad_id is not None else column.is_(None)


def _delete_payout_rows(db: Session, tournament_id: int, squad_id: Optional[int] | Any = ...) -> None:
    """Delete winner/payout rows, detaching adjustment history first (FK)."""
    payout_query = db.query(models.BracketPayout).filter(models.BracketPayout.tournament_id == tournament_id)
    winner_query = db.query(models.BracketWinner).filter(models.BracketWinner.tournament_id == tournament_id)
    if squad_id is not ...:
        payout_query = payout_query.filter(_squad_filter(models.BracketPayout.squad_id, squad_id))
        winner_query = winner_query.filter(_squad_filter(models.BracketWinner.squad_id, squad_id))
    payout_ids = [row.id for row in payout_query.with_entities(models.BracketPayout.id).all()]
    if payout_ids:
        db.query(models.PayoutAdjustment).filter(
            models.PayoutAdjustment.payout_id.in_(payout_ids)
        ).update({"payout_id": None}, synchronize_session=False)
    payout_query.delete(synchronize_session=False)
    winner_query.delete(synchronize_session=False)


def _store_winner_rows(
    db: Session,
    tournament_id: int,
    squad_id: Optional[int],
    payout_data: Dict[str, Any],
    current_time: str,
) -> int:
    _delete_payout_rows(db, tournament_id, squad_id)

    groups = payout_data.get("bracket_groups") or [
        {"brackets": payout_data.get("scratch_brackets", [])},
        {"brackets": payout_data.get("handicap_brackets", [])},
    ]
    snapshot_record = db.query(models.BracketSnapshot).filter(
        models.BracketSnapshot.tournament_id == tournament_id,
        _squad_filter(models.BracketSnapshot.squad_id, squad_id),
        models.BracketSnapshot.is_current.is_(True),
    ).order_by(models.BracketSnapshot.created_at.desc()).first()
    snapshot_id = snapshot_record.id if snapshot_record else None

    total_saved = 0
    for group in groups:
        for bracket_data in group.get("brackets") or []:
            prize_pool = float(bracket_data["prize_pool"])
            for winner_data in bracket_data["winners"]:
                total_saved += 1
                winner = models.BracketWinner(
                    tournament_id=tournament_id,
                    squad_id=squad_id,
                    bracket_snapshot_id=snapshot_id,
                    player_id=winner_data.get("player_id") or 0,
                    bracket_group_key=bracket_data["bracket_type"],
                    bracket_label=bracket_data["bracket_name"],
                    placement=winner_data["place"],
                    placement_text=winner_data["position"],
                    player_name=winner_data["player_name"],
                    winning_score=winner_data.get("score"),
                    created_at=current_time,
                )
                db.add(winner)
                db.flush()
                db.add(models.BracketPayout(
                    tournament_id=tournament_id,
                    squad_id=squad_id,
                    bracket_snapshot_id=snapshot_id,
                    bracket_winner_id=winner.id,
                    player_id=winner_data.get("player_id") or 0,
                    bracket_group_key=bracket_data["bracket_type"],
                    bracket_label=bracket_data["bracket_name"],
                    placement=winner_data["place"],
                    player_name=winner_data["player_name"],
                    prize_pool_total=prize_pool,
                    payout_percentage=winner_data["payout_percentage"],
                    payout_amount=float(winner_data["payout_amount"]),
                    entry_fee=winner_data.get("entry_fee", 0.0),
                    bracket_size=bracket_data["bracket_size"],
                    is_paid=False,
                    notes="split_pot" if winner_data.get("split_pot") else None,
                    created_at=current_time,
                    updated_at=current_time,
                ))
    return total_saved


def save_payouts(
    db: Session,
    tournament_id: int,
    squad_id: Optional[int],
    user: models.User,
    *,
    scratch_fee: Optional[float] = None,
    handicap_fee: Optional[float] = None,
    house_percentage: float = 0.0,
) -> models.TournamentPayoutSummary:
    """
    Calculate and store payouts for one squad. Does not commit.
    Raises PayoutSaveError when there are no brackets or payouts are finalized.
    """
    payout_data, entry_fees = compute_payouts(
        db, tournament_id, squad_id,
        scratch_fee=scratch_fee, handicap_fee=handicap_fee, house_percentage=house_percentage,
    )
    if not payout_data:
        raise PayoutSaveError(404, "No brackets found for this tournament")
    if payout_data.get("error"):
        raise PayoutSaveError(500, "Failed to calculate payouts")

    existing_summary = db.query(models.TournamentPayoutSummary).filter(
        models.TournamentPayoutSummary.tournament_id == tournament_id,
        _squad_filter(models.TournamentPayoutSummary.squad_id, squad_id),
    ).first()
    if existing_summary and existing_summary.is_finalized:
        raise PayoutSaveError(400, "Payouts already finalized for this tournament")

    current_time = datetime.now(UTC).isoformat()
    total_winners = len(payout_data.get("winners_by_bracket", []))
    summary = existing_summary or models.TournamentPayoutSummary(
        tournament_id=tournament_id,
        squad_id=squad_id,
        created_at=current_time,
        updated_at=current_time,
    )
    summary.updated_at = current_time
    summary.total_prize_pool = payout_data.get("total_prize_pool", 0)
    summary.total_scratch_pool = payout_data.get("total_scratch_pool", 0)
    summary.total_handicap_pool = payout_data.get("total_handicap_pool", 0)
    summary.total_paid_out = 0.0
    summary.total_unpaid = payout_data.get("total_prize_pool", 0)
    summary.scratch_brackets_count = len(payout_data.get("scratch_brackets", []))
    summary.handicap_brackets_count = len(payout_data.get("handicap_brackets", []))
    summary.scratch_entry_fee = entry_fees["scratch"]
    summary.handicap_entry_fee = entry_fees["handicap"]
    summary.house_percentage = payout_data.get("house_percentage", 0.0)
    # Per-bracket house take (fixed amounts: collected - 1st - 2nd).
    summary.house_amount = payout_data.get("house_take", 0.0)
    summary.total_winners = total_winners
    summary.calculated_at = datetime.now(timezone.utc)
    summary.calculated_by_user_id = user.id
    if not existing_summary:
        db.add(summary)
    db.flush()

    _store_winner_rows(db, tournament_id, squad_id, payout_data, current_time)

    record_tournament_event(
        db,
        tournament_id=tournament_id,
        event_type="payouts.calculated",
        user=user,
        summary="Calculated and saved tournament payouts",
        after_values={
            "total_prize_pool": summary.total_prize_pool,
            "house_amount": summary.house_amount,
            "total_winners": total_winners,
            "squad_id": squad_id,
        },
        entity_type="payout_summary",
        entity_id=summary.id,
    )
    advance_status(db, tournament_id, "payout_review")
    return summary


def save_payouts_for_locked_scores(db: Session, tournament_id: int, user: models.User) -> List[models.TournamentPayoutSummary]:
    """Save payouts for every squad with active brackets. Skips finalized squads. Does not commit."""
    squad_ids = {
        row[0]
        for row in db.query(models.BracketSnapshot.squad_id).filter(
            models.BracketSnapshot.tournament_id == tournament_id,
            models.BracketSnapshot.is_active.is_(True),
        ).distinct().all()
    }
    saved = []
    for squad_id in sorted(squad_ids, key=lambda value: (value is not None, value or 0)):
        try:
            saved.append(save_payouts(db, tournament_id, squad_id, user))
        except PayoutSaveError as error:
            logger.info("Skipped payout save for tournament %s squad %s: %s", tournament_id, squad_id, error.detail)
    return saved


def clear_saved_payouts(db: Session, tournament_id: int) -> int:
    """Remove all saved payouts for a tournament. Does not commit. Returns summaries removed."""
    _delete_payout_rows(db, tournament_id)
    return db.query(models.TournamentPayoutSummary).filter(
        models.TournamentPayoutSummary.tournament_id == tournament_id
    ).delete(synchronize_session=False)


def build_saved_payout_view(db: Session, tournament: models.Tournament, squad_id: Optional[int]) -> Optional[dict[str, Any]]:
    """Payouts page data built only from saved rows. None when payouts were never calculated."""
    tournament_id = tournament.id
    summary = db.query(models.TournamentPayoutSummary).filter(
        models.TournamentPayoutSummary.tournament_id == tournament_id,
        _squad_filter(models.TournamentPayoutSummary.squad_id, squad_id),
    ).first()
    if not summary:
        return None

    rows = db.query(models.BracketPayout, models.BracketWinner).join(
        models.BracketWinner, models.BracketWinner.id == models.BracketPayout.bracket_winner_id
    ).filter(
        models.BracketPayout.tournament_id == tournament_id,
        _squad_filter(models.BracketPayout.squad_id, squad_id),
    ).order_by(models.BracketPayout.id).all()

    settings = db.query(models.BracketSettings).filter(
        models.BracketSettings.tournament_id == tournament_id
    ).first()
    program_names = {
        program["key"]: program["name"]
        for program in normalize_bracket_programs(getattr(settings, "bracket_programs", None), None)
    }
    program_order = list(program_names)

    brackets: "OrderedDict[tuple[str, str], dict[str, Any]]" = OrderedDict()
    winners_by_bracket: list[dict[str, Any]] = []
    for payout, winner in rows:
        key = (payout.bracket_group_key, payout.bracket_label)
        bracket = brackets.setdefault(key, {
            "bracket_name": payout.bracket_label,
            "bracket_type": payout.bracket_group_key,
            "bracket_size": payout.bracket_size,
            "prize_pool": money_float(payout.prize_pool_total),
            "winners": [],
            "status": "completed",
        })
        entry = {
            "id": payout.id,
            "place": payout.placement,
            "position": winner.placement_text,
            "player_name": payout.player_name,
            "player_id": payout.player_id,
            "score": winner.winning_score,
            "bracket_type": payout.bracket_group_key,
            "bracket_name": payout.bracket_label,
            "payout_percentage": payout.payout_percentage,
            "payout_amount": money_float(payout.payout_amount),
            "prize_pool_total": money_float(payout.prize_pool_total),
            "split_pot": payout.notes == "split_pot",
            "is_paid": bool(payout.is_paid),
        }
        bracket["winners"].append(entry)
        winners_by_bracket.append(entry)

    grouped: "OrderedDict[str, list[dict[str, Any]]]" = OrderedDict()
    for (group_key, _label), bracket in brackets.items():
        grouped.setdefault(group_key, []).append(bracket)

    program_summaries = []
    total_distributed = Decimal("0")
    for group_key, group_brackets in grouped.items():
        distributed = sum(
            (money_decimal(w["payout_amount"]) for b in group_brackets for w in b["winners"]),
            start=Decimal("0"),
        )
        total_distributed += distributed
        program_summaries.append({
            "key": group_key,
            "name": program_names.get(group_key, group_key.replace("_", " ").title()),
            "display_order": program_order.index(group_key) + 1 if group_key in program_order else 99,
            "scoring_mode": group_key,
            "total_brackets": len(group_brackets),
            "total_winners": sum(len(b["winners"]) for b in group_brackets),
            "total_prize_pool": money_float(distributed),
        })
    program_summaries.sort(key=lambda item: item["display_order"])

    from .side_pots import calculate_side_pot_accounting  # local import keeps module load light

    entry_fees = get_entry_fees(db, tournament_id)
    return {
        "calculated": True,
        "calculated_at": utc_isoformat(summary.calculated_at),
        "is_finalized": bool(summary.is_finalized),
        "scratch_brackets": grouped.get("scratch", []),
        "handicap_brackets": grouped.get("handicap", []),
        "bracket_groups": [
            {"key": key, "name": program_names.get(key, key.replace("_", " ").title()), "brackets": value}
            for key, value in grouped.items()
        ],
        "total_prize_pool": money_float(total_distributed),
        "total_scratch_pool": summary.total_scratch_pool,
        "total_handicap_pool": summary.total_handicap_pool,
        "house_take": money_float(summary.house_amount or 0),
        "program_summaries": program_summaries,
        "winners_by_bracket": winners_by_bracket,
        "side_pots": calculate_side_pot_accounting(db, tournament_id, squad_id),
        # Bowlers in this squad who still owe money (or have a credit). The Payouts page
        # takes what a winner owes out of their winnings.
        "balances_by_player": _nonzero_balances(db, tournament_id, squad_id),
        "validation": {
            "is_valid": True,
            "errors": [],
            "warnings": [],
            "total_distributed": money_float(total_distributed),
            "total_collected": money_float(total_distributed),
        },
        "tournament_info": {
            "id": tournament_id,
            "name": tournament.name,
            "squad_id": squad_id,
            "entry_fees": entry_fees,
            "house_percentage": summary.house_percentage or 0.0,
        },
    }


def _nonzero_balances(db: Session, tournament_id: int, squad_id: Optional[int]) -> Dict[str, float]:
    from .bowler_balances import player_balances  # local import avoids a cycle through side_pots

    return {
        str(item.player_id): item.balance
        for item in player_balances(db, tournament_id, squad_id)
        if abs(item.balance) > 0.009
    }


def saved_winnings_by_player(db: Session, tournament_id: int, squad_id: Optional[int]) -> Dict[int, List[models.BracketPayout]]:
    rows = db.query(models.BracketPayout).filter(
        models.BracketPayout.tournament_id == tournament_id,
        _squad_filter(models.BracketPayout.squad_id, squad_id),
    ).all()
    by_player: Dict[int, List[models.BracketPayout]] = {}
    for row in rows:
        by_player.setdefault(row.player_id, []).append(row)
    return by_player


def refresh_saved_payouts(db: Session, tournament_id: int, user: models.User) -> bool:
    """
    Recalculate saved payouts after a change that affects the money (for example
    Bracket Settings). Only runs when payouts are already saved and none are
    finalized; otherwise leaves things alone. Commits on success.
    """
    summaries = db.query(models.TournamentPayoutSummary).filter(
        models.TournamentPayoutSummary.tournament_id == tournament_id
    ).all()
    if not summaries or any(summary.is_finalized for summary in summaries):
        return False
    try:
        save_payouts_for_locked_scores(db, tournament_id, user)
        db.commit()
        return True
    except Exception:
        db.rollback()
        logger.exception("Failed to refresh saved payouts for tournament %s", tournament_id)
        return False
