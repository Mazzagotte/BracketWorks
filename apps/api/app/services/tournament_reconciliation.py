from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..core import models
from ..core.money import money_decimal, money_float
from .bowler_balances import balance_totals, player_balances
from .payout_records import get_entry_fees
from .side_pots import calculate_side_pot_accounting


def _bracket_count(payload: dict | None) -> int:
    if not isinstance(payload, dict):
        return 0
    groups = payload.get("bracket_groups")
    if isinstance(groups, list):
        return sum(len(group.get("brackets") or []) for group in groups if isinstance(group, dict))
    return sum(len(payload.get(key) or []) for key in ("scratch_brackets", "handicap_brackets"))


def _refunds_owed(payload: dict | None, entry_fees: dict[str, float]) -> tuple[int, Decimal]:
    """Bracket entries bought but not placed in a bracket; handed back to the bowler."""
    if not isinstance(payload, dict):
        return 0, Decimal("0")
    groups = payload.get("bracket_groups")
    if not isinstance(groups, list) or not groups:
        summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else payload
        groups = [
            {"key": "scratch", "refund_entries": summary.get("scratch_refund_entries", 0)},
            {"key": "handicap", "refund_entries": summary.get("handicap_refund_entries", 0)},
        ]
    count = 0
    amount = Decimal("0")
    for group in groups:
        if not isinstance(group, dict):
            continue
        refunds = int(group.get("refund_entries") or 0)
        if refunds <= 0:
            continue
        key = str(group.get("key") or "").lower()
        fee = entry_fees.get(key, entry_fees.get("scratch", 0))
        count += refunds
        amount += money_decimal(fee) * refunds
    return count, amount


def build_final_reconciliation(db: Session, tournament_id: int) -> dict:
    tournament = db.get(models.Tournament, tournament_id)
    players = db.query(models.TournamentPlayer).filter(models.TournamentPlayer.tournament_id == tournament_id).all()
    entry_count = len(players)
    missing_averages = sum(1 for player in players if not player.average or player.average <= 0)
    # Brackets plus side pots, so partial payments and overpayments are counted too.
    balances = player_balances(db, tournament_id, players=players)
    money_owed = balance_totals(balances)
    unpaid_entries = money_owed["owing_count"]
    resolved_pairs = {
        tuple(sorted((row.left_player_id, row.right_player_id)))
        for row in db.query(models.DuplicatePlayerResolution).filter_by(tournament_id=tournament_id).all()
    }
    duplicate_players = 0
    for index, left in enumerate(players):
        for right in players[index + 1:]:
            if tuple(sorted((left.id, right.id))) in resolved_pairs:
                continue
            same_name = " ".join(left.full_name.lower().split()) == " ".join(right.full_name.lower().split())
            same_usbc = bool(left.usbc_number and right.usbc_number and str(left.usbc_number).strip().lower() == str(right.usbc_number).strip().lower())
            if same_name or same_usbc:
                duplicate_players += 1

    snapshots = db.query(models.BracketSnapshot).filter(
        models.BracketSnapshot.tournament_id == tournament_id,
        models.BracketSnapshot.is_current.is_(True),
    ).all()
    bracket_count = sum(_bracket_count(snapshot.payload) for snapshot in snapshots)
    # Brackets are generated per squad, so compare each squad's headcount to that squad's players.
    players_by_squad: dict = {}
    for player in players:
        players_by_squad[player.squad_id] = players_by_squad.get(player.squad_id, 0) + 1
    bracket_mismatch = any(
        snapshot.player_count is not None
        and snapshot.player_count != (players_by_squad.get(snapshot.squad_id, 0) if snapshot.squad_id is not None else entry_count)
        for snapshot in snapshots
    )
    entry_fees = get_entry_fees(db, tournament_id)
    refund_entries = 0
    refunds_owed_decimal = money_decimal(0)
    for snapshot in snapshots:
        count, amount = _refunds_owed(snapshot.payload, entry_fees)
        refund_entries += count
        refunds_owed_decimal += amount

    complete_scores = db.query(func.count(models.PlayerScore.id)).filter(
        models.PlayerScore.tournament_id == tournament_id,
        models.PlayerScore.game1_scratch.isnot(None),
        models.PlayerScore.game2_scratch.isnot(None),
        models.PlayerScore.game3_scratch.isnot(None),
    ).scalar() or 0
    side_pots = calculate_side_pot_accounting(db, tournament_id)
    # Ties are split evenly between the tied bowlers, so only incomplete side pots block.
    side_pot_warnings = [row["name"] for row in side_pots["summaries"] if row["status"] == "pending"]
    summaries = db.query(models.TournamentPayoutSummary).filter(
        models.TournamentPayoutSummary.tournament_id == tournament_id
    ).all()
    collected_decimal = sum((money_decimal(player.amount_paid) for player in players), start=money_decimal(0))
    bracket_payouts_decimal = sum((money_decimal(summary.total_prize_pool) for summary in summaries), start=money_decimal(0))
    bracket_house_decimal = sum((money_decimal(summary.house_fee_amount) for summary in summaries), start=money_decimal(0))
    side_pot_house_decimal = money_decimal(side_pots.get("house_take"))
    house_retained_decimal = bracket_house_decimal + side_pot_house_decimal
    side_pot_payouts_decimal = money_decimal(side_pots.get("total_pool"))
    expected_payout_decimal = bracket_payouts_decimal + side_pot_payouts_decimal
    difference_decimal = collected_decimal - expected_payout_decimal - house_retained_decimal - refunds_owed_decimal
    # Money still owed lowers what was collected; credits raise it. Whatever is left over
    # after those two is a real mismatch between collections and payouts.
    owed_decimal = money_decimal(money_owed["owed"])
    credits_decimal = money_decimal(money_owed["credits"])
    unexplained_decimal = difference_decimal + owed_decimal - credits_decimal
    collected = money_float(collected_decimal)
    bracket_payouts = money_float(bracket_payouts_decimal)
    house_retained = money_float(house_retained_decimal)
    side_pot_payouts = money_float(side_pot_payouts_decimal)
    expected_payout = money_float(expected_payout_decimal)
    difference = money_float(difference_decimal)
    unexplained = money_float(unexplained_decimal)
    refunds_owed = money_float(refunds_owed_decimal)

    blocking_errors: list[str] = []
    warnings: list[str] = []
    if entry_count == 0: blocking_errors.append("No tournament entries")
    if missing_averages: blocking_errors.append(f"{missing_averages} missing averages")
    if unpaid_entries:
        warnings.append(
            f"{unpaid_entries} {'bowler owes' if unpaid_entries == 1 else 'bowlers owe'} "
            f"${money_owed['owed']:,.2f}"
        )
    if money_owed["credit_count"]:
        warnings.append(
            f"{money_owed['credit_count']} {'bowler has' if money_owed['credit_count'] == 1 else 'bowlers have'} "
            f"a credit: refund ${money_owed['credits']:,.2f}"
        )
    if duplicate_players: blocking_errors.append(f"{duplicate_players} possible duplicate players")
    if bracket_count == 0: blocking_errors.append("Brackets have not been generated")
    if bracket_mismatch: blocking_errors.append("Entries no longer match generated brackets")
    if complete_scores < entry_count: blocking_errors.append(f"{entry_count - complete_scores} incomplete score records")
    if not summaries: blocking_errors.append("Payouts have not been calculated")
    if side_pot_warnings: blocking_errors.append("Unresolved side pots: " + ", ".join(side_pot_warnings))
    if abs(unexplained) > 0.009:
        sign = "-" if unexplained < 0 else ""
        blocking_errors.append(f"Collections and payouts don't match by {sign}${abs(unexplained):,.2f}")
    if refund_entries:
        warnings.append(f"{refund_entries} bracket {'entry' if refund_entries == 1 else 'entries'} could not be placed: refund ${refunds_owed:,.2f} to bowlers")
    if not tournament.is_public: warnings.append("Public results are not enabled")

    return {
        "tournament_id": tournament_id,
        "entries": {"count": entry_count, "missing_averages": missing_averages, "unpaid": unpaid_entries, "duplicates": duplicate_players},
        "brackets": {"count": bracket_count, "generated": bracket_count > 0, "entries_match": not bracket_mismatch},
        "scores": {"complete": complete_scores, "total": entry_count, "all_complete": entry_count > 0 and complete_scores >= entry_count, "locked": tournament.scores_locked},
        "side_pots": {"total_pool": side_pot_payouts, "unresolved": side_pot_warnings},
        "payouts": {"calculated": bool(summaries), "collected": collected, "bracket_payouts": bracket_payouts, "side_pot_payouts": side_pot_payouts, "expected_payout": expected_payout, "house_retained": house_retained,
                    "bracket_house": money_float(bracket_house_decimal), "side_pot_house": money_float(side_pot_house_decimal),
                    "refunds_owed": refunds_owed, "refund_entries": refund_entries, "difference": difference,
                    "owed_by_bowlers": money_owed["owed"], "owing_bowlers": money_owed["owing_count"],
                    "credits_to_refund": money_owed["credits"], "credit_bowlers": money_owed["credit_count"],
                    "unexplained_difference": unexplained},
        "public_results_ready": bool(tournament.is_public and complete_scores >= entry_count and entry_count > 0),
        "warnings": warnings,
        "blocking_errors": blocking_errors,
        "ready_to_finalize": len(blocking_errors) == 0,
    }
