from app.core import models


def _create_tournament(client, headers, name="Friday Classic"):
    response = client.post(
        "/api/v1/tournaments",
        headers=headers,
        json={"name": name, "squad_times": {}, "is_public": False},
    )
    assert response.status_code == 200
    return response.json()


def test_create_and_update_are_audited(api_client, auth_identity):
    tournament = _create_tournament(api_client, auth_identity.headers)
    update = api_client.put(
        f"/api/v1/tournaments/{tournament['id']}",
        headers=auth_identity.headers,
        json={"name": "Friday Classic Finals", "location": "Lane 12", "squad_times": {}, "is_public": True},
    )
    assert update.status_code == 200

    response = api_client.get(
        f"/api/v1/tournament-activity/{tournament['id']}", headers=auth_identity.headers
    )
    assert response.status_code == 200
    events = response.json()
    assert [event["event_type"] for event in events] == [
        "tournament.settings_updated", "tournament.created"
    ]
    assert events[0]["before_values"]["name"] == "Friday Classic"
    assert events[0]["after_values"]["name"] == "Friday Classic Finals"
    assert events[0]["user_display_name"] == "Test User"


def test_activity_is_private_to_tournament_owner(api_client, auth_identity, make_user, make_auth_headers):
    tournament = _create_tournament(api_client, auth_identity.headers)
    other = make_user("other_operator")
    response = api_client.get(
        f"/api/v1/tournament-activity/{tournament['id']}", headers=make_auth_headers(other)
    )
    assert response.status_code == 403


def test_activity_limit_is_enforced(api_client, auth_identity, db_session):
    tournament = _create_tournament(api_client, auth_identity.headers)
    for index in range(3):
        db_session.add(models.TournamentAuditLog(
            tournament_id=tournament["id"], event_type="test.event", user_id=auth_identity.user.id,
            user_display_name="Test User", summary=f"Event {index}",
        ))
    db_session.commit()
    response = api_client.get(
        f"/api/v1/tournament-activity/{tournament['id']}?limit=2", headers=auth_identity.headers
    )
    assert response.status_code == 200
    assert len(response.json()) == 2


def test_activity_times_are_marked_utc(api_client, auth_identity):
    # Stored timestamps are naive UTC; without a marker the browser read them as local time.
    tournament = _create_tournament(api_client, auth_identity.headers)
    response = api_client.get(
        f"/api/v1/tournament-activity/{tournament['id']}", headers=auth_identity.headers
    )
    assert response.status_code == 200
    created_at = response.json()[0]["created_at"]
    assert created_at.endswith("+00:00"), created_at


def test_utc_isoformat_marks_naive_and_keeps_aware_offsets():
    from datetime import datetime, timedelta, timezone

    from app.core.utc import utc_isoformat

    assert utc_isoformat(datetime(2026, 12, 1, 15, 28)) == "2026-12-01T15:28:00+00:00"
    denver = timezone(timedelta(hours=-7))
    assert utc_isoformat(datetime(2026, 12, 1, 8, 28, tzinfo=denver)) == "2026-12-01T08:28:00-07:00"
    assert utc_isoformat(None) is None
