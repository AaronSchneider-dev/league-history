from fastapi.testclient import TestClient

from app import main
from app.history import HistoryNotFoundError, HistoryValidationError


client = TestClient(main.app)


def test_health_endpoint():
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_current_game_returns_local_game_status(monkeypatch):
    async def fake_read_current_game():
        return {
            "status": "not_in_game",
            "message": "No loading screen or live game is active in your League client.",
            "players": [],
        }

    monkeypatch.setattr(main, "read_current_game", fake_read_current_game)

    response = client.get("/api/current-game")

    assert response.status_code == 200
    assert response.json()["status"] == "not_in_game"


def test_current_game_endpoint_is_available_to_vite():
    response = client.options(
        "/api/current-game",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_player_history_endpoint_decodes_riot_id(monkeypatch):
    def fake_get_player_history(riot_id):
        return {
            "riot_id": riot_id,
            "summary": {
                "games_with": 0,
                "wins_with": 0,
                "losses_with": 0,
                "games_against": 0,
                "wins_against": 0,
                "losses_against": 0,
            },
            "matches": [],
        }

    monkeypatch.setattr(main, "get_player_history", fake_get_player_history)

    response = client.get("/api/history/players/Enemy%23123")

    assert response.status_code == 200
    assert response.json()["riot_id"] == "Enemy#123"


def test_player_history_rejects_blank_riot_id(monkeypatch):
    def reject_blank(_riot_id):
        raise HistoryValidationError("A non-empty Riot ID is required.")

    monkeypatch.setattr(main, "get_player_history", reject_blank)

    response = client.get("/api/history/players/%20")

    assert response.status_code == 400
    assert response.json()["detail"] == "A non-empty Riot ID is required."


def test_match_detail_returns_not_found_for_missing_match(monkeypatch):
    def missing_match(_match_id):
        raise HistoryNotFoundError("That match was not found in the local database.")

    monkeypatch.setattr(main, "get_match_detail", missing_match)

    response = client.get("/api/history/matches/EUW1_123")

    assert response.status_code == 404
    assert response.json()["detail"] == "That match was not found in the local database."


def test_frequent_players_endpoint_returns_validated_response(monkeypatch):
    def fake_frequent_players(**kwargs):
        assert kwargs["min_games"] == 5
        assert kwargs["relation"] == "both"
        return {
            "total_matches": 100,
            "total_players_matched": 1,
            "min_games": 5,
            "players": [
                {
                    "riot_id": "FrequentAlly#EUW",
                    "previous_riot_ids": [],
                    "total_games": 10,
                    "games_with": 8,
                    "wins_with": 5,
                    "losses_with": 3,
                    "games_against": 2,
                    "wins_against": 2,
                    "losses_against": 0,
                    "last_played": 1_700_000_000_000,
                    "own_accounts": ["MainAccount#EUW"],
                }
            ],
        }

    monkeypatch.setattr(main, "get_frequent_players", fake_frequent_players)

    response = client.get("/api/history/frequent-players?min_games=5&relation=both")

    assert response.status_code == 200
    body = response.json()
    assert body["total_players_matched"] == 1
    assert body["players"][0]["riot_id"] == "FrequentAlly#EUW"


def test_accounts_and_import_endpoints(monkeypatch):
    monkeypatch.setattr(
        main,
        "get_accounts_with_stats",
        lambda: {
            "total_matches": 50,
            "accounts": [
                {
                    "id": 1,
                    "riot_id": "MainAccount#EUW",
                    "routing_region": "europe",
                    "import_complete": True,
                    "unavailable_matches": 0,
                    "imported_at": "2026-12-15T13:00:00+00:00",
                    "match_count": 50,
                    "oldest_match": 1_700_000_000_000,
                    "newest_match": 1_750_000_000_000,
                }
            ],
        },
    )

    acc_res = client.get("/api/accounts")
    assert acc_res.status_code == 200
    assert acc_res.json()["accounts"][0]["riot_id"] == "MainAccount#EUW"

    status_res = client.get("/api/import/status")
    assert status_res.status_code == 200
    assert status_res.json()["status"] == "idle"

    bad_start = client.post("/api/import/start", json={"api_key": "   "})
    assert bad_start.status_code == 400
