from app.core import models


def _setup(db_session, auth_identity):
    tournament = models.Tournament(user_id=auth_identity.user.id, name="Balance Event", squad_times="{}", is_public=False)
    db_session.add(tournament)
    db_session.flush()
    db_session.add(models.TournamentBracketSettings(
        tournament_id=tournament.id, bracket_size=8, default_entry_fee=5,
        side_pots_settings={
            "entry_fee": 5, "prize_amount": 4,
            "pots": [{"key": "high_game_scratch", "name": "High Game Scratch", "enabled": True},
                     {"key": "high_game_handicap", "name": "High Game Handicap", "enabled": True}],
        },
    ))

    def bowler(name, *, handicap=0, scratch=0, pots=(), paid=0):
        player = models.TournamentPlayer(
            tournament_id=tournament.id, user_id=auth_identity.user.id, squad_id=1, full_name=name, average=180,
            handicap_entry_count=handicap, scratch_entry_count=scratch,
            program_entry_counts={"handicap": handicap, "scratch": scratch},
            side_pot_entries={key: True for key in pots}, amount_paid=paid,
        )
        db_session.add(player)
        return player

    players = {
        "paid": bowler("Paid Pat", handicap=2, scratch=1, pots=("high_game_scratch", "high_game_handicap"), paid=25),
        "partial": bowler("Partial Kurt", handicap=1, scratch=1, pots=("high_game_scratch", "high_game_handicap"), paid=5),
        "due": bowler("Due Jill", handicap=2, pots=("high_game_handicap",), paid=0),
        "credit": bowler("Credit Sam", handicap=1, pots=("high_game_scratch",), paid=15),
    }
    db_session.commit()
    return tournament, players


def test_balances_include_side_pots_and_every_status(api_client, db_session, auth_identity):
    tournament, _ = _setup(db_session, auth_identity)
    response = api_client.get(f"/api/v1/bowlers/balances?tournament_id={tournament.id}", headers=auth_identity.headers)
    assert response.status_code == 200, response.text
    body = response.json()
    by_name = {row["full_name"]: row for row in body["bowlers"]}

    assert by_name["Paid Pat"]["total_due"] == 25 and by_name["Paid Pat"]["status"] == "paid"
    assert by_name["Partial Kurt"]["balance"] == 15 and by_name["Partial Kurt"]["status"] == "partial"
    assert by_name["Due Jill"]["balance"] == 15 and by_name["Due Jill"]["status"] == "due"
    assert by_name["Credit Sam"]["balance"] == -5 and by_name["Credit Sam"]["status"] == "credit"
    assert body["totals"] == {"owed": 30, "owing_count": 2, "credits": 5, "credit_count": 1}

    owing = api_client.get(
        f"/api/v1/bowlers/balances?tournament_id={tournament.id}&owing_only=true", headers=auth_identity.headers
    ).json()["bowlers"]
    assert {row["full_name"] for row in owing} == {"Partial Kurt", "Due Jill"}

    listed = api_client.get(f"/api/v1/bowlers?tournament_id={tournament.id}", headers=auth_identity.headers).json()
    kurt = next(row for row in listed if row["full_name"] == "Partial Kurt")
    assert (kurt["total_cost"], kurt["total_due"], kurt["balance"], kurt["payment_status"]) == (10, 20, 15, "partial")


def test_leave_out_clears_entries_and_turns_payment_into_credit(api_client, db_session, auth_identity):
    tournament, players = _setup(db_session, auth_identity)
    kurt_id = players["partial"].id
    response = api_client.post(
        "/api/v1/bowlers/leave-out", headers=auth_identity.headers,
        json={"tournament_id": tournament.id, "player_ids": [kurt_id]},
    )
    assert response.status_code == 200, response.text
    kurt = response.json()["bowlers"][0]
    assert kurt["total_due"] == 0 and kurt["balance"] == -5 and kurt["status"] == "credit"
    assert kurt["bracket_entries"] == 0 and kurt["side_pots_entered"] == []

    events = db_session.query(models.TournamentAuditLog).filter_by(tournament_id=tournament.id, event_type="player.left_out").all()
    assert len(events) == 1 and "Partial Kurt" in events[0].summary


def test_leave_out_is_refused_while_scores_are_locked(api_client, db_session, auth_identity):
    tournament, players = _setup(db_session, auth_identity)
    tournament.scores_locked = True
    db_session.commit()
    response = api_client.post(
        "/api/v1/bowlers/leave-out", headers=auth_identity.headers,
        json={"tournament_id": tournament.id, "player_ids": [players["due"].id]},
    )
    assert response.status_code == 423


def test_final_review_explains_owed_and_credits(api_client, db_session, auth_identity, monkeypatch):
    tournament, _ = _setup(db_session, auth_identity)
    monkeypatch.setattr(
        "app.services.tournament_reconciliation.calculate_side_pot_accounting",
        lambda *_: {"total_pool": 0, "house_take": 0, "summaries": []},
    )
    review = api_client.get(f"/api/v1/tournament-reconciliation/{tournament.id}", headers=auth_identity.headers).json()

    assert review["entries"]["unpaid"] == 2
    assert review["payouts"]["owed_by_bowlers"] == 30
    assert review["payouts"]["credits_to_refund"] == 5
    assert "2 bowlers owe $30.00" in review["warnings"]
    assert "1 bowler has a credit: refund $5.00" in review["warnings"]
