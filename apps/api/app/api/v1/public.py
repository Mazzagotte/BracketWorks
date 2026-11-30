"""
Public read-only endpoints for the bowler-facing tournament view.
No authentication required — intended for QR-code accessible display pages.
"""

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session
from sqlalchemy import func
from typing import Any, Literal, Optional
import logging
from dataclasses import dataclass
import json
import re
import unicodedata
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from ..deps import get_current_user, get_db, oauth2_scheme
from ...core import models
from ...core.idempotency import IdempotencyReplay, begin_request, complete_request, fail_request
from ...core.bracket_programs import normalize_bowler_bracket_entries, normalize_division
from ...services.bracket_persistence_simple import load_brackets_simple, load_generated_brackets
from ...services.payouts import get_tournament_winners_summary, extract_bracket_winners
from ...services.side_pots import calculate_side_pot_accounting
from ...services.tc_tournament_documents import build_content_disposition
from ...services import tc_emails
from ...services.tc_eligibility import check_registration_eligibility, normalize_gender, parse_reference_date
from ...services.tc_side_events import SideEventError, enabled_fees, normalize_side_event, price_side_events
from ...services.tournament_access import user_has_tc_tournament_permission

router = APIRouter()


def _published_setup_payload(state: models.TournamentCentralSetupState) -> dict:
    payload = state.payload if isinstance(state.payload, dict) else {}
    snapshot = payload.get("_publishedSnapshot")
    return snapshot if isinstance(snapshot, dict) else payload
logger = logging.getLogger(__name__)

_STATE_NAME_BY_CODE: dict[str, str] = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
    "DC": "District of Columbia",
}

_STATE_CODE_BY_NAME: dict[str, str] = {
    name.upper(): code
    for code, name in _STATE_NAME_BY_CODE.items()
}


def _set_public_cache_headers(response: Response, *, max_age: int, stale_while_revalidate: int = 0) -> None:
    parts = [f"public", f"max-age={max_age}"]
    if stale_while_revalidate > 0:
        parts.append(f"stale-while-revalidate={stale_while_revalidate}")
    response.headers["Cache-Control"] = ", ".join(parts)
    response.headers["Vary"] = "Accept-Encoding"


def _get_tournament_or_404(db: Session, tournament_id: int) -> models.Tournament:
    tournament = db.query(models.Tournament).filter(models.Tournament.id == tournament_id).first()
    if not tournament or not getattr(tournament, "is_public", False):
        raise HTTPException(status_code=404, detail="Tournament not found")
    return tournament


def _get_tournament_by_name_or_404(db: Session, tournament_name: str) -> models.Tournament:
    name = (tournament_name or "").strip()
    if not name:
        raise HTTPException(status_code=404, detail="Tournament not found")

    matches = (
        db.query(models.Tournament)
        .filter(
            func.lower(models.Tournament.name) == name.lower(),
            models.Tournament.is_public.is_(True),
        )
        .order_by(models.Tournament.id.desc())
        .all()
    )
    if not matches:
        raise HTTPException(status_code=404, detail="Tournament not found")

    if len(matches) > 1:
        logger.warning(
            "Multiple tournaments matched public name lookup '%s'; using most recent id=%s",
            name,
            matches[0].id,
        )

    return matches[0]


def _slugify_tournament_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", name or "")
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    lowered = ascii_only.lower().strip()
    slug = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    return slug


def _get_tournament_by_slug_or_404(db: Session, tournament_slug: str) -> models.Tournament:
    slug = (tournament_slug or "").strip().lower()
    if not slug:
        raise HTTPException(status_code=404, detail="Tournament not found")

    candidates = (
        db.query(models.Tournament)
        .filter(models.Tournament.is_public.is_(True))
        .order_by(models.Tournament.id.desc())
        .all()
    )
    matches = [t for t in candidates if _slugify_tournament_name(t.name) == slug]

    if not matches:
        raise HTTPException(status_code=404, detail="Tournament not found")

    if len(matches) > 1:
        logger.warning(
            "Multiple tournaments matched public slug lookup '%s'; using most recent id=%s",
            slug,
            matches[0].id,
        )

    return matches[0]


def _format_public_squads(db: Session, tournament_id: int, squads: list[models.TournamentSquad]) -> list[dict]:
    formatted_squads = []

    for squad in squads:
        bracket_data = load_brackets_simple(db, tournament_id, squad.id)
        bracket_groups = bracket_data.get("bracket_groups", []) if isinstance(bracket_data, dict) else []
        bracket_count = sum(
            len(group.get("brackets", []) or [])
            for group in bracket_groups
            if isinstance(group, dict)
        )

        formatted_squads.append({
            "id": squad.id,
            "date": squad.date,
            "time": squad.time,
            "has_brackets": bracket_count > 0,
            "bracket_group_count": len(bracket_groups),
            "bracket_count": bracket_count,
        })

    return formatted_squads


def _count_tc_squads_from_payload(squad_times: Optional[str]) -> int:
    if not squad_times:
        return 0

    try:
        parsed = json.loads(squad_times)
    except (TypeError, ValueError):
        return 0

    if not isinstance(parsed, dict):
        return 0

    count = 0
    for times in parsed.values():
        if not isinstance(times, list):
            continue
        count += sum(1 for value in times if isinstance(value, str) and value.strip())
    return count


def _resolve_state_code(raw_value: Optional[str]) -> str:
    value = (raw_value or "").strip()
    if not value:
        return ""

    normalized_code = re.sub(r"[^A-Za-z]", "", value).upper()
    if len(normalized_code) == 2 and normalized_code in _STATE_NAME_BY_CODE:
        return normalized_code

    normalized_name = re.sub(r"\s+", " ", value.replace(".", " ")).strip().upper()
    return _STATE_CODE_BY_NAME.get(normalized_name, "")


def _parse_location_state(location: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    if not location:
        return None, None

    pieces = [piece.strip() for piece in location.split(",") if piece.strip()]

    state_code = ""
    for piece in reversed(pieces):
        state_code = _resolve_state_code(piece)
        if state_code:
            break

    if not state_code:
        upper_location = location.upper()
        for code in _STATE_NAME_BY_CODE:
            if re.search(rf"\b{re.escape(code)}\b", upper_location):
                state_code = code
                break

    if not state_code:
        normalized_upper_location = re.sub(r"\s+", " ", location.replace(".", " ")).upper().strip()
        for name, code in _STATE_CODE_BY_NAME.items():
            if name in normalized_upper_location:
                state_code = code
                break

    if not state_code:
        return None, None

    return state_code, _STATE_NAME_BY_CODE.get(state_code)


class PublicRegistrationSubmissionForm(BaseModel):
    firstName: str
    lastName: str
    email: str
    phone: str = ""
    usbcNumber: str = ""
    bowlers: list[dict[str, Any]] = Field(default_factory=list)
    eventId: str = ""
    divisionId: str = ""
    squadId: str = ""
    notes: str = ""
    questionAnswers: dict[str, Any] = Field(default_factory=dict)
    bowlerQuestionAnswers: list[dict[str, Any]] = Field(default_factory=list)
    fieldValues: dict[str, Any] = Field(default_factory=dict)
    acceptTerms: bool
    # Side events and optional fees picked on the form. Amounts are priced on the server from setup.
    side_events: list["PublicSideEventSelection"] = Field(default_factory=list)
    # Staff only: register even when eligibility rules fail. Needs a signed-in user with manage_entries.
    override_eligibility: bool = False
    # Bot check: a field people never see (bots fill it in) and how long the form was open.
    company_website: str = ""
    fill_seconds: Optional[float] = None


class PublicSideEventSelection(BaseModel):
    fee_id: str
    bowler_index: Optional[int] = None
    quantity: int = 1


PublicRegistrationSubmissionForm.model_rebuild()


class PublicRegistrationSubmissionRequest(BaseModel):
    tournamentId: str
    tournamentName: str
    submittedAt: str
    form: PublicRegistrationSubmissionForm


def _normalize_public_question_answers(raw_answers: dict[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {}

    for key, value in (raw_answers or {}).items():
        normalized_key = str(key).strip()
        if not normalized_key:
            continue

        if isinstance(value, str):
            normalized[normalized_key] = value.strip()
            continue

        if isinstance(value, bool):
            normalized[normalized_key] = value
            continue

        if isinstance(value, list):
            cleaned = [str(item).strip() for item in value if str(item).strip()]
            normalized[normalized_key] = cleaned
            continue

        if value is None:
            normalized[normalized_key] = ""
            continue

        normalized[normalized_key] = str(value).strip()

    return normalized


def _is_question_answered(answer: Any) -> bool:
    if isinstance(answer, list):
        return any(str(item).strip() for item in answer)

    if isinstance(answer, bool):
        return True

    if isinstance(answer, str):
        return bool(answer.strip())

    if answer is None:
        return False

    return bool(str(answer).strip())


def _required_bowler_count_for_submission(
    squads: list[dict[str, Any]],
    events: list[dict[str, Any]],
    *,
    selected_event_id: str,
    selected_squad_id: str,
) -> int:
    def _event_player_count(event_row: dict[str, Any]) -> int:
        min_players = int(event_row.get("minPlayers") or 1)
        max_players = int(event_row.get("maxPlayers") or min_players)
        return max(min_players, max_players, 1)

    selected_event = next(
        (
            event for event in events
            if str(event.get("id") or "") == selected_event_id
        ),
        None,
    )
    if selected_event:
        return _event_player_count(selected_event)

    selected_squad = next(
        (
            squad for squad in squads
            if str(squad.get("id") or "") == selected_squad_id
        ),
        None,
    )
    if selected_squad:
        raw_squad_count = selected_squad.get("requiredBowlerCount")
        if raw_squad_count is None:
            raw_squad_count = selected_squad.get("required_bowler_count")

        try:
            squad_count = int(raw_squad_count)
        except (TypeError, ValueError):
            squad_count = 0

        if squad_count > 0:
            return squad_count

    squad_linked_events = [
        event for event in events
        if selected_squad_id
        and selected_squad_id in [str(value) for value in (event.get("connectedSquadIds") or [])]
    ]
    if squad_linked_events:
        return _event_player_count(squad_linked_events[0])

    if events:
        return _event_player_count(events[0])

    return 1


def _safe_iso_to_datetime(value: Any) -> datetime:
    raw = str(value or "").strip()
    if not raw:
        return datetime.now(timezone.utc)

    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc)

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _clean_email(value: Any) -> str:
    return _clean_text(value).lower()


def _confirmation_prefix(tournament_name: str) -> str:
    words = re.findall(r"[A-Za-z0-9]+", tournament_name or "")
    if not words:
        return "TC"
    if len(words) == 1:
        return words[0][:4].upper()
    return "".join(word[0] for word in words)[:5].upper()


def _next_confirmation_code(db: Session, tournament: models.TournamentCentral) -> str:
    year_match = re.match(r"(\d{4})", _clean_text(tournament.start_date))
    year = year_match.group(1) if year_match else str(datetime.now(timezone.utc).year)
    prefix = _confirmation_prefix(tournament.name)
    sequence = int(
        db.query(func.count(models.TcRegistration.id))
        .filter(models.TcRegistration.tournament_id == tournament.id)
        .scalar()
        or 0
    ) + 1
    return f"{prefix}-{year}-{sequence:04d}"


def _normalize_status_for_capacity(capacity: int, current_bowler_count: int, requested_bowler_count: int, waitlist_enabled: bool) -> str:
    if capacity <= 0:
        return "confirmed"

    if current_bowler_count + requested_bowler_count <= capacity:
        return "confirmed"

    if waitlist_enabled:
        return "waitlisted"

    raise HTTPException(status_code=409, detail="This squad is full")


def _normalize_legacy_bowlers(
    form: PublicRegistrationSubmissionForm,
    submitted_field_values: dict[str, str],
) -> list[dict[str, str]]:
    normalized_bowlers: list[dict[str, str]] = []
    for bowler in (form.bowlers or []):
        if not isinstance(bowler, dict):
            continue

        normalized_bowler = {
            str(key).strip().lower(): (value.strip() if isinstance(value, str) else _clean_text(value))
            for key, value in bowler.items()
            if str(key).strip()
        }
        normalized_bowlers.append(normalized_bowler)

    if not normalized_bowlers:
        normalized_bowlers = [submitted_field_values.copy()]

    return normalized_bowlers


@router.get("/tournaments")
def list_public_tournaments(
    response: Response,
    limit: int = Query(100, ge=1, le=500),
    source: Literal["all", "bw", "tc"] = Query("all"),
    tournament_id: Optional[int] = Query(None, gt=0),
    db: Session = Depends(get_db),
):
    """Directory of public tournaments, optionally limited to BW or TC."""
    tournaments = []
    if source != "tc":
        tournaments = (
            db.query(models.Tournament)
            .filter(
                models.Tournament.is_public.is_(True),
                models.Tournament.archived_at.is_(None),
                models.Tournament.id == tournament_id if tournament_id is not None else True,
            )
            .order_by(models.Tournament.id.desc())
            .limit(limit)
            .all()
        )

    tc_tournaments = []
    if source != "bw":
        tc_tournaments = (
            db.query(models.TournamentCentral)
            .filter(
                models.TournamentCentral.is_public.is_(True),
                models.TournamentCentral.id == tournament_id if tournament_id is not None else True,
            )
            .order_by(models.TournamentCentral.id.desc())
            .limit(limit)
            .all()
        )

    tc_tournament_ids = [t.id for t in tc_tournaments]
    tc_venue_ids = [t.venue_id for t in tc_tournaments if t.venue_id is not None]
    tc_venues_by_id: dict[int, models.TcVenue] = {}
    if tc_venue_ids:
        tc_venues = db.query(models.TcVenue).filter(models.TcVenue.id.in_(tc_venue_ids)).all()
        tc_venues_by_id = {venue.id: venue for venue in tc_venues}
    tc_registration_ready_ids: set[int] = set()
    tc_registration_deadlines: dict[int, str | None] = {}
    if tc_tournament_ids:
        tc_registration_ready_rows = (
            db.query(models.TournamentCentralSetupState)
            .filter(
                models.TournamentCentralSetupState.tournament_id.in_(tc_tournament_ids),
                models.TournamentCentralSetupState.is_published.is_(True),
            )
            .all()
        )
        tc_public_directory_ids = {
            int(row.tournament_id)
            for row in tc_registration_ready_rows
            if str((_published_setup_payload(row).get("details") or {}).get("visibility") or "public") == "public"
        }
        tc_registration_ready_ids = {
            int(row.tournament_id)
            for row in tc_registration_ready_rows
            if str((_published_setup_payload(row).get("details") or {}).get("visibility") or "public") == "public"
        }
        tc_registration_deadlines = {
            int(row.tournament_id): (
                _published_setup_payload(row).get("details") or {}
            ).get("registrationCloseIso")
            for row in tc_registration_ready_rows
        }

    tournament_ids = [t.id for t in tournaments]
    squad_count_by_tournament: dict[int, int] = {}
    bracket_stats_by_tournament: dict[int, tuple[Optional[object], int]] = {}
    score_stats_by_tournament: dict[int, tuple[int, int, int, int, int, int, int]] = {}
    if tournament_ids:
        squad_counts = (
            db.query(
                models.TournamentSquad.tournament_id,
                func.count(models.TournamentSquad.id),
            )
            .filter(models.TournamentSquad.tournament_id.in_(tournament_ids))
            .group_by(models.TournamentSquad.tournament_id)
            .all()
        )
        squad_count_by_tournament = {int(tid): int(count) for tid, count in squad_counts}

        bracket_stats = (
            db.query(
                models.BracketSnapshot.tournament_id,
                func.max(models.BracketSnapshot.updated_at),
                func.count(models.BracketSnapshot.id),
            )
            .filter(models.BracketSnapshot.tournament_id.in_(tournament_ids))
            .group_by(models.BracketSnapshot.tournament_id)
            .all()
        )
        bracket_stats_by_tournament = {
            int(tid): (updated_at, int(count))
            for tid, updated_at, count in bracket_stats
        }

        score_stats = (
            db.query(
                models.PlayerScore.tournament_id,
                func.count(models.PlayerScore.id),
                func.coalesce(func.sum(models.PlayerScore.game1_scratch), 0),
                func.coalesce(func.sum(models.PlayerScore.game2_scratch), 0),
                func.coalesce(func.sum(models.PlayerScore.game3_scratch), 0),
                func.coalesce(func.sum(models.PlayerScore.game1_with_handicap), 0),
                func.coalesce(func.sum(models.PlayerScore.game2_with_handicap), 0),
                func.coalesce(func.sum(models.PlayerScore.game3_with_handicap), 0),
            )
            .filter(models.PlayerScore.tournament_id.in_(tournament_ids))
            .group_by(models.PlayerScore.tournament_id)
            .all()
        )
        score_stats_by_tournament = {
            int(tid): (
                int(score_count),
                int(g1_s),
                int(g2_s),
                int(g3_s),
                int(g1_h),
                int(g2_h),
                int(g3_h),
            )
            for tid, score_count, g1_s, g2_s, g3_s, g1_h, g2_h, g3_h in score_stats
        }

    # Short cache: organizer edits should reach the public directory within seconds.
    _set_public_cache_headers(response, max_age=15, stale_while_revalidate=60)

    directory_rows: list[dict] = [
        {
            "id": t.id,
            "name": t.name,
            "slug": _slugify_tournament_name(t.name),
            "location": t.location,
            "venue": None,
            "latitude": None,
            "longitude": None,
            "state_code": state_code,
            "state_name": state_name,
            "start_date": t.start_date,
            "end_date": t.end_date,
            "squad_count": squad_count_by_tournament.get(t.id, 0),
            "public_url": f"/view/{_slugify_tournament_name(t.name)}",
            "has_logo": False,
            "logo_url": None,
            "last_activity_at": (
                bracket_stats_by_tournament.get(t.id, (None, 0))[0].isoformat()
                if bracket_stats_by_tournament.get(t.id, (None, 0))[0] is not None
                else None
            ),
            "live_fingerprint": (
                f"b:{bracket_stats_by_tournament.get(t.id, (None, 0))[1]}:"
                f"{int(bracket_stats_by_tournament.get(t.id, (None, 0))[0].timestamp()) if bracket_stats_by_tournament.get(t.id, (None, 0))[0] is not None else 0}|"
                f"s:{score_stats_by_tournament.get(t.id, (0, 0, 0, 0, 0, 0, 0))[0]}:"
                f"{score_stats_by_tournament.get(t.id, (0, 0, 0, 0, 0, 0, 0))[1]}:"
                f"{score_stats_by_tournament.get(t.id, (0, 0, 0, 0, 0, 0, 0))[2]}:"
                f"{score_stats_by_tournament.get(t.id, (0, 0, 0, 0, 0, 0, 0))[3]}:"
                f"{score_stats_by_tournament.get(t.id, (0, 0, 0, 0, 0, 0, 0))[4]}:"
                f"{score_stats_by_tournament.get(t.id, (0, 0, 0, 0, 0, 0, 0))[5]}:"
                f"{score_stats_by_tournament.get(t.id, (0, 0, 0, 0, 0, 0, 0))[6]}"
            ),
        }
        for t in tournaments
        for state_code, state_name in [_parse_location_state(t.location)]
    ]

    directory_rows.extend(
        {
            # Prefix with "tc-" so ids are unique across source tables in React list keys.
            "id": f"tc-{t.id}",
            "name": t.name,
            "slug": _slugify_tournament_name(t.name),
            "location": t.location,
            "venue": (
                {
                    "id": venue.id,
                    "name": venue.name,
                    "city": venue.city,
                    "state": venue.state,
                    "latitude": venue.latitude,
                    "longitude": venue.longitude,
                }
                if venue is not None
                else None
            ),
            "latitude": venue.latitude if venue is not None else None,
            "longitude": venue.longitude if venue is not None else None,
            "state_code": state_code,
            "state_name": state_name,
            "start_date": t.start_date,
            "end_date": t.end_date,
            "squad_count": _count_tc_squads_from_payload(t.squad_times),
            "public_url": None,
            "registration_url": (
                f"/api/v1/public/tc-tournament/{t.id}/registration"
                if t.id in tc_registration_ready_ids
                else None
            ),
            "registration_close_date": tc_registration_deadlines.get(t.id),
            "has_logo": bool(t.logo_blob),
            "logo_url": (
                f"/api/v1/public/tc-tournament/{t.id}/logo" if t.logo_blob else None
            ),
            "last_activity_at": None,
            "live_fingerprint": f"tc:{t.id}",
        }
        for t in tc_tournaments
        for venue in [tc_venues_by_id.get(t.venue_id or -1)]
        for state_code, state_name in [_parse_location_state(t.location)]
    )

    directory_rows.sort(
        key=lambda row: (
            row.get("start_date") or "",
            str(row.get("id") or ""),
        ),
        reverse=True,
    )

    return {
        "tournaments": directory_rows[:limit]
    }


@router.get("/tournament/{tournament_id}")
def get_public_tournament_info(
    tournament_id: int,
    response: Response,
    db: Session = Depends(get_db),
):
    """Tournament name, location, and squads — no auth required."""
    tournament = _get_tournament_or_404(db, tournament_id)
    squads = (
        db.query(models.TournamentSquad)
        .filter(models.TournamentSquad.tournament_id == tournament_id)
        .order_by(models.TournamentSquad.date, models.TournamentSquad.time)
        .all()
    )
    _set_public_cache_headers(response, max_age=60, stale_while_revalidate=300)
    return {
        "id": tournament.id,
        "name": tournament.name,
        "location": tournament.location,
        "squads": _format_public_squads(db, tournament.id, squads),
    }


@router.get("/tournament/by-name/{tournament_name}")
def get_public_tournament_info_by_name(
    tournament_name: str,
    response: Response,
    db: Session = Depends(get_db),
):
    """Tournament name, location, and squads via name lookup — no auth required."""
    tournament = _get_tournament_by_name_or_404(db, tournament_name)
    squads = (
        db.query(models.TournamentSquad)
        .filter(models.TournamentSquad.tournament_id == tournament.id)
        .order_by(models.TournamentSquad.date, models.TournamentSquad.time)
        .all()
    )
    _set_public_cache_headers(response, max_age=60, stale_while_revalidate=300)
    return {
        "id": tournament.id,
        "name": tournament.name,
        "location": tournament.location,
        "squads": _format_public_squads(db, tournament.id, squads),
    }


@router.get("/tournament/by-slug/{tournament_slug}")
def get_public_tournament_info_by_slug(
    tournament_slug: str,
    response: Response,
    db: Session = Depends(get_db),
):
    """Tournament name, location, and squads via slug lookup — no auth required."""
    tournament = _get_tournament_by_slug_or_404(db, tournament_slug)
    squads = (
        db.query(models.TournamentSquad)
        .filter(models.TournamentSquad.tournament_id == tournament.id)
        .order_by(models.TournamentSquad.date, models.TournamentSquad.time)
        .all()
    )
    _set_public_cache_headers(response, max_age=60, stale_while_revalidate=300)
    return {
        "id": tournament.id,
        "name": tournament.name,
        "location": tournament.location,
        "squads": _format_public_squads(db, tournament.id, squads),
    }


@router.get("/tc-tournament/{tournament_id}/logo")
def get_public_tc_tournament_logo(
    tournament_id: int,
    response: Response,
    db: Session = Depends(get_db),
):
    """Public logo file for published Tournament Central tournaments."""
    tournament = db.query(models.TournamentCentral).filter(
        models.TournamentCentral.id == tournament_id,
        models.TournamentCentral.is_public.is_(True),
    ).first()

    if not tournament or not tournament.logo_blob:
        raise HTTPException(status_code=404, detail="Tournament logo not found")

    _set_public_cache_headers(response, max_age=60, stale_while_revalidate=300)

    headers = {}
    if tournament.logo_file_name:
        headers["Content-Disposition"] = f'inline; filename="{tournament.logo_file_name}"'

    return Response(
        content=tournament.logo_blob,
        media_type=tournament.logo_mime_type or "application/octet-stream",
        headers=headers,
    )


def _public_side_event(raw: Any) -> dict:
    settings = normalize_side_event(raw)
    brackets = raw.get("brackets") if isinstance(raw, dict) and isinstance(raw.get("brackets"), dict) else {}
    return {
        "kind": settings.kind,
        "allowQuantity": settings.allow_quantity,
        "maxQuantity": settings.max_quantity,
        "per": settings.per,
        "brackets": {
            "scoring": settings.scoring,
            "size": brackets.get("size") if isinstance(brackets.get("size"), int) else 8,
            "firstPlaceCents": brackets.get("firstPlaceCents") if isinstance(brackets.get("firstPlaceCents"), int) else 3000,
            "secondPlaceCents": brackets.get("secondPlaceCents") if isinstance(brackets.get("secondPlaceCents"), int) else 1000,
            "houseCents": brackets.get("houseCents") if isinstance(brackets.get("houseCents"), int) else 0,
            "refundUnfilled": brackets.get("refundUnfilled") is not False,
        } if settings.kind == "brackets" else None,
    }


@router.get("/tc-tournament/{tournament_id}/registration")
def get_public_tc_tournament_registration_config(
    tournament_id: int,
    response: Response,
    db: Session = Depends(get_db),
):
    """Published Tournament Central registration config for public sign-up modal."""
    tournament = db.query(models.TournamentCentral).filter(
        models.TournamentCentral.id == tournament_id,
        models.TournamentCentral.is_public.is_(True),
    ).first()
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")

    state = db.query(models.TournamentCentralSetupState).filter(
        models.TournamentCentralSetupState.tournament_id == tournament_id,
        models.TournamentCentralSetupState.is_published.is_(True),
    ).first()
    if not state:
        raise HTTPException(status_code=404, detail="Registration setup not available")

    # Serialize concurrent registration writes per tournament on databases that support row locks.
    db.query(models.TournamentCentral).filter(
        models.TournamentCentral.id == tournament_id
    ).with_for_update().first()

    payload = _published_setup_payload(state)

    events = [
        event for event in (payload.get("events") or [])
        if isinstance(event, dict) and bool(event.get("enabled", True))
    ]
    divisions = [
        division for division in (payload.get("divisions") or [])
        if isinstance(division, dict) and bool(division.get("enabled", True))
    ]
    squads = [
        squad for squad in (payload.get("squads") or [])
        if isinstance(squad, dict)
    ]
    fields = [
        field for field in (payload.get("fields") or [])
        if isinstance(field, dict) and field.get("mode") != "dont-ask"
    ]
    questions = [
        question for question in (payload.get("questions") or [])
        if isinstance(question, dict) and bool(question.get("enabled", True))
    ]
    # Fees and side events bowlers can buy, with side-event settings filled in for older setups.
    fees = [
        {
            "id": str(fee.get("id")),
            "name": str(fee.get("name") or ""),
            "amountCents": max(int(fee["amountCents"]), 0) if isinstance(fee.get("amountCents"), (int, float)) and not isinstance(fee.get("amountCents"), bool) else 0,
            "required": bool(fee.get("required")),
            "displayOrder": fee.get("displayOrder") or 0,
            "eventIds": fee.get("eventIds") if isinstance(fee.get("eventIds"), list) else [],
            "divisionIds": fee.get("divisionIds") if isinstance(fee.get("divisionIds"), list) else [],
            "squadIds": fee.get("squadIds") if isinstance(fee.get("squadIds"), list) else [],
            "sideEvent": _public_side_event(fee.get("sideEvent")),
        }
        for fee in enabled_fees(payload.get("fees"))
    ]

    details = payload.get("details") if isinstance(payload.get("details"), dict) else {}
    public_detail_keys = (
        "tournamentType",
        "organizer",
        "contactName",
        "supportEmail",
        "supportPhone",
        "contactNote",
        "rulesText",
        "registrationOpenIso",
        "registrationCloseIso",
        "registrationOpenTime",
        "registrationCloseTime",
        "timezone",
    )
    counts = dict(
        db.query(models.TcEntry.squad_config_id, func.count(models.TcEntryBowler.id))
        .join(models.TcEntryBowler, models.TcEntryBowler.entry_id == models.TcEntry.id)
        .filter(
            models.TcEntry.tournament_id == tournament_id,
            models.TcEntry.status.in_(("pending", "confirmed")),
        )
        .group_by(models.TcEntry.squad_config_id)
        .all()
    )
    squads = [
        {**squad, "registeredCount": counts.get(str(squad.get("id")), 0)}
        for squad in squads
    ]
    documents = (
        db.query(
            models.TcTournamentDocument.id,
            models.TcTournamentDocument.file_name,
            models.TcTournamentDocument.doc_type,
        )
        .filter(
            models.TcTournamentDocument.tournament_id == tournament_id,
            models.TcTournamentDocument.doc_type.in_(
                ("rules", "flyer", "oil_pattern", "entry_form", "notice")
            ),
        )
        .order_by(models.TcTournamentDocument.id)
        .all()
    )
    _set_public_cache_headers(response, max_age=15, stale_while_revalidate=60)
    return {
        "tournament_id": tournament.id,
        "tournament_name": tournament.name,
        "events": events,
        "divisions": divisions,
        "squads": squads,
        "fields": fields,
        "questions": questions,
        "fees": fees,
        "start_date": _clean_text(details.get("startDateIso")) or _clean_text(tournament.start_date) or None,
        "details": {
            key: details[key] for key in public_detail_keys if details.get(key)
        },
        "documents": [
            {
                "name": document.file_name,
                "kind": document.doc_type,
                "url": (
                    f"/api/v1/public/tc-tournament/{tournament_id}"
                    f"/documents/{document.id}"
                ),
            }
            for document in documents
        ],
    }


@router.get("/tc-tournament/{tournament_id}/documents/{document_id}")
def download_public_tc_document(
    tournament_id: int, document_id: int, db: Session = Depends(get_db)
):
    document = (
        db.query(models.TcTournamentDocument)
        .join(
            models.TournamentCentral,
            models.TournamentCentral.id == models.TcTournamentDocument.tournament_id,
        )
        .filter(
            models.TcTournamentDocument.id == document_id,
            models.TcTournamentDocument.tournament_id == tournament_id,
            models.TcTournamentDocument.doc_type.in_(
                ("rules", "flyer", "oil_pattern", "entry_form", "notice")
            ),
            models.TournamentCentral.is_public.is_(True),
            models.TournamentCentral.is_published.is_(True),
        )
        .first()
    )
    if document is None:
        raise HTTPException(status_code=404, detail="Tournament document not found")
    return Response(
        content=document.file_blob,
        media_type=document.mime_type,
        headers={
            "Content-Disposition": build_content_disposition(document.file_name),
            "X-Content-Type-Options": "nosniff",
        },
    )


# Faster than any person could fill in a registration form.
MIN_HUMAN_FILL_SECONDS = 3.0


def looks_like_a_bot(trap_value: Optional[str], fill_seconds: Optional[float]) -> bool:
    """True when the hidden trap field was filled in, or the form was sent faster than a person could."""
    if (trap_value or "").strip():
        return True
    return fill_seconds is not None and 0 <= fill_seconds < MIN_HUMAN_FILL_SECONDS


@dataclass
class PreparedRegistration:
    """A checked and priced registration form, ready to save as a new registration or an edit."""

    bowlers: list[dict[str, str]]
    event: dict
    division: Optional[dict]
    squad: Optional[dict]
    questions: list[dict]
    answers: list[dict[str, Any]]
    side_events: list
    status: str
    subtotal_cents: int
    fees_cents: int
    total_cents: int


def prepare_registration(
    db: Session,
    tournament: models.TournamentCentral,
    state: models.TournamentCentralSetupState,
    form: "PublicRegistrationSubmissionForm",
    *,
    existing_entry: Optional[models.TcEntry] = None,
    existing_status: Optional[str] = None,
) -> PreparedRegistration:
    """Run every registration rule on a form. Raises HTTPException with a message for the bowler.

    ``existing_entry`` is the entry being edited: its own bowlers don't count against squad
    capacity, a squad's sign-up deadline only applies when moving to a new squad, and staying in
    the same squad keeps ``existing_status``.
    """
    state_payload = _published_setup_payload(state)
    configured_fields = [
        field for field in (state_payload.get("fields") or [])
        if isinstance(field, dict) and field.get("mode") != "dont-ask"
    ]
    required_fields = [
        field for field in configured_fields
        if str(field.get("mode") or "").strip().lower() == "required"
    ]

    submitted_field_values = {
        str(key).strip().lower(): (value.strip() if isinstance(value, str) else _clean_text(value))
        for key, value in (form.fieldValues or {}).items()
        if str(key).strip()
    }

    # Backward-compatible fallback for legacy clients still sending fixed keys only.
    legacy_key_map = {
        "first_name": form.firstName,
        "last_name": form.lastName,
        "email": form.email,
        "phone": form.phone,
        "usbc_number": form.usbcNumber,
    }
    for key, value in legacy_key_map.items():
        if key not in submitted_field_values and isinstance(value, str) and value.strip():
            submitted_field_values[key] = value.strip()

    normalized_bowlers = _normalize_legacy_bowlers(form, submitted_field_values)

    events = [
        event for event in (state_payload.get("events") or [])
        if isinstance(event, dict) and bool(event.get("enabled", True))
    ]
    divisions = [
        division for division in (state_payload.get("divisions") or [])
        if isinstance(division, dict) and bool(division.get("enabled", True))
    ]
    squads = [
        squad for squad in (state_payload.get("squads") or [])
        if isinstance(squad, dict)
    ]

    required_bowler_count = _required_bowler_count_for_submission(
        squads,
        events,
        selected_event_id=form.eventId,
        selected_squad_id=form.squadId,
    )

    if len(normalized_bowlers) != required_bowler_count:
        raise HTTPException(
            status_code=400,
            detail=f"This event requires {required_bowler_count} bowler form{'s' if required_bowler_count != 1 else ''}",
        )

    missing_required = None
    for bowler_index, bowler_values in enumerate(normalized_bowlers):
        for field in required_fields:
            field_key = str(field.get("key") or "").strip().lower()
            if not field_key:
                continue

            if not bowler_values.get(field_key, "").strip():
                label = str(field.get("customLabel") or field.get("label") or field_key)
                missing_required = f"Bowler {bowler_index + 1}: {label} is required"
                break
        if missing_required:
            break

    if missing_required:
        raise HTTPException(status_code=400, detail=missing_required)

    event = next((row for row in events if str(row.get("id") or "") == form.eventId), None)
    if not event:
        raise HTTPException(status_code=400, detail="Selected event is invalid")

    division = None
    if form.divisionId:
        division = next((row for row in divisions if str(row.get("id") or "") == form.divisionId), None)
        if not division:
            raise HTTPException(status_code=400, detail="Selected division is invalid")

    squad = None
    if form.squadId:
        squad = next((row for row in squads if str(row.get("id") or "") == form.squadId), None)
        if not squad:
            raise HTTPException(status_code=400, detail="Selected squad is invalid")

    if bool(event.get("requireDivision")) and not form.divisionId:
        raise HTTPException(status_code=400, detail="A division selection is required for this event")

    if bool(event.get("requireSquad")) and not form.squadId:
        raise HTTPException(status_code=400, detail="A squad selection is required for this event")

    connected_division_ids = [str(value) for value in (event.get("connectedDivisionIds") or [])]
    if form.divisionId and form.divisionId not in connected_division_ids:
        raise HTTPException(status_code=400, detail="Selected division is not available for this event")

    connected_squad_ids = [str(value) for value in (event.get("connectedSquadIds") or [])]
    if form.squadId and form.squadId not in connected_squad_ids:
        raise HTTPException(status_code=400, detail="Selected squad is not available for this event")

    moving_squad = existing_entry is None or (existing_entry.squad_config_id or "") != (form.squadId or "")
    if squad and moving_squad:
        deadline_iso = _clean_text(squad.get("registrationDeadlineIso"))
        if deadline_iso:
            try:
                deadline_date = datetime.fromisoformat(deadline_iso).date()
            except ValueError:
                deadline_date = None
            if deadline_date and datetime.now(timezone.utc).date() > deadline_date:
                raise HTTPException(status_code=400, detail="Registration deadline has passed for this squad")

    configured_questions = [
        question for question in (state_payload.get("questions") or [])
        if isinstance(question, dict) and bool(question.get("enabled", True))
    ]
    required_questions = [
        question for question in configured_questions
        if bool(question.get("required", False))
    ]

    normalized_bowler_question_answers = [
        _normalize_public_question_answers(answer_set)
        for answer_set in (form.bowlerQuestionAnswers or [])
        if isinstance(answer_set, dict)
    ]

    if not normalized_bowler_question_answers:
        normalized_bowler_question_answers = [
            _normalize_public_question_answers(form.questionAnswers)
        ]

    while len(normalized_bowler_question_answers) < required_bowler_count:
        normalized_bowler_question_answers.append({})

    normalized_bowler_question_answers = normalized_bowler_question_answers[:required_bowler_count]

    for bowler_index, answer_set in enumerate(normalized_bowler_question_answers):
        for question in required_questions:
            question_id = str(question.get("id") or "").strip()
            if not question_id:
                continue

            if _is_question_answered(answer_set.get(question_id)):
                continue

            question_label = str(question.get("label") or "Required question")
            raise HTTPException(
                status_code=400,
                detail=f"Bowler {bowler_index + 1}: {question_label} is required",
            )

    if existing_entry is None and not form.acceptTerms:
        raise HTTPException(status_code=400, detail="Tournament terms must be accepted")

    # Setups that ask gender as a custom "Gender" question (rather than the built-in field) still count.
    gender_question_ids = [
        str(question.get("id") or "")
        for question in configured_questions
        if _clean_text(question.get("label")).lower() == "gender"
    ]
    for bowler_index, bowler_values in enumerate(normalized_bowlers):
        if normalize_gender(bowler_values.get("gender")) or bowler_index >= len(normalized_bowler_question_answers):
            continue
        answers = normalized_bowler_question_answers[bowler_index]
        for question_id in gender_question_ids:
            answer = answers.get(question_id)
            if isinstance(answer, str) and normalize_gender(answer):
                bowler_values["gender"] = answer
                break

    if not form.override_eligibility:
        details = state_payload.get("details") if isinstance(state_payload.get("details"), dict) else {}
        eligibility_problems = check_registration_eligibility(
            event=event,
            division=division,
            bowlers=normalized_bowlers,
            reference_date=parse_reference_date(details.get("startDateIso")) or parse_reference_date(tournament.start_date),
        )
        if eligibility_problems:
            raise HTTPException(
                status_code=400,
                detail="These bowlers can't enter as entered: " + " ".join(eligibility_problems),
            )

    try:
        priced_side_events = price_side_events(
            state_payload.get("fees"),
            [selection.model_dump() for selection in form.side_events],
            event_id=form.eventId,
            division_id=form.divisionId,
            squad_id=form.squadId,
            bowler_count=len(normalized_bowlers),
        )
    except SideEventError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    capacity = 0
    waitlist_enabled = False
    if squad:
        try:
            capacity = int(squad.get("capacity") or 0)
        except (TypeError, ValueError):
            capacity = 0
        waitlist_enabled = bool(squad.get("waitlistEnabled", False))

    active_entry_statuses = ("pending", "confirmed", "waitlisted")
    current_bowler_count = 0
    if squad and form.squadId:
        current_bowler_count = int(
            db.query(func.count(models.TcEntryBowler.id))
            .join(models.TcEntry, models.TcEntry.id == models.TcEntryBowler.entry_id)
            .filter(
                models.TcEntry.tournament_id == tournament.id,
                models.TcEntry.squad_config_id == form.squadId,
                models.TcEntry.status.in_(active_entry_statuses),
                models.TcEntry.id != (existing_entry.id if existing_entry is not None else -1),
            )
            .scalar()
            or 0
        )

    if existing_entry is not None and not moving_squad and existing_status:
        # Staying in the same squad keeps the place they have (confirmed, or their spot on the waitlist).
        registration_status = existing_status
    else:
        registration_status = _normalize_status_for_capacity(
            capacity,
            current_bowler_count,
            required_bowler_count,
            waitlist_enabled,
        )

    event_entry_fee_cents = int(event.get("entryFeeCents") or 0)
    subtotal_cents = max(event_entry_fee_cents, 0)
    side_event_fees_cents = sum(line.total_cents for line in priced_side_events)
    total_cents = subtotal_cents + side_event_fees_cents

    return PreparedRegistration(
        bowlers=normalized_bowlers,
        event=event,
        division=division,
        squad=squad,
        questions=configured_questions,
        answers=normalized_bowler_question_answers,
        side_events=priced_side_events,
        status=registration_status,
        subtotal_cents=subtotal_cents,
        fees_cents=side_event_fees_cents,
        total_cents=total_cents,
    )


@router.post("/tc-tournament/{tournament_id}/registration")
def submit_public_tc_tournament_registration(
    tournament_id: int,
    payload: PublicRegistrationSubmissionRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    token: Optional[str] = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
):
    """Persist a public registration submission as relational registration records."""
    tournament = db.query(models.TournamentCentral).filter(
        models.TournamentCentral.id == tournament_id,
        models.TournamentCentral.is_public.is_(True),
    ).first()
    if not tournament:
        raise HTTPException(status_code=404, detail="Tournament not found")

    state = db.query(models.TournamentCentralSetupState).filter(
        models.TournamentCentralSetupState.tournament_id == tournament_id,
        models.TournamentCentralSetupState.is_published.is_(True),
    ).first()
    if not state:
        raise HTTPException(status_code=404, detail="Registration setup not available")

    form = payload.form
    idempotency_record = None

    # Bots get an ordinary-looking answer so they don't learn what gave them away; nothing is saved.
    if not form.override_eligibility and looks_like_a_bot(form.company_website, form.fill_seconds):
        logger.warning(
            "Ignored a registration that looks automated",
            extra={"tournament_id": tournament_id, "fill_seconds": form.fill_seconds},
        )
        return {"status": "pending", "registration_id": "Received", "submission_id": "Received",
                "submitted_at": datetime.now(timezone.utc).isoformat(), "subtotal_cents": 0,
                "fees_cents": 0, "total_cents": 0, "side_events": []}

    # Only signed-in tournament staff who can manage entries may register a bowler past eligibility rules.
    if form.override_eligibility:
        staff_user = get_current_user(request, token, db)
        if not user_has_tc_tournament_permission(db, tournament, staff_user, "manage_entries"):
            raise HTTPException(
                status_code=403,
                detail="Only tournament staff who manage entries can register a bowler who doesn't meet the rules.",
            )

    if idempotency_key:
        replay_or_record = begin_request(
            db,
            endpoint_scope=f"public:tc-registration:{tournament_id}",
            idempotency_key=idempotency_key,
            request_payload=payload.model_dump(mode="json"),
            user_id=None,
        )
        if isinstance(replay_or_record, IdempotencyReplay):
            return replay_or_record.response_body
        idempotency_record = replay_or_record

    prepared = prepare_registration(db, tournament, state, form)
    normalized_bowlers = prepared.bowlers
    event, division, squad = prepared.event, prepared.division, prepared.squad
    configured_questions = prepared.questions
    normalized_bowler_question_answers = prepared.answers
    priced_side_events = prepared.side_events
    registration_status = entry_status = prepared.status
    subtotal_cents = prepared.subtotal_cents
    side_event_fees_cents = prepared.fees_cents
    total_cents = prepared.total_cents

    submission_id = _next_confirmation_code(db, tournament)
    submitted_at = _safe_iso_to_datetime(payload.submittedAt)
    now_dt = datetime.now(timezone.utc)


    registration = models.TcRegistration(
        confirmation_code=submission_id,
        tournament_id=tournament_id,
        account_user_id=None,
        contact_first_name=_clean_text(form.firstName),
        contact_last_name=_clean_text(form.lastName),
        contact_email=_clean_email(form.email),
        contact_phone=_clean_text(form.phone) or None,
        status=registration_status,
        payment_status="unpaid",
        subtotal_cents=subtotal_cents,
        fees_cents=side_event_fees_cents,
        total_cents=total_cents,
        currency="USD",
        notes=_clean_text(form.notes) or None,
        terms_accepted_at=now_dt,
        submitted_at=submitted_at,
        created_at=now_dt,
        updated_at=now_dt,
        source="organizer" if form.override_eligibility else "public",
    )
    db.add(registration)
    db.flush()

    bowler_records: list[models.TcRegistrationBowler] = []
    for bowler_values in normalized_bowlers:
        average_value = bowler_values.get("average")
        try:
            average_number = int(str(average_value).strip()) if str(average_value).strip() else None
        except ValueError:
            average_number = None

        bowler_record = models.TcRegistrationBowler(
            registration_id=registration.id,
            tournament_id=tournament_id,
            user_id=None,
            first_name=_clean_text(bowler_values.get("first_name")),
            last_name=_clean_text(bowler_values.get("last_name")),
            email=_clean_email(bowler_values.get("email")) or None,
            phone=_clean_text(bowler_values.get("phone")) or None,
            usbc_number=_clean_text(bowler_values.get("usbc_number")) or None,
            average=average_number,
            date_of_birth=_clean_text(bowler_values.get("date_of_birth")) or None,
            gender=normalize_gender(bowler_values.get("gender")),
            address=_clean_text(bowler_values.get("address")) or None,
            city=_clean_text(bowler_values.get("city")) or None,
            state=_clean_text(bowler_values.get("state")) or None,
            zip_code=_clean_text(bowler_values.get("zip") or bowler_values.get("zip_code")) or None,
        )
        db.add(bowler_record)
        bowler_records.append(bowler_record)

    db.flush()

    entry = models.TcEntry(
        registration_id=registration.id,
        tournament_id=tournament_id,
        event_config_id=form.eventId,
        event_name_snapshot=_clean_text(event.get("name")) or form.eventId,
        division_config_id=form.divisionId or None,
        division_name_snapshot=_clean_text(division.get("name")) if division else None,
        squad_config_id=form.squadId or None,
        squad_name_snapshot=_clean_text(squad.get("name")) if squad else None,
        squad_date_snapshot=_clean_text(squad.get("dateIso")) if squad else None,
        squad_time_snapshot=_clean_text(squad.get("startTime")) if squad else None,
        entry_number=None,
        reentry_number=0,
        status=entry_status,
        entry_fee_cents=subtotal_cents,
    )
    db.add(entry)
    db.flush()

    for index, bowler_record in enumerate(bowler_records):
        db.add(models.TcEntryBowler(
            entry_id=entry.id,
            bowler_id=bowler_record.id,
            position=index + 1,
            role=None,
        ))

    question_by_id = {
        str(question.get("id") or ""): question
        for question in configured_questions
        if str(question.get("id") or "").strip()
    }
    for bowler_index, answer_set in enumerate(normalized_bowler_question_answers):
        bowler_record = bowler_records[min(bowler_index, len(bowler_records) - 1)] if bowler_records else None
        for question_id, answer_value in answer_set.items():
            if not _is_question_answered(answer_value):
                continue
            question_snapshot = question_by_id.get(question_id)
            question_label = _clean_text((question_snapshot or {}).get("label") if question_snapshot else "") or question_id
            db.add(models.TcRegistrationAnswer(
                registration_id=registration.id,
                entry_id=entry.id,
                bowler_id=bowler_record.id if bowler_record else None,
                question_config_id=question_id,
                question_label_snapshot=question_label,
                answer_json={"value": answer_value},
            ))

    for line in priced_side_events:
        bowler_record = bowler_records[line.bowler_index] if line.bowler_index is not None else None
        db.add(models.TcRegistrationSideEvent(
            registration_id=registration.id,
            tournament_id=tournament_id,
            bowler_id=bowler_record.id if bowler_record else None,
            fee_config_id=line.fee_id,
            name_snapshot=line.name[:255],
            kind=line.kind,
            scoring=line.scoring,
            quantity=line.quantity,
            unit_cents=line.unit_cents,
            total_cents=line.total_cents,
        ))

    response_body = {
        "status": registration_status,
        "registration_id": registration.confirmation_code,
        "submission_id": registration.confirmation_code,
        "submitted_at": registration.submitted_at.isoformat(),
        "subtotal_cents": subtotal_cents,
        "fees_cents": side_event_fees_cents,
        "total_cents": total_cents,
        "side_events": [line.as_response() for line in priced_side_events],
    }

    try:
        if idempotency_record:
            complete_request(db, idempotency_record, status_code=200, response_body=response_body)
        db.commit()
    except Exception as error:
        db.rollback()
        if idempotency_record:
            try:
                fail_request(db, idempotency_record)
                db.commit()
            except Exception:
                db.rollback()
        logger.error(
            "Failed to persist public registration",
            extra={
                "tournament_id": tournament_id,
                "error": str(error),
            },
        )
        raise HTTPException(status_code=500, detail="Failed to submit registration")

    # The registration is saved; the emails are best effort and sent after the response.
    # Everyone on the registration gets a confirmation.
    try:
        confirmation_emails = tc_emails.build_registration_confirmations(db, registration)
        if confirmation_emails:
            background_tasks.add_task(
                tc_emails.send_email_batch, confirmation_emails, log_context="tc-registration-confirmation",
            )
    except Exception:
        logger.exception("Could not prepare registration confirmation email", extra={"tournament_id": tournament_id})
    # The organizer gets the details when they have new-registration emails turned on.
    try:
        organizer_notice = tc_emails.build_organizer_registration_notice(db, registration)
        if organizer_notice is not None:
            background_tasks.add_task(
                tc_emails.send_email, organizer_notice, log_context="tc-organizer-registration-notice",
            )
    except Exception:
        logger.exception("Could not prepare organizer registration notice", extra={"tournament_id": tournament_id})

    return response_body


@router.get("/tournament/{tournament_id}/bowlers")
def get_public_bowlers(
    tournament_id: int,
    squad_id: Optional[int] = Query(None),
    response: Response = None,
    db: Session = Depends(get_db),
):
    """Bowler list for the public view — no auth required."""
    _get_tournament_or_404(db, tournament_id)

    query = db.query(models.TournamentPlayer).filter(
        models.TournamentPlayer.tournament_id == tournament_id
    )
    if squad_id:
        query = query.filter(models.TournamentPlayer.squad_id == squad_id)

    players = query.order_by(
        models.TournamentPlayer.lane,
        models.TournamentPlayer.full_name,
    ).all()

    if response is not None:
        _set_public_cache_headers(response, max_age=30, stale_while_revalidate=120)

    return [
        {
            "id": p.id,
            "full_name": p.full_name,
            "lane": p.lane,
            "average": p.average,
            "division": normalize_division(p.division),
            "handicap_entry_count": p.handicap_entry_count or 0,
            "scratch_entry_count": p.scratch_entry_count or 0,
            "program_entry_counts": normalize_bowler_bracket_entries(
                p.program_entry_counts,
                handicap_entries=p.handicap_entry_count,
                scratch_entries=p.scratch_entry_count,
            ),
        }
        for p in players
    ]


@router.get("/tournament/{tournament_id}/brackets")
def get_public_brackets(
    tournament_id: int,
    squad_id: Optional[int] = Query(None),
    response: Response = None,
    db: Session = Depends(get_db),
):
    """Saved bracket data for the public view — no auth required."""
    _get_tournament_or_404(db, tournament_id)

    if response is not None:
        _set_public_cache_headers(response, max_age=15, stale_while_revalidate=45)

    data = load_brackets_simple(db, tournament_id, squad_id)
    if not data:
        return {"bracket_groups": [], "no_brackets": True}

    return {
        "tournament_id": tournament_id,
        "squad_id": squad_id,
        "bracket_groups": data.get("bracket_groups", []),
    }


@router.get("/tournament/{tournament_id}/winners")
def get_public_winners(
    tournament_id: int,
    squad_id: Optional[int] = Query(None),
    response: Response = None,
    db: Session = Depends(get_db),
):
    """Winner summary for the public view — no auth required."""
    _get_tournament_or_404(db, tournament_id)

    if response is not None:
        _set_public_cache_headers(response, max_age=15, stale_while_revalidate=60)

    data = load_generated_brackets(db, tournament_id, squad_id)
    if not data:
        return {"all_winners": [], "no_data": True}

    try:
        # get_tournament_winners_summary uses legacy bracket keys; use
        # bracket_groups if present so all program types are covered.
        groups = data.get("bracket_groups", [])
        if groups:
            all_winners = []
            for group in groups:
                group_name = group.get("name", group.get("key", ""))
                for i, bracket in enumerate(group.get("brackets", [])):
                    winners_info = extract_bracket_winners(bracket)
                    for winner in winners_info.get("winners", []):
                        winner["bracket_name"] = f"{group_name} Bracket {i + 1}"
                        winner["bracket_group"] = group.get("key", "")
                        all_winners.append(winner)
            return {"all_winners": all_winners}

        summary = get_tournament_winners_summary(data)
        return summary
    except Exception as e:
        logger.error(f"Error building winners summary: {e}")
        return {"all_winners": [], "error": True}


@router.get("/tournament/{tournament_id}/scores")
def get_public_scores(
    tournament_id: int,
    squad_id: Optional[int] = Query(None),
    response: Response = None,
    db: Session = Depends(get_db),
):
    """Live scores for the side pots leaderboard — no auth required."""
    _get_tournament_or_404(db, tournament_id)

    # Scores are live-changing; keep cache very short.
    if response is not None:
        _set_public_cache_headers(response, max_age=5, stale_while_revalidate=10)

    query = (
        db.query(models.PlayerScore, models.TournamentPlayer.full_name)
        .join(models.TournamentPlayer, models.PlayerScore.player_id == models.TournamentPlayer.id)
        .filter(models.PlayerScore.tournament_id == tournament_id)
    )
    if squad_id:
        query = query.filter(models.PlayerScore.squad_id == squad_id)

    rows = query.all()
    return [
        {
            "player_id": score.player_id,
            "player_name": full_name,
            "game1_scratch": score.game1_scratch,
            "game2_scratch": score.game2_scratch,
            "game3_scratch": score.game3_scratch,
            "game1_with_handicap": score.game1_with_handicap,
            "game2_with_handicap": score.game2_with_handicap,
            "game3_with_handicap": score.game3_with_handicap,
        }
        for score, full_name in rows
    ]


@router.get("/tournament/{tournament_id}/side-pots")
def get_public_side_pots(
    tournament_id: int,
    squad_id: Optional[int] = Query(None),
    response: Response = None,
    db: Session = Depends(get_db),
):
    """Backend-authoritative side-pot summaries for the public tournament view."""
    _get_tournament_or_404(db, tournament_id)

    if response is not None:
        _set_public_cache_headers(response, max_age=5, stale_while_revalidate=10)

    accounting = calculate_side_pot_accounting(db, tournament_id, squad_id)
    # House money is for the organizer only; the public sees pots and winners.
    accounting.pop("house_take", None)
    for summary in accounting.get("summaries", []):
        summary.pop("house_take", None)
        summary.pop("collected", None)
    return accounting
