import sqlite3

import pytest

from app import history, riot_import
from app.history import HistoryValidationError
from app.riot_import import RiotApiError, import_history


def match_payload(
    *,
    match_id: str = "EUW1_123",
    game_creation: int = 1_700_000_000_000,
    game_duration: int = 1800,
    me_puuid: str = "enc-me-puuid-1",
    enemy_puuid: str = "enc-enemy-puuid-1",
    enemy_name: str = "Enemy",
    enemy_tag: str = "123",
    enemy_team: int = 200,
    me_subteam: int = 0,
    enemy_subteam: int = 0,
    me_win: bool = True,
):
    return {
        "metadata": {"matchId": match_id},
        "info": {
            "gameCreation": game_creation,
            "gameDuration": game_duration,
            "queueId": 420,
            "gameMode": "CLASSIC",
            "gameVersion": "15.1.1.123",
            "teams": [
                {"teamId": 100, "win": me_win, "objectives": {"dragon": {"kills": 2, "first": True}}},
                {"teamId": 200, "win": not me_win, "objectives": {"dragon": {"kills": 1, "first": False}}},
            ],
            "participants": [
                {
                    "puuid": me_puuid,
                    "riotIdGameName": "Me",
                    "riotIdTagline": "EUW",
                    "teamId": 100,
                    "playerSubteamId": me_subteam,
                    "win": me_win,
                    "championId": 103,
                    "championName": "Ahri",
                    "kills": 8,
                    "deaths": 2,
                    "assists": 6,
                    "challenges": {"killParticipation": 0.7},
                    "champLevel": 18,
                    "goldEarned": 14000,
                    "totalMinionsKilled": 200,
                    "neutralMinionsKilled": 10,
                    "summoner1Id": 4,
                    "summoner2Id": 14,
                    "perks": {
                        "styles": [
                            {
                                "selections": [
                                    {"perk": 8112},
                                    {"perk": 8139},
                                ]
                            },
                            {"selections": [{"perk": 8304}]},
                        ]
                    },
                    "item0": 3089,
                    "item1": 3020,
                },
                {
                    "puuid": enemy_puuid,
                    "riotIdGameName": enemy_name,
                    "riotIdTagline": enemy_tag,
                    "teamId": enemy_team,
                    "playerSubteamId": enemy_subteam,
                    "win": not me_win if enemy_team == 200 else me_win,
                    "championId": 222,
                    "championName": "Jinx",
                    "kills": 2,
                    "deaths": 8,
                    "assists": 1,
                    "champLevel": 16,
                    "goldEarned": 10000,
                    "totalMinionsKilled": 180,
                    "neutralMinionsKilled": 5,
                    "summoner1Id": 4,
                    "summoner2Id": 7,
                    "item0": 3031,
                },
                {
                    "puuid": "enc-ally-puuid-1",
                    "riotIdGameName": "Ally",
                    "riotIdTagline": "456",
                    "teamId": 100,
                    "playerSubteamId": me_subteam,
                    "win": me_win,
                    "championId": 99,
                    "championName": "Lux",
                    "kills": 4,
                    "deaths": 3,
                    "assists": 10,
                    "champLevel": 17,
                    "goldEarned": 12000,
                    "totalMinionsKilled": 30,
                    "neutralMinionsKilled": 0,
                    "summoner1Id": 4,
                    "summoner2Id": 14,
                },
            ],
        },
    }


def test_riot_matches_drive_summaries_name_changes_remakes_and_scoreboards(monkeypatch, tmp_path):
    monkeypatch.setenv("LEAGUE_HISTORY_DB", str(tmp_path / "riot.sqlite3"))
    connection = history.connect_database()
    try:
        history.initialize_database(connection)
        # Imported purely via Riot API (encrypted PUUID, no LCU PUUID yet).
        history.save_account(connection, "enc-me-puuid-1", "Me#EUW", "europe")
        history.save_match(connection, "EUW1_123", match_payload(), owner_puuid="enc-me-puuid-1")
        # Same opponent under an OLD Riot ID in an earlier game (same encrypted PUUID).
        history.save_match(
            connection,
            "EUW1_100",
            match_payload(
                match_id="EUW1_100",
                game_creation=1_690_000_000_000,
                enemy_name="OldEnemyName",
                enemy_tag="OLD",
                enemy_team=100,
                me_win=False,
            ),
            owner_puuid="enc-me-puuid-1",
        )
        # A 2-minute remake should NOT distort W/L totals, but still appears in player history.
        history.save_match(
            connection,
            "EUW1_124",
            match_payload(
                match_id="EUW1_124",
                game_creation=1_701_000_000_000,
                game_duration=150,
            ),
            owner_puuid="enc-me-puuid-1",
        )
        history.finish_import(connection, complete=True)
    finally:
        connection.close()

    roster = [
        {"riot_id": "Me#EUW", "is_self": True},
        {"riot_id": "Ally#456", "is_self": False},
        {"riot_id": "Enemy#123", "is_self": False},
    ]
    # Runtime LCU summoner has a 36-char LCU UUID (different from Riot's encrypted PUUID!).
    summary = history.get_roster_history(
        roster,
        {"puuid": "11111111-2222-3333-4444-555555555555", "gameName": "Me", "tagLine": "EUW"},
    )

    assert summary.available and summary.complete
    assert summary.matches_scanned == 3
    # Ally: 2 real games (1W, 1L); remake excluded from W/L counts.
    assert summary.stats[1]["games_with"] == 2
    assert summary.stats[1]["wins_with"] == 1
    assert summary.stats[1]["losses_with"] == 1
    # Enemy: 1 real game against under current name + 1 real game WITH under OldEnemyName!
    assert summary.stats[2]["games_against"] == 1
    assert summary.stats[2]["wins_against"] == 1
    assert summary.stats[2]["games_with"] == 1
    assert summary.stats[2]["losses_with"] == 1

    player_history = history.get_player_history("Enemy#123")
    assert player_history["summary"]["games_against"] == 1
    assert player_history["summary"]["games_with"] == 1
    assert len(player_history["matches"]) == 3
    assert player_history["matches"][0]["is_remake"] is True
    assert player_history["matches"][1]["own"]["kills"] == 8
    assert player_history["matches"][1]["own"]["kill_participation"] == 0.7
    assert player_history["matches"][1]["own"]["runes"] == [8112, 8139, 8304]
    assert player_history["matches"][1]["player"]["champion_name"] == "Jinx"
    assert player_history["matches"][1]["own"]["minions_killed"] == 210

    detail = history.get_match_detail("EUW1_123")
    assert len(detail["players"]) == 3
    assert detail["players"][0]["items"][:2] == [3089, 3020]
    assert "item0" not in detail["players"][0]
    assert detail["players"][0]["kill_participation"] == 0.7
    assert detail["players"][0]["runes"] == [8112, 8139, 8304]
    assert "puuid" not in detail["players"][0]
    assert detail["teams"][0]["objectives"]["dragon"]["kills"] == 2


def test_arena_subteams_separate_duos_on_same_team_id(monkeypatch, tmp_path):
    monkeypatch.setenv("LEAGUE_HISTORY_DB", str(tmp_path / "arena.sqlite3"))
    connection = history.connect_database()
    try:
        history.initialize_database(connection)
        history.save_account(connection, "enc-me-puuid-1", "Me#EUW", "europe")
        # Both on teamId=100, but different Arena subteams (1 vs 2) -> opponents!
        history.save_match(
            connection,
            "EUW1_ARENA",
            match_payload(
                match_id="EUW1_ARENA",
                enemy_team=100,
                me_subteam=1,
                enemy_subteam=2,
            ),
            owner_puuid="enc-me-puuid-1",
        )
        history.finish_import(connection, complete=True)
    finally:
        connection.close()

    summary = history.get_roster_history(
        [{"riot_id": "Enemy#123", "is_self": False}],
        {"gameName": "Me", "tagLine": "EUW"},
    )
    assert summary.stats[0]["games_against"] == 1
    assert summary.stats[0]["games_with"] == 0


def test_blank_riot_id_raises_validation_error(monkeypatch, tmp_path):
    monkeypatch.setenv("LEAGUE_HISTORY_DB", str(tmp_path / "blank.sqlite3"))
    with pytest.raises(HistoryValidationError):
        history.get_player_history("   ")


def test_v1_database_migrates_cleanly_to_v2(monkeypatch, tmp_path):
    db_path = tmp_path / "legacy.sqlite3"
    monkeypatch.setenv("LEAGUE_HISTORY_DB", str(db_path))

    raw = sqlite3.connect(db_path)
    raw.executescript(
        """
        CREATE TABLE account (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            puuid TEXT NOT NULL,
            riot_id TEXT NOT NULL,
            routing_region TEXT NOT NULL,
            import_complete INTEGER NOT NULL DEFAULT 0,
            unavailable_matches INTEGER NOT NULL DEFAULT 0,
            imported_at TEXT NOT NULL
        );
        CREATE TABLE matches (
            match_id TEXT PRIMARY KEY,
            game_creation INTEGER NOT NULL,
            game_duration INTEGER NOT NULL,
            queue_id INTEGER NOT NULL,
            game_mode TEXT NOT NULL,
            game_version TEXT NOT NULL,
            match_json TEXT NOT NULL
        );
        CREATE TABLE participants (
            match_id TEXT NOT NULL,
            participant_id INTEGER NOT NULL,
            puuid TEXT,
            riot_id TEXT NOT NULL,
            riot_id_key TEXT NOT NULL,
            team_id INTEGER NOT NULL,
            win INTEGER NOT NULL,
            champion_id INTEGER NOT NULL,
            champion_name TEXT NOT NULL,
            kills INTEGER NOT NULL,
            deaths INTEGER NOT NULL,
            assists INTEGER NOT NULL,
            kill_participation REAL NOT NULL DEFAULT 0,
            champ_level INTEGER NOT NULL,
            gold_earned INTEGER NOT NULL,
            minions_killed INTEGER NOT NULL,
            summoner1_id INTEGER NOT NULL,
            summoner2_id INTEGER NOT NULL,
            runes_json TEXT NOT NULL DEFAULT '[]',
            item0 INTEGER NOT NULL, item1 INTEGER NOT NULL, item2 INTEGER NOT NULL,
            item3 INTEGER NOT NULL, item4 INTEGER NOT NULL, item5 INTEGER NOT NULL,
            item6 INTEGER NOT NULL,
            PRIMARY KEY (match_id, participant_id)
        );
        INSERT INTO account VALUES (1, 'old-puuid', 'Me#EUW', 'europe', 1, 0, '2026-01-01T00:00:00Z');
        INSERT INTO matches VALUES ('EUW1_1', 1700000000000, 1800, 420, 'CLASSIC', '15.1.1', '{}');
        INSERT INTO participants VALUES (
            'EUW1_1', 1, 'old-puuid', 'Me#EUW', 'me#euw', 100, 1, 103, 'Ahri',
            5, 2, 5, 0.5, 16, 12000, 150, 4, 14, '[]', 0,0,0,0,0,0,0
        );
        INSERT INTO participants VALUES (
            'EUW1_1', 2, 'enemy-p', 'Enemy#123', 'enemy#123', 200, 0, 222, 'Jinx',
            2, 5, 1, 0.2, 15, 9000, 140, 4, 7, '[]', 0,0,0,0,0,0,0
        );
        """
    )
    raw.commit()
    raw.close()

    summary = history.get_roster_history(
        [{"riot_id": "Enemy#123", "is_self": False}],
        {"gameName": "Me", "tagLine": "EUW", "puuid": "lcu-uuid"},
    )
    assert summary.available and summary.complete
    assert summary.stats[0]["games_against"] == 1
    assert summary.stats[0]["wins_against"] == 1


def test_v2_database_migrates_to_v3_and_combines_multiple_accounts(monkeypatch, tmp_path):
    db_path = tmp_path / "multi.sqlite3"
    monkeypatch.setenv("LEAGUE_HISTORY_DB", str(db_path))

    # Create a v2 database with Account 1 already imported.
    raw = sqlite3.connect(db_path)
    raw.executescript(
        """
        CREATE TABLE account (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            puuid TEXT NOT NULL,
            lcu_puuid TEXT,
            riot_id TEXT NOT NULL,
            riot_id_key TEXT NOT NULL DEFAULT '',
            routing_region TEXT NOT NULL,
            import_complete INTEGER NOT NULL DEFAULT 0,
            unavailable_matches INTEGER NOT NULL DEFAULT 0,
            imported_at TEXT NOT NULL
        );
        CREATE TABLE matches (
            match_id TEXT PRIMARY KEY,
            game_creation INTEGER NOT NULL,
            game_duration INTEGER NOT NULL,
            queue_id INTEGER NOT NULL,
            game_mode TEXT NOT NULL,
            game_version TEXT NOT NULL,
            is_remake INTEGER NOT NULL DEFAULT 0,
            match_json TEXT NOT NULL
        );
        CREATE TABLE participants (
            match_id TEXT NOT NULL,
            participant_id INTEGER NOT NULL,
            puuid TEXT,
            riot_id TEXT NOT NULL,
            riot_id_key TEXT NOT NULL,
            is_owner INTEGER NOT NULL DEFAULT 0,
            team_id INTEGER NOT NULL,
            subteam_id INTEGER NOT NULL DEFAULT 0,
            win INTEGER NOT NULL,
            champion_id INTEGER NOT NULL,
            champion_name TEXT NOT NULL,
            kills INTEGER NOT NULL,
            deaths INTEGER NOT NULL,
            assists INTEGER NOT NULL,
            kill_participation REAL NOT NULL DEFAULT 0,
            champ_level INTEGER NOT NULL,
            gold_earned INTEGER NOT NULL,
            minions_killed INTEGER NOT NULL,
            summoner1_id INTEGER NOT NULL,
            summoner2_id INTEGER NOT NULL,
            runes_json TEXT NOT NULL DEFAULT '[]',
            item0 INTEGER NOT NULL, item1 INTEGER NOT NULL, item2 INTEGER NOT NULL,
            item3 INTEGER NOT NULL, item4 INTEGER NOT NULL, item5 INTEGER NOT NULL,
            item6 INTEGER NOT NULL,
            PRIMARY KEY (match_id, participant_id)
        );
        CREATE TABLE skipped_matches (
            match_id TEXT PRIMARY KEY,
            reason TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        );
        INSERT INTO account VALUES (
            1, 'enc-acc1', NULL, 'MainAccount#EUW', 'mainaccount#euw',
            'europe', 1, 0, '2026-12-15T13:00:00+00:00'
        );
        INSERT INTO matches VALUES (
            'EUW1_ACC1', 1700000000000, 1800, 420, 'CLASSIC', '16.23.1', 0, '{}'
        );
        INSERT INTO participants VALUES (
            'EUW1_ACC1', 1, 'enc-acc1', 'MainAccount#EUW', 'mainaccount#euw',
            1, 100, 0, 1, 429, 'Kalista', 10, 2, 5, 0.6, 16, 13000, 200, 4, 7, '[]',
            0,0,0,0,0,0,0
        );
        INSERT INTO participants VALUES (
            'EUW1_ACC1', 2, 'enc-shared-enemy', 'SharedPlayer#EUW', 'sharedplayer#euw',
            0, 200, 0, 0, 222, 'Jinx', 3, 7, 2, 0.3, 15, 10000, 170, 4, 7, '[]',
            0,0,0,0,0,0,0
        );
        PRAGMA user_version = 2;
        """
    )
    raw.commit()
    raw.close()

    # Now import Account 2 (SecondAccount#EUW) into the SAME database via Riot API.
    monkeypatch.setenv("RIOT_API_KEY", "test-key")
    monkeypatch.setattr("app.riot_import.RequestPacer.wait", lambda _self: None)

    class FakeResponse:
        status_code = 200
        headers: dict[str, str] = {}
        is_error = False

        def __init__(self, value):
            self.value = value

        def json(self):
            return self.value

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, url, params=None):
            if "/riot/account/v1/accounts/by-riot-id/" in url:
                return FakeResponse({"puuid": "enc-acc2", "gameName": "SecondAccount", "tagLine": "EUW"})
            if url.endswith("/ids"):
                return FakeResponse(["EUW1_ACC2"])
            payload = match_payload(
                match_id="EUW1_ACC2",
                game_creation=1_710_000_000_000,
                me_puuid="enc-acc2",
                enemy_puuid="enc-shared-enemy",
                enemy_name="SharedPlayer",
                enemy_tag="EUW",
                enemy_team=100,
                me_win=False,
            )
            payload["info"]["participants"][0]["riotIdGameName"] = "SecondAccount"
            payload["info"]["participants"][0]["riotIdTagline"] = "EUW"
            return FakeResponse(payload)

    monkeypatch.setattr("app.riot_import.httpx.Client", FakeClient)

    assert import_history("SecondAccount#EUW", "europe", years=5) == (1, 0)

    # Playing on SecondAccount#EUW sees COMBINED history across both accounts!
    summary = history.get_roster_history(
        [{"riot_id": "SharedPlayer#EUW", "is_self": False}],
        {"gameName": "SecondAccount", "tagLine": "EUW", "puuid": "lcu-acc2"},
    )
    assert summary.available and summary.complete
    assert summary.matches_scanned == 2
    assert summary.accounts == ["MainAccount#EUW", "SecondAccount#EUW"]
    assert summary.stats[0]["games_against"] == 1
    assert summary.stats[0]["wins_against"] == 1
    assert summary.stats[0]["games_with"] == 1
    assert summary.stats[0]["losses_with"] == 1

    # Player history shows which account played each match!
    ph = history.get_player_history("SharedPlayer#EUW")
    assert len(ph["matches"]) == 2
    assert ph["matches"][0]["own"]["riot_id"] == "SecondAccount#EUW"
    assert ph["matches"][1]["own"]["riot_id"] == "MainAccount#EUW"


def test_import_uses_account_v1_supports_key_rotation_and_incremental_sync(monkeypatch, tmp_path):
    monkeypatch.setenv("LEAGUE_HISTORY_DB", str(tmp_path / "riot.sqlite3"))
    monkeypatch.setenv("RIOT_API_KEY", "day-1-key")
    monkeypatch.setattr("app.riot_import.RequestPacer.wait", lambda _self: None)
    requests: list[tuple[str, dict | None]] = []

    run_state = {"puuid": "enc-key-1-puuid", "ids": ["EUW1_123"]}

    class FakeResponse:
        headers: dict[str, str] = {}

        def __init__(self, value, status_code: int = 200):
            self.value = value
            self.status_code = status_code
            self.is_error = status_code >= 400

        def json(self):
            return self.value

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, url, params=None):
            requests.append((url, params))
            if "/riot/account/v1/accounts/by-riot-id/" in url:
                return FakeResponse(
                    {"puuid": run_state["puuid"], "gameName": "Me", "tagLine": "EUW"}
                )
            if url.endswith("/ids"):
                return FakeResponse(run_state["ids"])
            match_id = url.rsplit("/", 1)[-1]
            if match_id == "EUW1_404":
                return FakeResponse(None, status_code=404)
            return FakeResponse(
                match_payload(match_id=match_id, me_puuid=run_state["puuid"])
            )

    monkeypatch.setattr("app.riot_import.httpx.Client", FakeClient)

    # Run 1 (Key 1): imports EUW1_123 and records 404 match.
    run_state["ids"] = ["EUW1_123", "EUW1_404"]
    assert import_history("Me#EUW", "europe", years=5) == (1, 1)

    # Run 2 (New 24h Key -> DIFFERENT encrypted PUUID!): adds EUW1_999 without re-fetching EUW1_123 or EUW1_404!
    monkeypatch.setenv("RIOT_API_KEY", "day-2-key")
    run_state["puuid"] = "enc-key-2-puuid"
    run_state["ids"] = ["EUW1_999", "EUW1_123", "EUW1_404"]
    assert import_history("Me#EUW", "europe", years=5) == (1, 0)

    detail_requests = [
        url for url, _ in requests if "/lol/match/v5/matches/" in url and not url.endswith("/ids")
    ]
    assert len(detail_requests) == 3  # EUW1_123, EUW1_404 (once!), EUW1_999

    # Both matches (from Key 1 AND Key 2!) count together because of is_owner=1!
    summary = history.get_roster_history(
        [{"riot_id": "Enemy#123", "is_self": False}],
        {"gameName": "Me", "tagLine": "EUW", "puuid": "lcu-uuid"},
    )
    assert summary.stats[0]["games_against"] == 2
    assert summary.matches_scanned == 2


def test_import_shifts_endtime_window_past_offset_cap(monkeypatch, tmp_path):
    monkeypatch.setenv("LEAGUE_HISTORY_DB", str(tmp_path / "window.sqlite3"))
    monkeypatch.setenv("RIOT_API_KEY", "test-key")
    monkeypatch.setattr("app.riot_import.RequestPacer.wait", lambda _self: None)
    monkeypatch.setattr(riot_import, "MATCH_ID_PAGE_SIZE", 2)
    monkeypatch.setattr(riot_import, "MAX_OFFSET_BEFORE_WINDOW_SHIFT", 2)

    id_calls: list[dict] = []

    class FakeResponse:
        status_code = 200
        headers: dict[str, str] = {}
        is_error = False

        def __init__(self, value):
            self.value = value

        def json(self):
            return self.value

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, url, params=None):
            if "/riot/account/v1/accounts/by-riot-id/" in url:
                assert url.startswith("https://asia.api.riotgames.com/")
                return FakeResponse({"puuid": "enc-sea", "gameName": "Me", "tagLine": "OCE"})
            if url.endswith("/ids"):
                id_calls.append(dict(params or {}))
                end_time = (params or {}).get("endTime")
                if end_time is None:
                    # Simulate a short page (< MATCH_ID_PAGE_SIZE) caused by filtered custom games.
                    return FakeResponse(["OC1_3"])
                if end_time >= 1_740_000_000:
                    return FakeResponse(["OC1_2"])
                if end_time >= 1_730_000_000:
                    return FakeResponse(["OC1_1"])
                return FakeResponse([])
            match_id = url.rsplit("/", 1)[-1]
            timestamps = {"OC1_3": 1_750_000_000_000, "OC1_2": 1_740_000_000_000, "OC1_1": 1_730_000_000_000}
            return FakeResponse(
                match_payload(match_id=match_id, game_creation=timestamps[match_id], me_puuid="enc-sea")
            )

    monkeypatch.setattr("app.riot_import.httpx.Client", FakeClient)

    imported, unavailable = import_history("Me#OCE", "sea", years=5)

    assert (imported, unavailable) == (3, 0)
    assert len(id_calls) == 4
    assert "endTime" not in id_calls[0]
    assert id_calls[1]["start"] == 0
    assert id_calls[1]["endTime"] == 1_749_999_999
    assert id_calls[2]["endTime"] == 1_739_999_999
    assert id_calls[3]["endTime"] == 1_729_999_999


def test_import_retries_transient_503_errors(monkeypatch, tmp_path):
    monkeypatch.setenv("LEAGUE_HISTORY_DB", str(tmp_path / "retry.sqlite3"))
    monkeypatch.setenv("RIOT_API_KEY", "test-key")
    monkeypatch.setattr("app.riot_import.RequestPacer.wait", lambda _self: None)
    monkeypatch.setattr("app.riot_import.time.sleep", lambda _s: None)

    attempts = {"account": 0}

    class FakeResponse:
        headers: dict[str, str] = {}

        def __init__(self, value, status_code: int = 200):
            self.value = value
            self.status_code = status_code
            self.is_error = status_code >= 400

        def json(self):
            return self.value

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, url, params=None):
            if "/riot/account/v1/accounts/by-riot-id/" in url:
                attempts["account"] += 1
                if attempts["account"] == 1:
                    return FakeResponse({}, status_code=503)
                return FakeResponse({"puuid": "enc-me", "gameName": "Me", "tagLine": "EUW"})
            if url.endswith("/ids"):
                return FakeResponse([])
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr("app.riot_import.httpx.Client", FakeClient)

    assert import_history("Me#EUW", "europe", years=5) == (0, 0)
    assert attempts["account"] == 2


def test_update_all_accounts_syncs_every_stored_account(monkeypatch, tmp_path):
    db_path = tmp_path / "all_accounts.sqlite3"
    monkeypatch.setenv("LEAGUE_HISTORY_DB", str(db_path))
    monkeypatch.setattr("app.riot_import.RequestPacer.wait", lambda _self: None)

    connection = history.connect_database()
    try:
        history.initialize_database(connection)
        a1 = history.save_account(connection, "old-p1", "MainAccount#EUW", "europe")
        a2 = history.save_account(connection, "old-p2", "SecondAccount#EUW", "europe")
        a3 = history.save_account(connection, "old-p3", "ThirdAccount#EUW", "europe")
        history.finish_import(connection, complete=True, account_id=a1)
        history.finish_import(connection, complete=True, account_id=a2)
        history.finish_import(connection, complete=True, account_id=a3)
    finally:
        connection.close()

    puuids = {
        "MainAccount": ("new-p1", "MainAccount", "EUW", ["EUW1_NEW1"]),
        "SecondAccount": ("new-p2", "SecondAccount", "EUW", []),
        "ThirdAccount": ("new-p3", "ThirdAccount", "EUW", ["EUW1_NEW3"]),
    }

    class FakeResponse:
        status_code = 200
        headers: dict[str, str] = {}
        is_error = False

        def __init__(self, value):
            self.value = value

        def json(self):
            return self.value

    class FakeClient:
        def __init__(self, **kwargs):
            assert kwargs["headers"]["X-Riot-Token"] == "secret-key"

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, url, params=None):
            if "/riot/account/v1/accounts/by-riot-id/" in url:
                name = url.split("/by-riot-id/", 1)[1].split("/", 1)[0]
                puuid, game_name, tag_line, _ = puuids[name]
                return FakeResponse({"puuid": puuid, "gameName": game_name, "tagLine": tag_line})
            if url.endswith("/ids"):
                for puuid, _, _, ids in puuids.values():
                    if puuid in url:
                        return FakeResponse(ids if (params or {}).get("endTime") is None else [])
                return FakeResponse([])
            match_id = url.rsplit("/", 1)[-1]
            owner = "new-p1" if match_id == "EUW1_NEW1" else "new-p3"
            return FakeResponse(match_payload(match_id=match_id, me_puuid=owner))

    monkeypatch.setattr("app.riot_import.httpx.Client", FakeClient)

    results = riot_import.update_all_accounts(api_key="  secret-key \n")
    assert results == [
        ("MainAccount#EUW", 1, 0),
        ("SecondAccount#EUW", 0, 0),
        ("ThirdAccount#EUW", 1, 0),
    ]


def test_frequent_players_merges_name_changes_filters_and_sorts(monkeypatch, tmp_path):
    monkeypatch.setenv("LEAGUE_HISTORY_DB", str(tmp_path / "freq.sqlite3"))
    connection = history.connect_database()
    try:
        history.initialize_database(connection)
        acc_id = history.save_account(connection, "enc-me-puuid-1", "Me#EUW", "europe")
        # 4 games with Enemy (3 under NewName#EUW, 1 under OldName#EUW via same puuid) + 2 against = 6 total!
        for i in range(6):
            is_old = i == 0
            is_against = i >= 4
            history.save_match(
                connection,
                f"EUW1_F{i}",
                match_payload(
                    match_id=f"EUW1_F{i}",
                    game_creation=1_700_000_000_000 + i * 10_000_000,
                    enemy_puuid="enc-enemy-puuid-1",
                    enemy_name="OldName" if is_old else "NewName",
                    enemy_tag="OLD" if is_old else "EUW",
                    enemy_team=200 if is_against else 100,
                    me_win=i % 2 == 0,
                ),
                owner_puuid="enc-me-puuid-1",
                owner_account_id=acc_id,
            )
        history.finish_import(connection, complete=True, account_id=acc_id)
    finally:
        connection.close()

    # min_games=5 includes NewName#EUW (6 games) and Ally#456 (6 games).
    result = history.get_frequent_players(min_games=5, sort_by="games_against", sort_dir="desc")
    assert result["total_matches"] == 6
    assert result["total_players_matched"] == 2
    top = result["players"][0]
    assert top["riot_id"] == "NewName#EUW"
    assert top["previous_riot_ids"] == ["OldName#OLD"]
    assert top["total_games"] == 6
    assert top["games_with"] == 4
    assert top["games_against"] == 2

    # Filtering by search on previous name still finds NewName#EUW.
    searched = history.get_frequent_players(min_games=5, search="oldname")
    assert len(searched["players"]) == 1
    assert searched["players"][0]["riot_id"] == "NewName#EUW"

    # Accounts with stats reports accurate match_count and timestamps.
    accounts_stats = history.get_accounts_with_stats()
    assert accounts_stats["total_matches"] == 6
    assert accounts_stats["accounts"][0]["match_count"] == 6
    assert accounts_stats["accounts"][0]["oldest_match"] == 1_700_000_000_000


def test_import_job_manager_runs_and_completes(monkeypatch, tmp_path):
    import time
    from app.import_jobs import ImportJobManager

    monkeypatch.setenv("LEAGUE_HISTORY_DB", str(tmp_path / "job.sqlite3"))

    def fake_import_history(riot_id, region, years=5, **kwargs):
        cb = kwargs.get("on_progress")
        if cb:
            cb({"event": "account_started", "riot_id": riot_id, "mode": "sync", "imported": 0, "unavailable": 0, "total_stored": 0})
            cb({"event": "match_imported", "riot_id": riot_id, "match_id": "EUW1_1", "imported": 1, "unavailable": 0, "total_stored": 1})
            cb({"event": "account_finished", "riot_id": riot_id, "imported": 1, "unavailable": 0, "total_stored": 1})
        return 1, 0

    monkeypatch.setattr("app.import_jobs.import_history", fake_import_history)

    manager = ImportJobManager()
    started = manager.start_job(api_key="test-key", riot_id="Me#EUW", region="europe")
    assert started["status"] in {"running", "completed"}

    for _ in range(50):
        status = manager.get_status()
        if status["status"] != "running":
            break
        time.sleep(0.02)

    final = manager.get_status()
    assert final["status"] == "completed"
    assert final["imported_this_run"] == 1
    assert final["total_stored"] == 1
    assert "test-key" not in str(final)


def test_import_requires_key_before_opening_database(monkeypatch, tmp_path):
    db_path = tmp_path / "riot.sqlite3"
    monkeypatch.setenv("LEAGUE_HISTORY_DB", str(db_path))
    monkeypatch.delenv("RIOT_API_KEY", raising=False)

    with pytest.raises(RiotApiError, match="RIOT_API_KEY"):
        import_history("Me#EUW", "europe")
    assert not db_path.exists()
