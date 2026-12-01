import logging

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...api import deps
from ...core import models, schemas
from ...services.tc_dashboard_summary import filled_spots_by_tournament, registration_summary
from ...services.tc_tournament_logo import validate_tournament_logo_upload
from ...services.tournament_access import require_tc_tournament_permission
from app.core.utc import utc_isoformat
from ...services.tc_setup_validation import (
    PUBLISHED_SNAPSHOT_KEY,
    clean_setup_payload,
    validate_publishable_setup,
    validate_registration_dates,
)
from ...services.tc_tournament_names import (
    DUPLICATE_PUBLISHED_TOURNAMENT_NAME,
    has_duplicate_published_tournament_name,
    is_published_tournament_name_unique_violation,
)

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/mine", response_model=list[schemas.TournamentSetupStateSummary])
def list_my_tournament_setup_states(
    db: Session = Depends(deps.get_db),
    user: models.User = Depends(deps.get_current_user),
):
    rows = (
        db.query(models.TournamentCentralSetupState, models.TournamentCentral)
        .join(
            models.TournamentCentral,
            models.TournamentCentral.id == models.TournamentCentralSetupState.tournament_id,
        )
        .filter(models.TournamentCentralSetupState.user_id == user.id)
        .order_by(models.TournamentCentralSetupState.updated_at.desc())
        .all()
    )

    filled = filled_spots_by_tournament(db, [int(state.tournament_id) for state, _ in rows])
    summaries = []
    for state, tournament in rows:
        registration = registration_summary(state, filled.get(int(state.tournament_id), 0))
        summaries.append(
            schemas.TournamentSetupStateSummary(
                tournament_id=state.tournament_id,
                tournament_name=tournament.name,
                tournament_location=tournament.location,
                tournament_start_date=tournament.start_date,
                tournament_end_date=tournament.end_date,
                is_published=state.is_published,
                visibility=registration.visibility,
                registration_opens_at=registration.registration_opens_at,
                registration_closes_at=registration.registration_closes_at,
                spots_total=registration.spots_total,
                spots_filled=registration.spots_filled,
                created_at=state.created_at,
                updated_at=state.updated_at,
            )
        )
    return summaries


@router.get("/{tournament_id}", response_model=schemas.TournamentSetupState | None)
def get_tournament_setup_state(
    tournament_id: int,
    db: Session = Depends(deps.get_db),
    user: models.User = Depends(deps.get_current_user),
):
    tournament = require_tc_tournament_permission(db, tournament_id, user, "view")

    state = db.query(models.TournamentCentralSetupState).filter(
        models.TournamentCentralSetupState.tournament_id == tournament_id,
        models.TournamentCentralSetupState.user_id == tournament.user_id,
    ).first()

    return state


@router.get("/{tournament_id}/registrations")
def list_tournament_registrations(
    tournament_id: int,
    db: Session = Depends(deps.get_db),
    user: models.User = Depends(deps.get_current_user),
):
    tournament = require_tc_tournament_permission(db, tournament_id, user, "view")

    rows = (
        db.query(models.TcRegistration)
        .filter(models.TcRegistration.tournament_id == tournament.id)
        .order_by(models.TcRegistration.submitted_at.desc(), models.TcRegistration.id.desc())
        .all()
    )

    entry_by_registration: dict[int, models.TcEntry] = {}
    if rows:
        registration_ids = [row.id for row in rows]
        entries = (
            db.query(models.TcEntry)
            .filter(models.TcEntry.registration_id.in_(registration_ids))
            .order_by(models.TcEntry.id.asc())
            .all()
        )
        for entry in entries:
            entry_by_registration.setdefault(entry.registration_id, entry)

    registrations: list[dict] = []
    for row in rows:
        entry = entry_by_registration.get(row.id)
        registrations.append(
            {
                "id": row.confirmation_code,
                "submitted_at": utc_isoformat(row.submitted_at),
                "status": row.status,
                "form": {
                    "first_name": row.contact_first_name,
                    "last_name": row.contact_last_name,
                    "email": row.contact_email,
                    "phone": row.contact_phone,
                    "event_id": entry.event_config_id if entry else None,
                    "division_id": entry.division_config_id if entry else None,
                    "squad_id": entry.squad_config_id if entry else None,
                    "notes": row.notes,
                },
            }
        )

    return {
        "tournament_id": tournament.id,
        "registrations": registrations,
    }


@router.put("/{tournament_id}", response_model=schemas.TournamentSetupState)
def upsert_tournament_setup_state(
    tournament_id: int,
    payload: schemas.TournamentSetupStateUpsert,
    db: Session = Depends(deps.get_db),
    user: models.User = Depends(deps.get_current_user),
):
    tournament = require_tc_tournament_permission(db, tournament_id, user, "manage_tournament")
    draft_payload = clean_setup_payload(payload.payload)
    details = draft_payload.get("details")
    if details is not None and not isinstance(details, dict):
        raise HTTPException(
            status_code=400, detail="Tournament details must be an object"
        )
    date_errors = validate_registration_dates(
        {
            **(details or {}),
            "startDateIso": (details or {}).get("startDateIso")
            or tournament.start_date,
            "endDateIso": (details or {}).get("endDateIso") or tournament.end_date,
        }
    )
    if date_errors:
        raise HTTPException(
            status_code=400,
            detail={"message": "Invalid registration dates", "errors": date_errors},
        )

    visibility = str((draft_payload.get("details") or {}).get("visibility") or "private")
    will_be_public = payload.is_published and visibility in {"public", "unlisted"}
    if will_be_public and has_duplicate_published_tournament_name(
        db,
        user_id=tournament.user_id,
        name=tournament.name,
        exclude_tournament_id=tournament.id,
    ):
        raise HTTPException(status_code=409, detail=DUPLICATE_PUBLISHED_TOURNAMENT_NAME)

    if payload.is_published:
        publish_errors = validate_publishable_setup(draft_payload)
        if publish_errors:
            raise HTTPException(status_code=400, detail={"message": "Tournament setup is not publishable", "errors": publish_errors})

    try:
        if details and details.get("startDateIso"):
            tournament.start_date = details["startDateIso"]
        if details and details.get("endDateIso"):
            tournament.end_date = details["endDateIso"]
        state = db.query(models.TournamentCentralSetupState).filter(
            models.TournamentCentralSetupState.tournament_id == tournament_id,
            models.TournamentCentralSetupState.user_id == tournament.user_id,
        ).first()

        existing_snapshot = None
        if state is not None and isinstance(state.payload, dict):
            existing_snapshot = state.payload.get(PUBLISHED_SNAPSHOT_KEY)

        if payload.is_published:
            stored_payload = {**draft_payload, PUBLISHED_SNAPSHOT_KEY: draft_payload}
            published = True
            tournament.is_public = str((draft_payload.get("details") or {}).get("visibility") or "private") in {"public", "unlisted"}
        elif isinstance(existing_snapshot, dict):
            stored_payload = {**draft_payload, PUBLISHED_SNAPSHOT_KEY: existing_snapshot}
            published = True
        else:
            stored_payload = draft_payload
            published = False

        tournament.is_published = published

        if state is None:
            state = models.TournamentCentralSetupState(
                tournament_id=tournament_id,
                user_id=tournament.user_id,
                payload=stored_payload,
                is_published=published,
            )
            db.add(state)
        else:
            state.payload = stored_payload
            state.is_published = published
            if state.user_id != tournament.user_id:
                state.user_id = tournament.user_id

        db.commit()
        db.refresh(state)
        return state
    except IntegrityError as error:
        db.rollback()
        if is_published_tournament_name_unique_violation(error):
            raise HTTPException(status_code=409, detail=DUPLICATE_PUBLISHED_TOURNAMENT_NAME) from error
        logger.error(
            "Error saving TC tournament setup state",
            extra={"tournament_id": tournament_id, "error": str(error)},
        )
        raise HTTPException(status_code=500, detail="Failed to save organizer setup") from error
    except Exception as error:
        db.rollback()
        logger.error(
            "Error saving TC tournament setup state",
            extra={
                "tournament_id": tournament_id,
                "user_id": getattr(user, "id", None),
                "error": str(error),
            },
        )
        raise HTTPException(status_code=500, detail="Failed to save organizer setup")


@router.post("/{tournament_id}/logo")
async def upload_tournament_logo(
    tournament_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(deps.get_db),
    user: models.User = Depends(deps.get_current_user),
):
    tournament = require_tc_tournament_permission(db, tournament_id, user, "manage_tournament")

    content = await file.read()
    validate_tournament_logo_upload(file.content_type, content)

    try:
        tournament.logo_blob = content
        tournament.logo_mime_type = file.content_type or "application/octet-stream"
        tournament.logo_file_name = file.filename or "logo"
        db.commit()
        db.refresh(tournament)
    except Exception as error:
        db.rollback()
        logger.error(
            "Error uploading TC tournament logo",
            extra={
                "tournament_id": tournament_id,
                "user_id": getattr(user, "id", None),
                "error": str(error),
            },
        )
        raise HTTPException(status_code=500, detail="Failed to upload tournament logo")

    return {
        "ok": True,
        "tournament_id": tournament.id,
        "logo_file_name": tournament.logo_file_name,
        "logo_mime_type": tournament.logo_mime_type,
    }


@router.get("/{tournament_id}/logo")
def get_tournament_logo(
    tournament_id: int,
    db: Session = Depends(deps.get_db),
    user: models.User = Depends(deps.get_current_user),
):
    tournament = require_tc_tournament_permission(db, tournament_id, user, "view")
    if not tournament.logo_blob:
        raise HTTPException(status_code=404, detail="Tournament logo not found")

    headers = {}
    if tournament.logo_file_name:
        headers["Content-Disposition"] = f'inline; filename="{tournament.logo_file_name}"'

    return Response(
        content=tournament.logo_blob,
        media_type=tournament.logo_mime_type or "application/octet-stream",
        headers=headers,
    )


@router.delete("/{tournament_id}/logo")
def delete_tournament_logo(
    tournament_id: int,
    db: Session = Depends(deps.get_db),
    user: models.User = Depends(deps.get_current_user),
):
    tournament = require_tc_tournament_permission(db, tournament_id, user, "manage_tournament")

    try:
        tournament.logo_blob = None
        tournament.logo_mime_type = None
        tournament.logo_file_name = None
        db.commit()
    except Exception as error:
        db.rollback()
        logger.error(
            "Error deleting TC tournament logo",
            extra={
                "tournament_id": tournament_id,
                "user_id": getattr(user, "id", None),
                "error": str(error),
            },
        )
        raise HTTPException(status_code=500, detail="Failed to delete tournament logo")

    return {"ok": True}
