"""
Saved payouts workflow (2026-11-30):
- 1st/2nd get the Bracket Settings amounts; the house keeps the rest,
  including the shortfall from an unfilled bracket.
- Payouts are calculated and saved by "Calculate payouts" (score lock).
- There is no unsaved preview; unlocking scores clears saved payouts.
- Final review balances: collected = payouts + house.
"""
from __future__ import annotations

from decimal import Decimal

from fastapi.testclient import TestClient

from app.core import models
from app.services.payouts import calculate_tournament_payouts

STRUCTURE = {"first": Decimal("50.00"), "second": Decimal("20.00"), "house": Decimal("10.00")}


def _bracket(players: list[str], champion: str | None = None, runner_up: str | None = None, split: bool = False) -> dict:
    slots = players + ["BYE"] * (8 - len(players))
    matches = [{"playerA": slots[i], "playerB": slots[i + 1]} for i in range(0, 8, 2)]
    final: dict = {"status": "completed" if (champion or split) else "pending"}
    if split:
        final.update({"split_pot": True, "playerA": players[0], "playerA_id": 1, "playerB": players[1], "playerB_id": 2})
    elif champion:
        final.update({"winner": "A", "playerA": champion, "playerA_id": 1, "playerB": runner_up, "playerB_id": 2})
    return {"size": 8, "rounds": [{"matches": matches}, {"matches": []}, {"matches": [final]}]}


def _single(brackets: list[dict], fees: dict | None = None, key: str = "scratch") -> dict:
    data = {"bracket_groups": [{"key": key, "name": key.title(), "display_order": 1, "brackets": brackets}]}
    return calculate_tournament_payouts(data, fees or {"scratch": 10.0, "handicap": 10.0}, prize_structure=STRUCTURE)


def _amounts(result: dict) -> dict:
    bracket = result["bracket_groups"][0]["brackets"][0]
    return {w["position"]: w["payout_amount"] for w in bracket["winners"]} | {
        "house": bracket["house_take"], "collected": bracket["total_collected"], "pool": bracket["prize_pool"],
    }


def test_full_bracket_pays_settings_amounts():
    result = _single([_bracket([f"P{i}" for i in range(8)], champion="P0", runner_up="P1")])
    assert _amounts(result) == {"1st": 50.0, "2nd": 20.0, "house": 10.0, "collected": 80.0, "pool": 70.0}
    assert result["total_collected"] == result["total_prize_pool"] + result["house_take"]


def test_house_absorbs_shortfall_from_bye():
    result = _single([_bracket([f"P{i}" for i in range(7)], champion="P0", runner_up="P1")])
    # 7 x $10 = $70 collected; winners still get $50 / $20; house gets $0.
    assert _amounts(result) == {"1st": 50.0, "2nd": 20.0, "house": 0.0, "collected": 70.0, "pool": 70.0}


def test_house_covers_gap_on_very_short_bracket():
    result = _single([_bracket([f"P{i}" for i in range(6)], champion="P0", runner_up="P1")])
    amounts = _amounts(result)
    assert amounts["1st"] == 50.0 and amounts["2nd"] == 20.0
    assert amounts["house"] == -10.0


def test_finals_tie_splits_first_and_second_evenly():
    result = _single([_bracket([f"P{i}" for i in range(8)], split=True)])
    winners = result["bracket_groups"][0]["brackets"][0]["winners"]
    assert [w["payout_amount"] for w in winners] == [35.0, 35.0]


def test_program_with_higher_entry_fee_scales_amounts():
    result = _single(
        [_bracket([f"P{i}" for i in range(8)], champion="P0", runner_up="P1")],
        fees={"scratch": 10.0, "handicap": 20.0},
        key="handicap",
    )
    assert _amounts(result) == {"1st": 100.0, "2nd": 40.0, "house": 20.0, "collected": 160.0, "pool": 140.0}


def test_unfinished_bracket_still_reserves_prize_money():
    result = _single([_bracket([f"P{i}" for i in range(8)])])
    bracket = result["bracket_groups"][0]["brackets"][0]
    assert bracket["winners"] == []
    assert bracket["prize_pool"] == 70.0 and bracket["house_take"] == 10.0


# ---------------------------------------------------------------------------
# End-to-end: Calculate payouts -> saved -> Final review -> unlock
# ---------------------------------------------------------------------------

def _setup_tournament(client: TestClient, headers: dict, db_session) -> tuple[int, int]:
    tournament = client.post("/api/v1/tournaments", headers=headers, json={
        "name": "Saved Payouts", "location": "Lanes", "start_date": "2026-08-03", "end_date": "2026-08-03",
        "squad_times": {"2026-08-03": ["09:30"]}, "is_public": False,
    })
    assert tournament.status_code == 200, tournament.text
    tournament_id = tournament.json()["id"]
    squad = client.post("/api/v1/squads/", headers=headers, json={"tournament_id": tournament_id, "date": "2026-08-03", "time": "09:30"})
    assert squad.status_code == 200, squad.text
    squad_id = squad.json()["id"]
    settings = client.post("/api/v1/bracket-settings/", headers=headers, json={
        "tournament_id": tournament_id, "bracket_size": 8, "default_entry_fee": 10,
        "first_place_amount": 50, "second_place_amount": 20, "house_fee_amount": 10,
        "handicap_percentage": 80, "handicap_base": 200, "allow_byes": True,
    })
    assert settings.status_code == 200, settings.text
    for index in range(8):
        bowler = client.post("/api/v1/bowlers", headers=headers, json={
            "tournament_id": tournament_id, "squad_id": squad_id, "full_name": f"Saved Player {index + 1}",
            "average": 170 + index, "program_entry_counts": {"scratch": 1, "handicap": 1},
            "scratch_entry_count": 1, "handicap_entry_count": 1,
        })
        assert bowler.status_code == 200, bowler.text
    generate = client.post(f"/api/v1/brackets/generate-multiple?include_owing=true&tournament_id={tournament_id}&squad_id={squad_id}", headers=headers)
    assert generate.status_code == 200, generate.text
    players = db_session.query(models.TournamentPlayer).filter_by(tournament_id=tournament_id).all()
    for index, player in enumerate(players):
        player.amount_paid = 20  # one scratch + one handicap bracket at $10
        db_session.commit()
        score = client.post("/api/v1/scores/", headers=headers, json={
            "player_id": player.id, "tournament_id": tournament_id, "squad_id": squad_id,
            "game1_scratch": 150 + index * 10, "game2_scratch": 151 + index * 10, "game3_scratch": 152 + index * 10,
        })
        assert score.status_code == 200, score.text
    return tournament_id, squad_id


def _review(client: TestClient, headers: dict, tournament_id: int) -> dict:
    response = client.get(f"/api/v1/tournament-reconciliation/{tournament_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_calculate_payouts_saves_and_final_review_balances(api_client: TestClient, auth_identity, db_session):
    headers = auth_identity.headers
    tournament_id, squad_id = _setup_tournament(api_client, headers, db_session)

    # No preview before Calculate payouts.
    before = api_client.get(f"/api/v1/payouts/saved/{tournament_id}?squad_id={squad_id}", headers=headers)
    assert before.status_code == 404
    assert before.json()["detail"] == "Payouts have not been calculated"
    assert api_client.get(f"/api/v1/payouts/calculate/{tournament_id}?squad_id={squad_id}", headers=headers).status_code == 404
    entries = api_client.get(f"/api/v1/payouts/live-entries/{tournament_id}?squad_id={squad_id}", headers=headers).json()
    assert entries["summary"]["total_amount_distributed"] == 0.0

    locked = api_client.post(f"/api/v1/scores/{tournament_id}/lock", headers=headers, json={"reason": "Scores confirmed"})
    assert locked.status_code == 200, locked.text
    assert locked.json()["payouts_saved"] == 1

    saved = api_client.get(f"/api/v1/payouts/saved/{tournament_id}?squad_id={squad_id}", headers=headers)
    assert saved.status_code == 200, saved.text
    data = saved.json()
    assert len(data["bracket_groups"]) == 2
    for group in data["bracket_groups"]:
        for bracket in group["brackets"]:
            assert sorted(w["payout_amount"] for w in bracket["winners"]) == [20.0, 50.0]
    assert data["total_prize_pool"] == 140.0
    assert data["house_take"] == 20.0

    entries = api_client.get(f"/api/v1/payouts/live-entries/{tournament_id}?squad_id={squad_id}", headers=headers).json()
    assert entries["summary"]["total_amount_distributed"] == 140.0

    review = _review(api_client, headers, tournament_id)
    assert review["payouts"]["collected"] == 160.0
    assert review["payouts"]["expected_payout"] == 140.0
    assert review["payouts"]["house_retained"] == 20.0
    assert review["payouts"]["difference"] == 0.0
    assert not any("Payout" in error for error in review["blocking_errors"])


def test_adjustment_comes_out_of_house_and_still_balances(api_client: TestClient, auth_identity, db_session):
    headers = auth_identity.headers
    tournament_id, _squad_id = _setup_tournament(api_client, headers, db_session)
    assert api_client.post(f"/api/v1/scores/{tournament_id}/lock", headers=headers, json={}).status_code == 200
    payout = db_session.query(models.BracketPayout).filter_by(tournament_id=tournament_id, placement=1).first()
    adjusted = api_client.patch(f"/api/v1/payouts/{tournament_id}/items/{payout.id}", headers=headers, json={
        "new_amount": 55, "reason": "Director bonus",
    })
    assert adjusted.status_code == 200, adjusted.text
    review = _review(api_client, headers, tournament_id)
    assert review["payouts"]["house_retained"] == 15.0
    assert review["payouts"]["difference"] == 0.0


def test_unlocking_scores_clears_saved_payouts(api_client: TestClient, auth_identity, db_session):
    headers = auth_identity.headers
    tournament_id, squad_id = _setup_tournament(api_client, headers, db_session)
    assert api_client.post(f"/api/v1/scores/{tournament_id}/lock", headers=headers, json={}).status_code == 200
    payout = db_session.query(models.BracketPayout).filter_by(tournament_id=tournament_id).first()
    assert api_client.patch(f"/api/v1/payouts/{tournament_id}/items/{payout.id}", headers=headers, json={
        "new_amount": 49, "reason": "Adjustment kept in history",
    }).status_code == 200

    unlocked = api_client.post(f"/api/v1/scores/{tournament_id}/unlock", headers=headers, json={"reason": "Fix a score"})
    assert unlocked.status_code == 200, unlocked.text
    db_session.expire_all()
    assert db_session.query(models.TournamentPayoutSummary).filter_by(tournament_id=tournament_id).count() == 0
    assert db_session.query(models.BracketPayout).filter_by(tournament_id=tournament_id).count() == 0
    assert db_session.query(models.PayoutAdjustment).filter_by(tournament_id=tournament_id).count() == 1
    assert api_client.get(f"/api/v1/payouts/saved/{tournament_id}?squad_id={squad_id}", headers=headers).status_code == 404
    assert "Payouts have not been calculated" in _review(api_client, headers, tournament_id)["blocking_errors"]

    relocked = api_client.post(f"/api/v1/scores/{tournament_id}/lock", headers=headers, json={})
    assert relocked.json()["payouts_saved"] == 1
    assert _review(api_client, headers, tournament_id)["payouts"]["difference"] == 0.0


def test_bracket_settings_change_recalculates_saved_payouts(api_client: TestClient, auth_identity, db_session):
    headers = auth_identity.headers
    tournament_id, squad_id = _setup_tournament(api_client, headers, db_session)
    assert api_client.post(f"/api/v1/scores/{tournament_id}/lock", headers=headers, json={}).status_code == 200
    changed = api_client.post("/api/v1/bracket-settings/", headers=headers, json={
        "tournament_id": tournament_id, "bracket_size": 8, "default_entry_fee": 10,
        "first_place_amount": 45, "second_place_amount": 25, "house_fee_amount": 10,
    })
    assert changed.status_code == 200, changed.text
    data = api_client.get(f"/api/v1/payouts/saved/{tournament_id}?squad_id={squad_id}", headers=headers).json()
    for group in data["bracket_groups"]:
        for bracket in group["brackets"]:
            assert sorted(w["payout_amount"] for w in bracket["winners"]) == [25.0, 45.0]
    assert _review(api_client, headers, tournament_id)["payouts"]["difference"] == 0.0


def test_locking_already_locked_scores_backfills_missing_payouts(api_client: TestClient, auth_identity, db_session):
    headers = auth_identity.headers
    tournament_id, _squad_id = _setup_tournament(api_client, headers, db_session)
    tournament = db_session.get(models.Tournament, tournament_id)
    tournament.scores_locked = True  # locked under the old flow, nothing saved
    db_session.commit()
    relocked = api_client.post(f"/api/v1/scores/{tournament_id}/lock", headers=headers, json={})
    assert relocked.status_code == 200, relocked.text
    assert relocked.json()["payouts_saved"] == 1
    assert _review(api_client, headers, tournament_id)["payouts"]["difference"] == 0.0


def test_brackets_cannot_change_while_scores_are_locked(api_client: TestClient, auth_identity, db_session):
    headers = auth_identity.headers
    tournament_id, squad_id = _setup_tournament(api_client, headers, db_session)
    assert api_client.post(f"/api/v1/scores/{tournament_id}/lock", headers=headers, json={}).status_code == 200

    # Loading existing brackets still works.
    loaded = api_client.post(f"/api/v1/brackets/generate-multiple?include_owing=true&tournament_id={tournament_id}&squad_id={squad_id}", headers=headers)
    assert loaded.status_code == 200, loaded.text

    regenerate = api_client.post(
        f"/api/v1/brackets/generate-multiple?include_owing=true&tournament_id={tournament_id}&squad_id={squad_id}&force_regenerate=true", headers=headers,
    )
    match = api_client.post(
        f"/api/v1/brackets/update-match-score?tournament_id={tournament_id}&squad_id={squad_id}", headers=headers,
        json={"bracket_id": "scratch_1", "round_index": 0, "match_index": 0, "score_a": 100, "score_b": 290},
    )
    delete = api_client.delete(f"/api/v1/brackets/delete/{tournament_id}?squad_id={squad_id}", headers=headers)
    for response in (regenerate, match, delete):
        assert response.status_code == 423, response.text
        assert "Unlock scores" in response.json()["detail"]

    assert api_client.post(f"/api/v1/scores/{tournament_id}/unlock", headers=headers, json={"reason": "Fix bracket"}).status_code == 200
    regenerate = api_client.post(
        f"/api/v1/brackets/generate-multiple?include_owing=true&tournament_id={tournament_id}&squad_id={squad_id}&force_regenerate=true", headers=headers,
    )
    assert regenerate.status_code == 200, regenerate.text


def test_public_side_pots_hide_house_money(api_client: TestClient, auth_identity, db_session):
    headers = auth_identity.headers
    tournament_id, squad_id = _setup_tournament(api_client, headers, db_session)
    db_session.get(models.Tournament, tournament_id).is_public = True
    settings = db_session.query(models.BracketSettings).filter_by(tournament_id=tournament_id).one()
    settings.side_pots_settings = {"tournament_id": tournament_id, "entry_fee": 10, "prize_amount": 8,
                                   "pots": [{"key": "high_game_scratch", "name": "High Game Scratch", "enabled": True}]}
    for player in db_session.query(models.TournamentPlayer).filter_by(tournament_id=tournament_id).all():
        player.side_pot_entries = {"high_game_scratch": True}
    db_session.commit()

    public = api_client.get(f"/api/v1/public/tournament/{tournament_id}/side-pots?squad_id={squad_id}").json()
    assert public["total_pool"] == 64.0
    assert "house_take" not in public
    assert all("house_take" not in pot and "collected" not in pot for pot in public["summaries"])
