import asyncio

from app import game
from app.history import HistorySummary
from app.lcu import LCUUnavailableError


def test_champion_select_does_not_read_live_player_data(monkeypatch):
    async def fake_request_lcu(path: str):
        assert path == "/lol-gameflow/v1/gameflow-phase"
        return "ChampSelect"

    async def should_not_read_live_client(path: str):
        raise AssertionError("Live player data must not be queried in champion select.")

    monkeypatch.setattr(game, "request_lcu", fake_request_lcu)
    monkeypatch.setattr(game, "request_live_client", should_not_read_live_client)

    result = asyncio.run(game.read_current_game())

    assert result["status"] == "not_in_game"


def test_loading_screen_reads_lcu_gameflow_session_without_port_2999(monkeypatch):
    monkeypatch.setattr(game, "_champion_names_cache", None)

    async def fake_request_lcu(path: str):
        if path == "/lol-gameflow/v1/gameflow-phase":
            return "GameStart"
        if path == "/lol-summoner/v1/current-summoner":
            return {"gameName": "Me", "tagLine": "EUW", "puuid": "lcu-me-uuid"}
        if path == "/lol-gameflow/v1/session":
            return {
                "gameData": {
                    "queue": {"gameMode": "CLASSIC"},
                    "teamOne": [
                        {"puuid": "lcu-me-uuid", "riotId": "Me#EUW", "championId": 103},
                        {"puuid": "lcu-ally-uuid", "championId": 99},
                    ],
                    "teamTwo": [
                        {"puuid": "lcu-enemy-uuid", "riotId": "Enemy#456", "championId": 222},
                    ],
                }
            }
        if path == "/lol-summoner/v2/summoners/puuid/lcu-ally-uuid":
            return {"gameName": "Ally", "tagLine": "123", "puuid": "lcu-ally-uuid"}
        if path == "/lol-game-data/assets/v1/champion-summary.json":
            return [
                {"id": 103, "name": "Ahri"},
                {"id": 99, "name": "Lux"},
                {"id": 222, "name": "Jinx"},
            ]
        raise AssertionError(f"Unexpected LCU request: {path}")

    async def should_not_call_live_client(path: str):
        raise AssertionError("GameStart loading screen should use LCU session directly.")

    def fake_get_roster_history(players, summoner):
        assert summoner["puuid"] == "lcu-me-uuid"
        assert [p["riot_id"] for p in players] == ["Me#EUW", "Ally#123", "Enemy#456"]
        assert [p["champion"] for p in players] == ["Ahri", "Lux", "Jinx"]
        return HistorySummary(
            stats=[
                {"games_against": 0, "wins_against": 0, "losses_against": 0,
                 "games_with": 0, "wins_with": 0, "losses_with": 0},
                {"games_against": 0, "wins_against": 0, "losses_against": 0,
                 "games_with": 2, "wins_with": 1, "losses_with": 1},
                {"games_against": 3, "wins_against": 2, "losses_against": 1,
                 "games_with": 1, "wins_with": 1, "losses_with": 0},
            ],
            available=True,
            complete=True,
            matches_scanned=50,
        )

    monkeypatch.setattr(game, "request_lcu", fake_request_lcu)
    monkeypatch.setattr(game, "request_live_client", should_not_call_live_client)
    monkeypatch.setattr(game, "get_roster_history", fake_get_roster_history)

    result = asyncio.run(game.read_current_game())

    assert result["status"] == "loading"
    assert result["game_mode"] == "CLASSIC"
    assert result["players"][0]["is_self"] is True
    assert result["players"][1]["riot_id"] == "Ally#123"
    assert result["players"][1]["team"] == "ally"
    assert result["players"][2]["team"] == "enemy"
    assert result["players"][2]["history"]["games_against"] == 3


def test_in_progress_falls_back_to_lcu_session_while_port_2999_is_starting(monkeypatch):
    monkeypatch.setattr(game, "_champion_names_cache", None)

    async def fake_request_lcu(path: str):
        if path == "/lol-gameflow/v1/gameflow-phase":
            return "InProgress"
        if path == "/lol-summoner/v1/current-summoner":
            return {"gameName": "Me", "tagLine": "EUW", "puuid": "lcu-me-uuid"}
        if path == "/lol-gameflow/v1/session":
            return {
                "gameData": {
                    "gameMode": "ARAM",
                    "teamOne": [{"puuid": "lcu-me-uuid", "riotId": "Me#EUW", "championName": "Ahri"}],
                    "teamTwo": [{"puuid": "lcu-enemy-uuid", "riotId": "Enemy#456", "championName": "Jinx"}],
                }
            }
        raise AssertionError(f"Unexpected LCU request: {path}")

    async def fake_live_client_refused(_path: str):
        raise LCUUnavailableError("Connection refused")

    def fake_get_roster_history(players, _summoner):
        return HistorySummary(
            stats=[
                {"games_against": 0, "wins_against": 0, "losses_against": 0,
                 "games_with": 0, "wins_with": 0, "losses_with": 0}
                for _ in players
            ],
            available=True,
            complete=True,
            matches_scanned=10,
        )

    monkeypatch.setattr(game, "request_lcu", fake_request_lcu)
    monkeypatch.setattr(game, "request_live_client", fake_live_client_refused)
    monkeypatch.setattr(game, "get_roster_history", fake_get_roster_history)

    result = asyncio.run(game.read_current_game())

    assert result["status"] == "loading"
    assert len(result["players"]) == 2
    assert result["players"][1]["riot_id"] == "Enemy#456"


def test_live_game_returns_roster_and_imported_history(monkeypatch):
    async def fake_request_lcu(path: str):
        if path == "/lol-gameflow/v1/gameflow-phase":
            return "InProgress"
        if path == "/lol-summoner/v1/current-summoner":
            return {"gameName": "Me", "tagLine": "EUW", "puuid": "me-puuid"}
        raise AssertionError(f"Unexpected LCU request: {path}")

    async def fake_request_live_client(path: str):
        assert path == "/liveclientdata/allgamedata"
        return {
            "activePlayer": {"riotIdGameName": "Me", "riotIdTagLine": "EUW"},
            "allPlayers": [
                {
                    "riotIdGameName": "Me",
                    "riotIdTagLine": "EUW",
                    "championName": "Ahri",
                    "team": "ORDER",
                },
                {
                    "riotIdGameName": "Ally",
                    "riotIdTagLine": "123",
                    "championName": "Lux",
                    "team": "ORDER",
                },
                {
                    "riotIdGameName": "Enemy",
                    "riotIdTagLine": "456",
                    "championName": "Jinx",
                    "team": "CHAOS",
                },
            ],
            "gameData": {"gameMode": "CLASSIC"},
        }

    def fake_get_roster_history(players, summoner):
        assert summoner["puuid"] == "me-puuid"
        return HistorySummary(
            stats=[
                {"games_against": 0, "wins_against": 0, "losses_against": 0,
                 "games_with": 0, "wins_with": 0, "losses_with": 0},
                {"games_against": 0, "wins_against": 0, "losses_against": 0,
                 "games_with": 2, "wins_with": 1, "losses_with": 1},
                {"games_against": 3, "wins_against": 2, "losses_against": 1,
                 "games_with": 0, "wins_with": 0, "losses_with": 0},
            ],
            available=True,
            complete=True,
            matches_scanned=101,
        )

    monkeypatch.setattr(game, "request_lcu", fake_request_lcu)
    monkeypatch.setattr(game, "request_live_client", fake_request_live_client)
    monkeypatch.setattr(game, "get_roster_history", fake_get_roster_history)

    result = asyncio.run(game.read_current_game())

    assert result["status"] == "in_game"
    assert result["own_riot_id"] == "Me#EUW"
    assert result["players"][0]["is_self"]
    assert result["players"][1]["team"] == "ally"
    assert result["players"][1]["history"]["games_with"] == 2
    assert result["players"][2]["team"] == "enemy"
    assert result["players"][2]["history"]["games_against"] == 3
