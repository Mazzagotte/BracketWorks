import logging
from typing import Optional
from fastapi import APIRouter, HTTPException, Depends, Request, Query
from sqlalchemy import func
from sqlalchemy.orm import Session
from ...core import models, schemas
from ...api import deps
import json
from copy import deepcopy
from pydantic import BaseModel, Field
from time import perf_counter
from ...services.tournament_audit import record_tournament_event
from ...services.tournament_access import require_tournament_permission
from ...services.tournament_snapshots import create_restore_point

logger = logging.getLogger(__name__)
router = APIRouter()


def _tournament_to_dict(tournament: models.Tournament) -> dict:
    tournament_dict = tournament.__dict__.copy()
    if tournament.squad_times:
        tournament_dict['squad_times'] = json.loads(tournament.squad_times)
    else:
        tournament_dict['squad_times'] = {}
    return tournament_dict


def _bracket_settings_to_dict(settings: models.TournamentBracketSettings | None) -> dict | None:
    if not settings:
        return None

    return {
        'id': settings.id,
        'tournament_id': settings.tournament_id,
        'bracket_size': settings.bracket_size,
        'first_place_amount': settings.first_place_amount,
        'second_place_amount': settings.second_place_amount,
        'house_fee_amount': settings.house_fee_amount,
        'default_entry_fee': settings.default_entry_fee,
        'bracket_programs': settings.bracket_programs,
        'handicap_percentage': settings.handicap_percentage,
        'handicap_base': settings.handicap_base,
        'allow_byes': settings.allow_byes,
    }


def _hydrate_squads_from_legacy_squad_times(db: Session, tournament: models.Tournament) -> int:
    if not tournament.squad_times:
        return 0

    try:
        squad_times = json.loads(tournament.squad_times)
    except json.JSONDecodeError:
        logger.warning(
            "Skipping squad hydration due to invalid squad_times JSON",
            extra={"tournament_id": tournament.id},
        )
        return 0

    if not isinstance(squad_times, dict):
        return 0

    existing = {
        (str(row[0]), str(row[1]))
        for row in db.query(models.Squad.date, models.Squad.time)
        .filter(models.Squad.tournament_id == tournament.id)
        .all()
    }

    created = 0
    for date_value, times in squad_times.items():
        date_text = str(date_value).strip()
        if not date_text or not isinstance(times, list):
            continue

        for time_value in times:
            if not isinstance(time_value, str):
                continue
            time_text = time_value.strip()
            if not time_text:
                continue

            key = (date_text, time_text)
            if key in existing:
                continue

            db.add(models.Squad(tournament_id=tournament.id, date=date_text, time=time_text))
            existing.add(key)
            created += 1

    if created:
        db.commit()

    return created

@router.post("", response_model=schemas.Tournament)
@router.post("/", response_model=schemas.Tournament)
def create_tournament(
    tournament: schemas.TournamentCreate,
    db: Session = Depends(deps.get_db),
    user = Depends(deps.get_current_user)
):
    try:
        db_tournament = models.Tournament(
            name=tournament.name,
            location=tournament.location,
            start_date=tournament.start_date,
            end_date=tournament.end_date,
            squad_times=json.dumps(tournament.squad_times),
            is_public=tournament.is_public,
            user_id=user.id
        )
        db.add(db_tournament)
        db.flush()
        record_tournament_event(
            db,
            tournament_id=db_tournament.id,
            event_type="tournament.created",
            user=user,
            summary=f"Created tournament {db_tournament.name}",
            after_values={"name": db_tournament.name, "location": db_tournament.location},
            entity_type="tournament",
            entity_id=db_tournament.id,
        )
        db.commit()
        db.refresh(db_tournament)
        # squad_times is already stored as JSON string in the DB; no need to assign the dict here
        # Parse squad_times before returning for API response
        result = db_tournament.__dict__.copy()
        result['squad_times'] = tournament.squad_times
        return result
    except Exception as e:
        db.rollback()
        logger.error(f"Error creating tournament: {e}")
        raise HTTPException(status_code=500, detail="Failed to create tournament")


class TournamentDuplicateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    start_date: str | None = None
    end_date: str | None = None
    copy_tournament_settings: bool = True
    copy_bracket_programs: bool = True
    copy_side_pots: bool = True
    copy_squads: bool = True
    copy_bowlers: bool = False


@router.post("/{tournament_id}/duplicate", response_model=schemas.Tournament)
def duplicate_tournament(
    tournament_id: int,
    payload: TournamentDuplicateRequest,
    db: Session = Depends(deps.get_db),
    user=Depends(deps.get_current_user),
):
    source = require_tournament_permission(db, tournament_id, user, "manage_tournament")
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Tournament name is required")

    source_squads = db.query(models.TournamentSquad).filter_by(tournament_id=source.id).order_by(models.TournamentSquad.id).all()
    source_settings = db.query(models.TournamentBracketSettings).filter_by(tournament_id=source.id).first()
    duplicate = models.Tournament(
        user_id=user.id,
        name=name,
        location=source.location,
        start_date=payload.start_date,
        end_date=payload.end_date,
        squad_times="{}",
        is_public=source.is_public,
        lifecycle_status="setup",
        scores_locked=False,
    )
    db.add(duplicate)
    db.flush()

    squad_map: dict[int, int] = {}
    copied_squad_times: dict[str, list[str]] = {}
    if payload.copy_squads:
        for source_squad in source_squads:
            new_squad = models.TournamentSquad(
                tournament_id=duplicate.id, date=source_squad.date, time=source_squad.time,
            )
            db.add(new_squad)
            db.flush()
            squad_map[source_squad.id] = new_squad.id
            copied_squad_times.setdefault(str(source_squad.date), []).append(str(source_squad.time))
        duplicate.squad_times = json.dumps(copied_squad_times)

    if source_settings and (payload.copy_tournament_settings or payload.copy_bracket_programs or payload.copy_side_pots):
        copied_settings = models.TournamentBracketSettings(tournament_id=duplicate.id)
        if payload.copy_tournament_settings:
            for field in (
                "bracket_size", "first_place_amount", "second_place_amount", "house_fee_amount",
                "default_entry_fee", "handicap_percentage", "handicap_base", "allow_byes",
            ):
                setattr(copied_settings, field, getattr(source_settings, field))
        if payload.copy_bracket_programs:
            copied_settings.bracket_programs = deepcopy(source_settings.bracket_programs)
        if payload.copy_side_pots:
            copied_settings.side_pots_settings = deepcopy(source_settings.side_pots_settings)
        db.add(copied_settings)

    copied_bowlers = 0
    if payload.copy_bowlers:
        if not payload.copy_squads:
            raise HTTPException(status_code=422, detail="Squads must be copied when copying bowlers")
        source_players = db.query(models.TournamentPlayer).filter_by(tournament_id=source.id).all()
        for player in source_players:
            db.add(models.TournamentPlayer(
                tournament_id=duplicate.id,
                squad_id=squad_map.get(player.squad_id) if player.squad_id else None,
                user_id=user.id,
                bowler_profile_id=player.bowler_profile_id,
                full_name=player.full_name,
                average=player.average,
                handicap_pins=player.handicap_pins,
                handicap_entry_count=player.handicap_entry_count,
                scratch_entry_count=player.scratch_entry_count,
                program_entry_counts=deepcopy(player.program_entry_counts),
                side_pot_entries=deepcopy(player.side_pot_entries),
                lane=player.lane,
                division=player.division,
                usbc_number=player.usbc_number,
                amount_paid=0,
            ))
            copied_bowlers += 1

    record_tournament_event(
        db, tournament_id=duplicate.id, event_type="tournament.duplicated", user=user,
        summary=f"Created from template {source.name}",
        after_values={
            "source_tournament_id": source.id, "copy_squads": payload.copy_squads,
            "copy_bowlers": payload.copy_bowlers, "copied_bowlers": copied_bowlers,
            "copy_tournament_settings": payload.copy_tournament_settings,
            "copy_bracket_programs": payload.copy_bracket_programs, "copy_side_pots": payload.copy_side_pots,
        },
        entity_type="tournament", entity_id=duplicate.id,
    )
    record_tournament_event(
        db, tournament_id=source.id, event_type="tournament.template_used", user=user,
        summary=f"Duplicated tournament as {duplicate.name}",
        after_values={"new_tournament_id": duplicate.id}, entity_type="tournament", entity_id=source.id,
    )
    db.commit()
    db.refresh(duplicate)
    return _tournament_to_dict(duplicate)

@router.get("", response_model=list[schemas.Tournament])
@router.get("/", response_model=list[schemas.Tournament])
def list_tournaments(
    request: Request,
    limit: int | None = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(deps.get_db),
    user = Depends(deps.get_current_user)
):
    show_all = request.query_params.get('all') == '1'
    query = db.query(models.Tournament).order_by(models.Tournament.id.desc())

    if not (show_all and getattr(user, 'is_admin', False)):
        staff_ids = db.query(models.TournamentStaffMember.tournament_id).filter(models.TournamentStaffMember.user_id == user.id)
        query = query.filter((models.Tournament.user_id == user.id) | (models.Tournament.id.in_(staff_ids)))

    if offset:
        query = query.offset(offset)
    if limit is not None:
        query = query.limit(limit)

    tournaments = query.all()

    if not tournaments:
        return []

    tournament_ids = [t.id for t in tournaments]

    # Batch: entry count per tournament (one query, no N+1)
    entry_counts: dict[int, int] = dict(
        db.query(models.TournamentPlayer.tournament_id, func.count(models.TournamentPlayer.id))
        .filter(models.TournamentPlayer.tournament_id.in_(tournament_ids))
        .group_by(models.TournamentPlayer.tournament_id)
        .all()
    )

    # Batch: which tournaments have bracket settings with bracket_size configured
    brackets_configured_ids: set[int] = set(
        row[0] for row in
        db.query(models.TournamentBracketSettings.tournament_id)
        .filter(
            models.TournamentBracketSettings.tournament_id.in_(tournament_ids),
            models.TournamentBracketSettings.bracket_size.isnot(None),
        )
        .all()
    )

    result = []
    for t in tournaments:
        d = _tournament_to_dict(t)
        d['entry_count'] = entry_counts.get(t.id, 0)
        d['brackets_configured'] = t.id in brackets_configured_ids
        result.append(d)
    return result


@router.get("/bootstrap")
def get_tournament_bootstrap(
    tournament_id: int,
    squad_id: Optional[int] = None,
    db: Session = Depends(deps.get_db),
    user = Depends(deps.get_current_user),
):
    started = perf_counter()
    try:
        tournament = require_tournament_permission(db, tournament_id, user, "view")
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        logger.info(
            "Bootstrap load completed",
            extra={
                "tournament_id": tournament_id,
                "user_id": getattr(user, 'id', None),
                "found": False,
                "duration_ms": round((perf_counter() - started) * 1000, 2),
            },
        )
        return {
            'tournament': None,
            'squads': [],
            'selected_squad': None,
            'bracket_settings': None,
            'workflow_status': None,
        }

    squads = db.query(models.Squad).filter(
        models.Squad.tournament_id == tournament_id
    ).order_by(models.Squad.date.asc(), models.Squad.time.asc(), models.Squad.id.asc()).all()

    if not squads:
        hydrated = _hydrate_squads_from_legacy_squad_times(db, tournament)
        if hydrated:
            squads = db.query(models.Squad).filter(
                models.Squad.tournament_id == tournament_id
            ).order_by(models.Squad.date.asc(), models.Squad.time.asc(), models.Squad.id.asc()).all()

    squad_payload = [
        {
            'id': squad.id,
            'tournament_id': squad.tournament_id,
            'date': str(squad.date),
            'time': squad.time,
        }
        for squad in squads
    ]

    selected = db.query(models.SelectedSquad).filter(models.SelectedSquad.user_id == user.id).first()
    allowed_squad_ids = {squad.id for squad in squads}
    selected_payload = None
    if selected and selected.squad_id in allowed_squad_ids:
        selected_payload = {
            'id': selected.id,
            'user_id': selected.user_id,
            'squad_id': selected.squad_id,
        }

    settings = db.query(models.TournamentBracketSettings).filter(
        models.TournamentBracketSettings.tournament_id == tournament_id
    ).first()

    # The dashboard passes the squad it is showing; workflow status is for that squad.
    if squad_id is not None and squad_id in allowed_squad_ids:
        status_squad_id = squad_id
    else:
        status_squad_id = selected_payload['squad_id'] if selected_payload else None

    bracket_snapshot_query = db.query(models.SimpleBracket).filter(
        models.SimpleBracket.tournament_id == tournament_id,
        models.SimpleBracket.is_active == True,
    )
    if status_squad_id is not None:
        bracket_snapshot_query = bracket_snapshot_query.filter(models.SimpleBracket.squad_id == status_squad_id)

    has_generated_brackets = bracket_snapshot_query.first() is not None

    payout_summary_query = db.query(models.TournamentPayoutSummary).filter(
        models.TournamentPayoutSummary.tournament_id == tournament_id,
    )
    if status_squad_id is not None:
        payout_summary_query = payout_summary_query.filter(models.TournamentPayoutSummary.squad_id == status_squad_id)

    payout_summary = payout_summary_query.order_by(models.TournamentPayoutSummary.updated_at.desc()).first()
    has_payout_summary = payout_summary is not None
    payouts_finalized = bool(payout_summary.is_finalized) if payout_summary else False

    result = {
        'tournament': _tournament_to_dict(tournament),
        'squads': squad_payload,
        'selected_squad': selected_payload,
        'bracket_settings': _bracket_settings_to_dict(settings),
        'workflow_status': {
            'status_squad_id': status_squad_id,
            'has_generated_brackets': has_generated_brackets,
            'has_payout_summary': has_payout_summary,
            'payouts_finalized': payouts_finalized,
            'scores_locked': tournament.scores_locked,
            'lifecycle_status': 'archived' if tournament.archived_at else tournament.lifecycle_status,
            'read_only': tournament.archived_at is not None or tournament.lifecycle_status == 'finalized',
        },
    }

    logger.info(
        "Bootstrap load completed",
        extra={
            "tournament_id": tournament_id,
            "user_id": getattr(user, 'id', None),
            "found": True,
            "squads_count": len(squad_payload),
            "has_selected_squad": selected_payload is not None,
            "has_bracket_settings": settings is not None,
            "duration_ms": round((perf_counter() - started) * 1000, 2),
        },
    )

    return result

@router.get("/{tournament_id}", response_model=schemas.Tournament)
def get_tournament(
    tournament_id: int,
    db: Session = Depends(deps.get_db),
    user = Depends(deps.get_current_user)
):
    t = require_tournament_permission(
        db, tournament_id, user, "view", forbidden_detail="Not authorized to view this tournament"
    )
    return _tournament_to_dict(t)

@router.put("/{tournament_id}", response_model=schemas.Tournament)
def update_tournament(
    tournament_id: int,
    tournament: schemas.TournamentUpdate,
    db: Session = Depends(deps.get_db),
    user = Depends(deps.get_current_user)
):
    try:
        db_t = require_tournament_permission(
            db, tournament_id, user, "manage_tournament",
            forbidden_detail="Not authorized to update this tournament",
        )
        before_values = {
            "name": db_t.name, "location": db_t.location, "start_date": db_t.start_date,
            "end_date": db_t.end_date, "squad_times": json.loads(db_t.squad_times or "{}"),
            "is_public": db_t.is_public,
        }
        create_restore_point(
            db, tournament_id=db_t.id, user=user, trigger="tournament.settings_update",
            summary="Before tournament settings update",
        )
        db_t.name = tournament.name
        if tournament.location is not None:
            db_t.location = tournament.location
        if tournament.start_date is not None:
            db_t.start_date = tournament.start_date
        if tournament.end_date is not None:
            db_t.end_date = tournament.end_date
        db_t.squad_times = json.dumps(tournament.squad_times)
        if tournament.is_public is not None:
            db_t.is_public = tournament.is_public
        after_values = {
            "name": db_t.name, "location": db_t.location, "start_date": db_t.start_date,
            "end_date": db_t.end_date, "squad_times": tournament.squad_times,
            "is_public": db_t.is_public,
        }
        record_tournament_event(
            db,
            tournament_id=db_t.id,
            event_type="tournament.settings_updated",
            user=user,
            summary="Updated tournament settings",
            before_values=before_values,
            after_values=after_values,
            entity_type="tournament",
            entity_id=db_t.id,
        )
        db.commit()
        db.refresh(db_t)
        # Parse squad_times before returning for API response
        result = db_t.__dict__.copy()
        result['squad_times'] = tournament.squad_times
        return result
    except HTTPException:
        # re-raise 404 or other explicit HTTPExceptions
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Error updating tournament {tournament_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to update tournament")

@router.delete("/{tournament_id}")
def delete_tournament(
    tournament_id: int,
    db: Session = Depends(deps.get_db),
    user = Depends(deps.get_current_user)
):
    db_t = db.query(models.Tournament).filter(models.Tournament.id == tournament_id).first()
    if not db_t:
        raise HTTPException(status_code=404, detail="Tournament not found")
    if db_t.user_id != user.id and not getattr(user, 'is_admin', False):
        raise HTTPException(status_code=403, detail="Not authorized to delete this tournament")

    try:
        # Delete in FK dependency order
        # 1. Payouts depend on winners/brackets
        db.query(models.BracketPayout).filter(models.BracketPayout.tournament_id == tournament_id).delete()
        db.query(models.BracketWinner).filter(models.BracketWinner.tournament_id == tournament_id).delete()
        db.query(models.TournamentPayoutSummary).filter(models.TournamentPayoutSummary.tournament_id == tournament_id).delete()

        # 2. Active bracket snapshots, scores, history, players, settings
        db.query(models.BracketSnapshot).filter(models.BracketSnapshot.tournament_id == tournament_id).delete()
        db.query(models.FirstRoundMatchupHistory).filter(models.FirstRoundMatchupHistory.tournament_id == tournament_id).delete()
        db.query(models.PlayerScore).filter(models.PlayerScore.tournament_id == tournament_id).delete()
        db.query(models.TournamentPlayer).filter(models.TournamentPlayer.tournament_id == tournament_id).delete()
        db.query(models.TournamentBracketSettings).filter(models.TournamentBracketSettings.tournament_id == tournament_id).delete()
        db.query(models.TournamentStaffInvitation).filter(models.TournamentStaffInvitation.tournament_id == tournament_id).delete()
        db.query(models.TournamentStaffMember).filter(models.TournamentStaffMember.tournament_id == tournament_id).delete()
        db.query(models.TournamentRestorePoint).filter(models.TournamentRestorePoint.tournament_id == tournament_id).delete()
        db.query(models.TournamentAuditLog).filter(models.TournamentAuditLog.tournament_id == tournament_id).delete()

        # 3. User squad selections depend on squads
        squad_ids = [s.id for s in db.query(models.TournamentSquad.id).filter(
            models.TournamentSquad.tournament_id == tournament_id).all()]
        if squad_ids:
            db.query(models.UserSquadSelection).filter(models.UserSquadSelection.tournament_squad_id.in_(squad_ids)).delete()
        db.query(models.TournamentSquad).filter(models.TournamentSquad.tournament_id == tournament_id).delete()

        # 4. Finally delete the tournament
        db.delete(db_t)
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(f"Error deleting tournament {tournament_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete tournament")

    return {"ok": True}
