"""
Final review money rules (2026-11-30):
- Unplaced bracket entries are refunded to the bowler: refunds owed are counted.
- Side pots: the house keeps entry fee - prize amount per entry.
- Tied side pots split evenly and do not block finalizing.
- Bracket headcount is checked per squad.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.core import models


def _tournament(client: TestClient, headers: dict, name: str, squad_times: list[str]) -> tuple[int, list[int]]:
    response = client.post("/api/v1/tournaments", headers=headers, json={
        "name": name, "location": "Lanes", "start_date": "2026-08-03", "end_date": "2026-08-03",
        "squad_times": {"2026-08-03": squad_times}, "is_public": False,
    })
    assert response.status_code == 200, response.text
    tournament_id = response.json()["id"]
    squad_ids = []
    for time in squad_times:
        squad = client.post("/api/v1/squads/", headers=headers, json={"tournament_id": tournament_id, "date": "2026-08-03", "time": time})
        assert squad.status_code == 200, squad.text
        squad_ids.append(squad.json()["id"])
    return tournament_id, squad_ids


def _settings(client: TestClient, headers: dict, tournament_id: int, *, allow_byes: bool = True, side_pots: dict | None = None) -> None:
    body = {
        "tournament_id": tournament_id, "bracket_size": 8, "default_entry_fee": 10,
        "first_place_amount": 50, "second_place_amount": 20, "house_fee_amount": 10,
        "handicap_percentage": 80, "handicap_base": 200, "allow_byes": allow_byes,
    }
    if side_pots:
        body["side_pots_settings"] = {"tournament_id": tournament_id, **side_pots}
    response = client.post("/api/v1/bracket-settings/", headers=headers, json=body)
    assert response.status_code == 200, response.text


def _squad(client: TestClient, headers: dict, db_session, tournament_id: int, squad_id: int, count: int, prefix: str,
           *, paid: float = 20, side_pot_entries=None, game1=None) -> None:
    for index in range(count):
        body = {
            "tournament_id": tournament_id, "squad_id": squad_id, "full_name": f"{prefix} {index + 1}",
            "average": 170 + index, "program_entry_counts": {"scratch": 1, "handicap": 1},
            "scratch_entry_count": 1, "handicap_entry_count": 1,
        }
        if side_pot_entries:
            body["side_pot_entries"] = side_pot_entries
        assert client.post("/api/v1/bowlers", headers=headers, json=body).status_code == 200
    generated = client.post(f"/api/v1/brackets/generate-multiple?include_owing=true&tournament_id={tournament_id}&squad_id={squad_id}", headers=headers)
    assert generated.status_code == 200, generated.text
    players = db_session.query(models.TournamentPlayer).filter_by(tournament_id=tournament_id, squad_id=squad_id).all()
    for index, player in enumerate(players):
        player.amount_paid = paid
        db_session.commit()
        first = game1(index) if game1 else 150 + index * 10
        score = client.post("/api/v1/scores/", headers=headers, json={
            "player_id": player.id, "tournament_id": tournament_id, "squad_id": squad_id,
            "game1_scratch": first, "game2_scratch": 151 + index * 10, "game3_scratch": 152 + index * 10,
        })
        assert score.status_code == 200, score.text


def _calculate_and_review(client: TestClient, headers: dict, tournament_id: int) -> dict:
    assert client.post(f"/api/v1/scores/{tournament_id}/lock", headers=headers, json={}).status_code == 200
    response = client.get(f"/api/v1/tournament-reconciliation/{tournament_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_refunds_owed_for_unplaced_entries_balance_the_books(api_client: TestClient, auth_identity, db_session):
    headers = auth_identity.headers
    tournament_id, (squad_id,) = _tournament(api_client, headers, "Refunds", ["09:00"])
    _settings(api_client, headers, tournament_id, allow_byes=False)
    # 9 bowlers in 8-person brackets with no byes: one scratch and one handicap entry can't be placed.
    _squad(api_client, headers, db_session, tournament_id, squad_id, 9, "Refund")
    review = _calculate_and_review(api_client, headers, tournament_id)
    money = review["payouts"]
    assert money["collected"] == 180.0
    assert money["refunds_owed"] == 20.0
    assert money["refund_entries"] == 2
    assert money["difference"] == 0.0
    assert any("refund $20.00 to bowlers" in warning for warning in review["warnings"])
    assert not any("difference" in error for error in review["blocking_errors"])


def test_side_pot_house_cut_counts_as_house(api_client: TestClient, auth_identity, db_session):
    headers = auth_identity.headers
    tournament_id, (squad_id,) = _tournament(api_client, headers, "Side Pot House", ["09:00"])
    _settings(api_client, headers, tournament_id, side_pots={
        "entry_fee": 10, "prize_amount": 8,
        "pots": [{"key": "high_game_scratch", "name": "High Game Scratch", "enabled": True}],
    })
    _squad(api_client, headers, db_session, tournament_id, squad_id, 8, "Side", paid=30,
           side_pot_entries={"high_game_scratch": True})
    money = _calculate_and_review(api_client, headers, tournament_id)["payouts"]
    assert money["side_pot_payouts"] == 64.0
    assert money["side_pot_house"] == 16.0
    assert money["bracket_house"] == 20.0
    assert money["house_retained"] == 36.0
    assert money["difference"] == 0.0


def test_tied_side_pot_is_split_and_does_not_block(api_client: TestClient, auth_identity, db_session):
    headers = auth_identity.headers
    tournament_id, (squad_id,) = _tournament(api_client, headers, "Side Pot Tie", ["09:00"])
    _settings(api_client, headers, tournament_id, side_pots={
        "entry_fee": 10, "prize_amount": 10,
        "pots": [{"key": "high_game_scratch", "name": "High Game Scratch", "enabled": True}],
    })
    # Everyone bowls 300 in game 1: an 8-way tie for high game.
    _squad(api_client, headers, db_session, tournament_id, squad_id, 8, "Tie", paid=30,
           side_pot_entries={"high_game_scratch": True}, game1=lambda _index: 300)
    review = _calculate_and_review(api_client, headers, tournament_id)
    assert not any("side pots" in error.lower() for error in review["blocking_errors"])
    assert review["payouts"]["difference"] == 0.0
    saved = api_client.get(f"/api/v1/payouts/saved/{tournament_id}?squad_id={squad_id}", headers=headers).json()
    pot = saved["side_pots"]["summaries"][0]
    assert pot["status"] == "tied"
    assert [winner["amount"] for winner in pot["winners"]] == [10.0] * 8


def test_multiple_squads_do_not_report_entry_mismatch(api_client: TestClient, auth_identity, db_session):
    headers = auth_identity.headers
    tournament_id, (early, late) = _tournament(api_client, headers, "Two Squads", ["09:00", "13:00"])
    _settings(api_client, headers, tournament_id)
    _squad(api_client, headers, db_session, tournament_id, early, 8, "Early")
    _squad(api_client, headers, db_session, tournament_id, late, 8, "Late")
    review = _calculate_and_review(api_client, headers, tournament_id)
    assert review["brackets"]["entries_match"] is True
    assert "Entries no longer match generated brackets" not in review["blocking_errors"]
    assert review["payouts"]["difference"] == 0.0


def test_entry_added_to_one_squad_still_reports_mismatch(api_client: TestClient, auth_identity, db_session):
    headers = auth_identity.headers
    tournament_id, (early, late) = _tournament(api_client, headers, "Late Add", ["09:00", "13:00"])
    _settings(api_client, headers, tournament_id)
    _squad(api_client, headers, db_session, tournament_id, early, 8, "Early")
    _squad(api_client, headers, db_session, tournament_id, late, 8, "Late")
    db_session.add(models.TournamentPlayer(
        tournament_id=tournament_id, squad_id=late, user_id=auth_identity.user.id,
        full_name="Walk In", average=180, amount_paid=20,
    ))
    db_session.commit()
    review = api_client.get(f"/api/v1/tournament-reconciliation/{tournament_id}", headers=headers).json()
    assert "Entries no longer match generated brackets" in review["blocking_errors"]
