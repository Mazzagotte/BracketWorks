"""
Payout management API endpoints for tournament winner tracking and prize distribution.
"""

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from typing import Optional, Dict, Any
import logging
from datetime import datetime, timezone
from decimal import Decimal

from ..deps import SessionLocal, get_db, get_current_user
from ...services.tournament_audit import record_tournament_event
from ...core import models
from ...core.money import money_decimal, money_float
from ...core.async_jobs import job_store, to_dict
from ...core.idempotency import IdempotencyReplay, begin_request, complete_request, fail_request
from ...core.schemas import UserOut
from ...services.payouts import get_tournament_winners_summary
from ...services.bracket_persistence_simple import load_generated_brackets
from ...services.tournament_access import verify_owned_tournament_access
from ...services.tournament_snapshots import create_restore_point
from ...services.payout_records import (
    NOT_CALCULATED_DETAIL,
    PayoutSaveError,
    build_saved_payout_view,
    save_payouts,
    saved_winnings_by_player,
)

router = APIRouter()
logger = logging.getLogger(__name__)


class PayoutAdjustmentRequest(BaseModel):
    new_amount: Decimal = Field(ge=0, le=1_000_000, max_digits=12, decimal_places=2)
    reason: str = Field(min_length=1, max_length=1000)


class PayoutReopenRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Saved payouts (the only way to read payout amounts)
# ---------------------------------------------------------------------------
# There is deliberately no unsaved "calculate" preview. Payouts are calculated
# and saved when scores are locked (POST /scores/{id}/lock), and every screen
# reads the saved rows.

@router.get("/saved/{tournament_id}")
def get_saved_payouts_endpoint(
    tournament_id: int,
    squad_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Saved payouts for the Payouts page. 404 until Calculate payouts has run."""
    tournament = verify_owned_tournament_access(
        db,
        tournament_id,
        current_user,
        permission="view",
        forbidden_detail="Access denied",
    )
    view = build_saved_payout_view(db, tournament, squad_id)
    if view is None:
        raise HTTPException(status_code=404, detail=NOT_CALCULATED_DETAIL)
    return view


# ---------------------------------------------------------------------------
# Winners summary
# ---------------------------------------------------------------------------

@router.get("/winners/{tournament_id}")
def get_tournament_winners_endpoint(
    tournament_id: int,
    squad_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_user),
):
    """Get summary of all winners for a tournament."""
    try:
        tournament = verify_owned_tournament_access(
            db,
            tournament_id,
            current_user,
            permission="view",
            forbidden_detail="Access denied",
        )
        brackets_data = load_generated_brackets(db, tournament_id, squad_id)
        if not brackets_data:
            raise HTTPException(status_code=404, detail="No brackets found for this tournament")

        winners_summary = get_tournament_winners_summary(brackets_data)
        winners_summary["tournament_info"] = {
            "id": tournament_id, "name": tournament.name, "squad_id": squad_id
        }
        return winners_summary

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting tournament winners: {e}")
        raise HTTPException(status_code=500, detail="Unable to load payout winners")


# ---------------------------------------------------------------------------
# Live entries  (no saved PayoutSummary required)
# ---------------------------------------------------------------------------

@router.get("/live-entries/{tournament_id}")
def get_live_entry_analysis(
    tournament_id: int,
    squad_id:         Optional[int]   = None,
    scratch_fee:      Optional[float] = Query(None),
    handicap_fee:     Optional[float] = Query(None),
    house_percentage: float           = Query(0.0),
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_user),
):
    """
    Per-bowler entry counts (from the brackets) and winnings (from saved payouts only).
    Winnings stay at zero until Calculate payouts has saved them.
    """
    try:
        tournament = verify_owned_tournament_access(
            db,
            tournament_id,
            current_user,
            permission="view",
            forbidden_detail="Access denied",
        )
        bowlers_query = db.query(models.Bowler).filter(
            models.Bowler.tournament_id == tournament_id
        )
        if squad_id:
            bowlers_query = bowlers_query.filter(models.Bowler.squad_id == squad_id)
        bowlers = bowlers_query.all()

        entries: Dict[int, Dict[str, Any]] = {}
        for b in bowlers:
            entries[b.id] = {
                "id":   b.id,
                "name": b.name,
                "scratch_brackets_entered":  0,
                "handicap_brackets_entered": 0,
                "total_brackets_entered":    0,
                "scratch_brackets_won":      0,
                "handicap_brackets_won":     0,
                "total_brackets_won":        0,
                "total_amount_won":          0.0,
                "scratch_amount_won":        0.0,
                "handicap_amount_won":       0.0,
                "placement_details":         [],
            }

        brackets_data = load_generated_brackets(db, tournament_id, squad_id)
        if not brackets_data:
            return {
                "tournament_info": {"id": tournament_id, "name": tournament.name, "squad_id": squad_id},
                "entries": [],
                "summary": {
                    "total_players": 0,
                    "total_scratch_entries": 0,
                    "total_handicap_entries": 0,
                    "total_amount_distributed": 0.0,
                    "average_per_player": 0.0,
                },
            }

        # Entry counts come from the brackets; winnings only from saved payouts.
        for group in brackets_data.get("bracket_groups") or [
            {"key": "scratch", "brackets": brackets_data.get("scratch_brackets", [])},
            {"key": "handicap", "brackets": brackets_data.get("handicap_brackets", [])},
        ]:
            group_type = "scratch" if str(group.get("key") or "").lower() == "scratch" else "handicap"
            for bracket in group.get("brackets") or []:
                if not bracket.get("rounds"):
                    continue
                for match in bracket["rounds"][0].get("matches", []):
                    for name_key, id_key in (("playerA", "playerA_id"), ("playerB", "playerB_id")):
                        pid = match.get(id_key)
                        if match.get(name_key) and match.get(name_key) != "BYE" and pid in entries:
                            entries[pid][f"{group_type}_brackets_entered"] += 1

        for pid, payouts in saved_winnings_by_player(db, tournament_id, squad_id).items():
            if pid not in entries:
                continue
            for payout in payouts:
                group_type = "scratch" if payout.bracket_group_key == "scratch" else "handicap"
                amount = money_float(payout.payout_amount)
                entries[pid][f"{group_type}_brackets_won"] += 1
                entries[pid][f"{group_type}_amount_won"] += amount
                suffix = {1: "st", 2: "nd", 3: "rd"}.get(payout.placement, "th")
                entries[pid]["placement_details"].append({
                    "bracket_name": payout.bracket_label,
                    "bracket_type": payout.bracket_group_key,
                    "placement": payout.placement,
                    "placement_text": f"{payout.placement}{suffix}",
                    "amount_won": amount,
                })

        entries_list = []
        for entry in entries.values():
            entry['total_brackets_entered'] = (
                entry['scratch_brackets_entered'] + entry['handicap_brackets_entered']
            )
            entry['total_brackets_won'] = (
                entry['scratch_brackets_won'] + entry['handicap_brackets_won']
            )
            entry['total_amount_won'] = round(
                entry['scratch_amount_won'] + entry['handicap_amount_won'], 2
            )
            entries_list.append(entry)

        entries_list.sort(key=lambda x: x['total_amount_won'], reverse=True)

        total_distributed = sum(e['total_amount_won'] for e in entries_list)
        summary = {
            "total_players":            len(entries_list),
            "total_scratch_entries":    sum(e['scratch_brackets_entered'] for e in entries_list),
            "total_handicap_entries":   sum(e['handicap_brackets_entered'] for e in entries_list),
            "total_amount_distributed": round(total_distributed, 2),
            "average_per_player":       round(total_distributed / len(entries_list), 2) if entries_list else 0.0,
        }

        return {
            "tournament_info": {"id": tournament_id, "name": tournament.name, "squad_id": squad_id},
            "entries": entries_list,
            "summary": summary,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in live entry analysis: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Unable to analyze payout entries")


# ---------------------------------------------------------------------------
# Save payouts
# ---------------------------------------------------------------------------

@router.post("/save/{tournament_id}")
def save_tournament_payouts_endpoint(
    tournament_id: int,
    squad_id:         Optional[int]   = None,
    scratch_fee:      Optional[float] = Query(None),
    handicap_fee:     Optional[float] = Query(None),
    house_percentage: float           = Query(0.0),
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Save calculated payouts and winners to database for record keeping."""
    if house_percentage < 0 or house_percentage > 100:
        raise HTTPException(status_code=400, detail="House percentage must be between 0 and 100")

    try:
        idempotency_record = None
        if idempotency_key:
            replay_or_record = begin_request(
                db,
                endpoint_scope="payouts:save",
                idempotency_key=idempotency_key,
                request_payload={
                    "tournament_id": tournament_id,
                    "squad_id": squad_id,
                    "scratch_fee": scratch_fee,
                    "handicap_fee": handicap_fee,
                    "house_percentage": house_percentage,
                },
                user_id=current_user.id,
            )
            if isinstance(replay_or_record, IdempotencyReplay):
                return JSONResponse(status_code=replay_or_record.status_code, content=replay_or_record.response_body)
            idempotency_record = replay_or_record

        tournament = verify_owned_tournament_access(
            db,
            tournament_id,
            current_user,
            permission="manage_payouts",
            forbidden_detail="Access denied",
        )
        try:
            payout_summary = save_payouts(
                db, tournament_id, squad_id, current_user,
                scratch_fee=scratch_fee, handicap_fee=handicap_fee, house_percentage=house_percentage,
            )
            db.commit()
            response_body = {
                "status":  "success",
                "message": "Payouts saved successfully",
                "summary": {
                    "total_prize_pool": payout_summary.total_prize_pool,
                    "house_take":       payout_summary.house_amount,
                    "total_winners":    payout_summary.total_winners,
                }
            }

            if idempotency_record:
                complete_request(db, idempotency_record, status_code=200, response_body=response_body)
                db.commit()

            return response_body

        except PayoutSaveError as save_error:
            db.rollback()
            raise HTTPException(status_code=save_error.status_code, detail=save_error.detail)
        except Exception as save_error:
            db.rollback()
            logger.error(f"Error during payout save transaction: {save_error}", exc_info=True)
            if idempotency_record:
                fail_request(db, idempotency_record)
                db.commit()
            raise HTTPException(status_code=500, detail="Failed to save payouts - transaction rolled back")

    except HTTPException:
        if 'idempotency_record' in locals() and idempotency_record is not None:
            fail_request(db, idempotency_record)
            db.commit()
        raise
    except Exception as e:
        logger.error(f"Error saving tournament payouts: {e}", exc_info=True)
        if 'idempotency_record' in locals() and idempotency_record is not None:
            fail_request(db, idempotency_record)
            db.commit()
        raise HTTPException(status_code=500, detail="Failed to save payouts")


@router.post("/save/{tournament_id}/async")
def save_tournament_payouts_async(
    tournament_id: int,
    background_tasks: BackgroundTasks,
    squad_id: Optional[int] = None,
    scratch_fee: Optional[float] = Query(None),
    handicap_fee: Optional[float] = Query(None),
    house_percentage: float = Query(0.0),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """Queue payout save and return a job handle for polling."""
    verify_owned_tournament_access(
        db,
        tournament_id,
        current_user,
        permission="manage_payouts",
        forbidden_detail="Access denied",
    )
    job = job_store.create(
        "payouts.save",
        owner_user_id=current_user.id,
        tournament_id=tournament_id,
    )
    actor_user_id = current_user.id

    def _run_job() -> dict:
        db = SessionLocal()
        try:
            actor_user = db.query(models.User).filter(models.User.id == actor_user_id).first()
            if not actor_user:
                raise RuntimeError("Job owner no longer exists")
            return save_tournament_payouts_endpoint(
                tournament_id=tournament_id,
                squad_id=squad_id,
                scratch_fee=scratch_fee,
                handicap_fee=handicap_fee,
                house_percentage=house_percentage,
                idempotency_key=None,
                db=db,
                current_user=actor_user,
            )
        finally:
            db.close()

    background_tasks.add_task(job_store.run, job.job_id, _run_job)
    return {"job_id": job.job_id, "status": job.status}


@router.get("/jobs/{job_id}")
def get_payout_job_status(
    job_id: str,
    current_user: models.User = Depends(get_current_user),
):
    job = job_store.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.owner_user_id != current_user.id and not getattr(current_user, "is_admin", False):
        raise HTTPException(status_code=404, detail="Job not found")
    return to_dict(job)


# ---------------------------------------------------------------------------
# Payout history (from saved records)
# ---------------------------------------------------------------------------

@router.post("/{tournament_id}/reopen")
def reopen_finalized_payouts(tournament_id: int, payload: PayoutReopenRequest, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    tournament = verify_owned_tournament_access(
        db, tournament_id, current_user, permission="manage_payouts", allow_read_only_mutation=True,
        forbidden_detail="Access denied",
    )
    summaries = db.query(models.TournamentPayoutSummary).filter(models.TournamentPayoutSummary.tournament_id == tournament_id).all()
    if not tournament.finalized_at and not any(summary.is_finalized for summary in summaries):
        return {"status": "open", "results_may_be_affected": False}
    create_restore_point(db, tournament_id=tournament_id, user=current_user, trigger="payouts.reopen", summary="Before finalized payouts were reopened")
    for summary in summaries:
        summary.is_finalized = False
        summary.finalized_date = None
        summary.finalized_by_user_id = None
    tournament.lifecycle_status = "payout_review"
    tournament.finalized_at = None
    tournament.finalized_by_user_id = None
    tournament.scores_locked = True
    db.add(models.PayoutAdjustment(
        tournament_id=tournament_id, payout_id=None, adjustment_type="reopen",
        old_amount=None, new_amount=None, reason=payload.reason.strip(), adjusted_by_user_id=current_user.id,
    ))
    record_tournament_event(
        db, tournament_id=tournament_id, event_type="payouts.reopened", user=current_user,
        summary="Reopened finalized payouts for adjustment", reason=payload.reason.strip(),
        before_values={"status": "finalized"}, after_values={"status": "payout_review", "scores_locked": True},
        entity_type="tournament", entity_id=tournament_id,
    )
    db.commit()
    return {"status": "payout_review", "results_may_be_affected": bool(tournament.is_public)}


@router.patch("/{tournament_id}/items/{payout_id}")
def adjust_payout(tournament_id: int, payout_id: int, payload: PayoutAdjustmentRequest, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    verify_owned_tournament_access(db, tournament_id, current_user, permission="manage_payouts", forbidden_detail="Access denied")
    payout = db.query(models.BracketPayout).filter_by(id=payout_id, tournament_id=tournament_id).first()
    if not payout:
        raise HTTPException(status_code=404, detail="Payout not found")
    summary = db.query(models.TournamentPayoutSummary).filter_by(tournament_id=tournament_id, squad_id=payout.squad_id).first()
    if summary and summary.is_finalized:
        raise HTTPException(status_code=409, detail="Reopen finalized payouts before making an adjustment")
    old_amount = money_decimal(payout.payout_amount)
    new_amount = money_decimal(payload.new_amount)
    if old_amount == new_amount:
        return {"id": payout.id, "payout_amount": old_amount, "adjusted": False}
    delta = new_amount - old_amount
    payout.payout_amount = float(new_amount)
    payout.updated_at = datetime.now(timezone.utc).isoformat()
    if summary:
        summary.total_prize_pool = money_float(Decimal(str(summary.total_prize_pool)) + delta)
        # The house absorbs adjustments so collected = payouts + house still holds.
        summary.house_amount = money_float(money_decimal(summary.house_amount or 0) - delta)
        if payout.bracket_group_key == "scratch":
            summary.total_scratch_pool = money_float(Decimal(str(summary.total_scratch_pool)) + delta)
        elif payout.bracket_group_key == "handicap":
            summary.total_handicap_pool = money_float(Decimal(str(summary.total_handicap_pool)) + delta)
        summary.updated_at = payout.updated_at
    db.add(models.PayoutAdjustment(
        tournament_id=tournament_id, payout_id=payout.id, adjustment_type="manual",
        old_amount=old_amount, new_amount=new_amount, reason=payload.reason.strip(), adjusted_by_user_id=current_user.id,
    ))
    record_tournament_event(
        db, tournament_id=tournament_id, event_type="payouts.adjusted", user=current_user,
        summary=f"Adjusted payout for {payout.player_name} from ${old_amount:,.2f} to ${new_amount:,.2f}",
        reason=payload.reason.strip(), before_values={"payout_amount": float(old_amount)}, after_values={"payout_amount": float(new_amount)},
        entity_type="payout", entity_id=payout.id,
    )
    db.commit()
    return {"id": payout.id, "payout_amount": float(new_amount), "adjusted": True, "results_may_be_affected": True}

@router.get("/history/{tournament_id}")
def get_payout_history_endpoint(
    tournament_id: int,
    squad_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: UserOut = Depends(get_current_user),
):
    """Get saved payout history for a tournament."""
    try:
        tournament = verify_owned_tournament_access(
            db,
            tournament_id,
            current_user,
            permission="view",
            forbidden_detail="Access denied",
        )
        payout_summary = db.query(models.TournamentPayoutSummary).filter(
            models.TournamentPayoutSummary.tournament_id == tournament_id,
            models.TournamentPayoutSummary.squad_id == squad_id,
        ).first()

        if not payout_summary:
            raise HTTPException(status_code=404, detail="No payout history found")

        winners = db.query(models.BracketWinner).filter(
            models.BracketWinner.tournament_id == tournament_id,
            models.BracketWinner.squad_id == squad_id,
        ).order_by(models.BracketWinner.bracket_group_key, models.BracketWinner.placement).all()

        payouts = db.query(models.BracketPayout).filter(
            models.BracketPayout.tournament_id == tournament_id,
            models.BracketPayout.squad_id == squad_id,
        ).order_by(models.BracketPayout.bracket_group_key, models.BracketPayout.placement).all()
        adjustments = db.query(models.PayoutAdjustment, models.User).join(
            models.User, models.User.id == models.PayoutAdjustment.adjusted_by_user_id
        ).filter(models.PayoutAdjustment.tournament_id == tournament_id).order_by(models.PayoutAdjustment.created_at.desc()).all()

        return {
            "tournament_info": {"id": tournament_id, "name": tournament.name, "squad_id": squad_id},
            "summary": {
                "total_prize_pool":    payout_summary.total_prize_pool,
                "total_scratch_pool":  payout_summary.total_scratch_pool,
                "total_handicap_pool": payout_summary.total_handicap_pool,
                "total_paid_out":      payout_summary.total_paid_out,
                "total_unpaid":        payout_summary.total_unpaid,
                "house_amount":        payout_summary.house_amount,
                "is_finalized":        payout_summary.is_finalized,
                "created_at":          payout_summary.created_at,
                "calculated_at":       payout_summary.calculated_at,
                "calculated_by_user_id": payout_summary.calculated_by_user_id,
                "finalized_date":      payout_summary.finalized_date,
                "finalized_by_user_id": payout_summary.finalized_by_user_id,
            },
            "winners": [
                {
                    "id":             w.id,
                    "bracket_type":   w.bracket_type,
                    "bracket_name":   w.bracket_name,
                    "placement":      w.placement,
                    "placement_text": w.placement_text,
                    "player_name":    w.player_name,
                    "winning_score":  w.winning_score,
                    "bowler_id":      w.bowler_id,
                }
                for w in winners
            ],
            "payouts": [
                {
                    "id":                p.id,
                    "bracket_type":      p.bracket_type,
                    "bracket_name":      p.bracket_name,
                    "placement":         p.placement,
                    "player_name":       p.player_name,
                    "payout_amount":     p.payout_amount,
                    "payout_percentage": p.payout_percentage,
                    "is_paid":           p.is_paid,
                    "paid_date":         p.paid_date,
                    "payment_method":    p.payment_method,
                    "notes":             p.notes,
                }
                for p in payouts
            ],
            "adjustments": [{
                "id": adjustment.id, "payout_id": adjustment.payout_id,
                "adjustment_type": adjustment.adjustment_type, "old_amount": adjustment.old_amount,
                "new_amount": adjustment.new_amount, "reason": adjustment.reason,
                "adjusted_by": f"{actor.first_name} {actor.last_name}".strip() or actor.username,
                "adjusted_by_user_id": adjustment.adjusted_by_user_id, "created_at": adjustment.created_at,
            } for adjustment, actor in adjustments],
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting payout history: {e}")
        raise HTTPException(status_code=500, detail="Unable to load payout history")
