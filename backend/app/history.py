import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 3
REMAKE_DURATION_SECONDS = 300
ABORTED_GAME_RESULTS = {"Abort_Unexpected", "Abort_TooFewPlayers"}

_PARTICIPANT_COLUMNS = (
    "riot_id",
    "champion_id",
    "champion_name",
    "team_id",
    "subteam_id",
    "win",
    "kills",
    "deaths",
    "assists",
    "kill_participation",
    "champ_level",
    "gold_earned",
    "minions_killed",
    "summoner1_id",
    "summoner2_id",
    "runes_json",
    "item0",
    "item1",
    "item2",
    "item3",
    "item4",
    "item5",
    "item6",
)


class HistoryDatabaseError(Exception):
    pass


class HistoryNotFoundError(HistoryDatabaseError):
    pass


class HistoryValidationError(HistoryDatabaseError):
    pass


@dataclass(frozen=True)
class HistorySummary:
    stats: list[dict[str, int]]
    available: bool
    complete: bool
    matches_scanned: int
    message: str | None = None
    accounts: list[str] = field(default_factory=list)


def _database_path() -> Path:
    configured = os.getenv("LEAGUE_HISTORY_DB")
    if configured:
        return Path(configured)
    if os.name == "nt":
        local_app_data = os.getenv("LOCALAPPDATA")
        root = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
    else:
        xdg_data = os.getenv("XDG_DATA_HOME")
        root = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"
    return root / "LeagueHistory" / "riot-match-history.sqlite3"


def connect_database() -> sqlite3.Connection:
    path = _database_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA synchronous = NORMAL")
        return connection
    except (sqlite3.Error, OSError) as error:
        raise HistoryDatabaseError("The Riot match-history database could not be opened.") from error


@contextmanager
def database_connection() -> Iterator[sqlite3.Connection]:
    connection = connect_database()
    try:
        yield connection
    finally:
        connection.close()


def _table_names(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(row["name"]) for row in rows}


def _table_columns(connection: sqlite3.Connection, table_name: str) -> set[str]:
    rows = connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(row["name"]) for row in rows}


def initialize_database(connection: sqlite3.Connection) -> None:
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                puuid TEXT NOT NULL,
                lcu_puuid TEXT,
                riot_id TEXT NOT NULL,
                riot_id_key TEXT NOT NULL UNIQUE,
                routing_region TEXT NOT NULL,
                import_complete INTEGER NOT NULL DEFAULT 0,
                unavailable_matches INTEGER NOT NULL DEFAULT 0,
                imported_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS matches (
                match_id TEXT PRIMARY KEY,
                game_creation INTEGER NOT NULL,
                game_duration INTEGER NOT NULL,
                queue_id INTEGER NOT NULL,
                game_mode TEXT NOT NULL,
                game_version TEXT NOT NULL,
                is_remake INTEGER NOT NULL DEFAULT 0,
                match_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS participants (
                match_id TEXT NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
                participant_id INTEGER NOT NULL,
                puuid TEXT,
                riot_id TEXT NOT NULL,
                riot_id_key TEXT NOT NULL,
                is_owner INTEGER NOT NULL DEFAULT 0,
                owner_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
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
                item0 INTEGER NOT NULL,
                item1 INTEGER NOT NULL,
                item2 INTEGER NOT NULL,
                item3 INTEGER NOT NULL,
                item4 INTEGER NOT NULL,
                item5 INTEGER NOT NULL,
                item6 INTEGER NOT NULL,
                PRIMARY KEY (match_id, participant_id)
            );
            CREATE TABLE IF NOT EXISTS skipped_matches (
                match_id TEXT PRIMARY KEY,
                reason TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            );
            """
        )

        # Migrate pre-v3 databases cleanly without losing stored matches.
        tables = _table_names(connection)
        match_cols = _table_columns(connection, "matches")
        if "is_remake" not in match_cols:
            connection.execute("ALTER TABLE matches ADD COLUMN is_remake INTEGER NOT NULL DEFAULT 0")

        participant_cols = _table_columns(connection, "participants")
        if "is_owner" not in participant_cols:
            connection.execute(
                "ALTER TABLE participants ADD COLUMN is_owner INTEGER NOT NULL DEFAULT 0"
            )
        if "owner_account_id" not in participant_cols:
            connection.execute(
                "ALTER TABLE participants ADD COLUMN owner_account_id INTEGER"
            )
        if "subteam_id" not in participant_cols:
            connection.execute(
                "ALTER TABLE participants ADD COLUMN subteam_id INTEGER NOT NULL DEFAULT 0"
            )

        current_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if current_version < SCHEMA_VERSION:
            if "account" in tables:
                legacy_cols = _table_columns(connection, "account")
                has_lcu = "lcu_puuid" in legacy_cols
                has_key = "riot_id_key" in legacy_cols
                legacy_row = connection.execute("SELECT * FROM account WHERE id = 1").fetchone()
                if legacy_row is not None:
                    legacy_riot_id = str(legacy_row["riot_id"] or "").strip()
                    legacy_key = (
                        str(legacy_row["riot_id_key"]).strip().casefold()
                        if has_key and legacy_row["riot_id_key"]
                        else legacy_riot_id.casefold()
                    )
                    legacy_lcu = legacy_row["lcu_puuid"] if has_lcu else None
                    connection.execute(
                        """
                        INSERT OR IGNORE INTO accounts (
                            id, puuid, lcu_puuid, riot_id, riot_id_key, routing_region,
                            import_complete, unavailable_matches, imported_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            int(legacy_row["id"]),
                            legacy_row["puuid"],
                            legacy_lcu,
                            legacy_riot_id,
                            legacy_key,
                            legacy_row["routing_region"],
                            int(legacy_row["import_complete"]),
                            int(legacy_row["unavailable_matches"]),
                            legacy_row["imported_at"],
                        ),
                    )
                connection.execute("DROP TABLE account")

            # Backfill is_owner & owner_account_id for legacy v1/v2 participant rows.
            account_rows = connection.execute("SELECT id, puuid, riot_id_key FROM accounts").fetchall()
            for acc in account_rows:
                connection.execute(
                    """
                    UPDATE participants
                    SET is_owner = 1,
                        owner_account_id = COALESCE(owner_account_id, ?)
                    WHERE (puuid IS NOT NULL AND puuid = ?)
                       OR (is_owner = 1 AND owner_account_id IS NULL AND riot_id_key = ?)
                    """,
                    (int(acc["id"]), acc["puuid"], acc["riot_id_key"]),
                )
            if len(account_rows) == 1:
                connection.execute(
                    """
                    UPDATE participants
                    SET owner_account_id = ?
                    WHERE is_owner = 1 AND owner_account_id IS NULL
                    """,
                    (int(account_rows[0]["id"]),),
                )

            connection.execute(
                """
                UPDATE matches
                SET is_remake = 1
                WHERE is_remake = 0 AND game_duration < ?
                """,
                (REMAKE_DURATION_SECONDS,),
            )

        connection.executescript(
            """
            CREATE INDEX IF NOT EXISTS participants_riot_id_key
                ON participants(riot_id_key);
            CREATE INDEX IF NOT EXISTS participants_puuid
                ON participants(puuid, match_id);
            CREATE INDEX IF NOT EXISTS participants_is_owner
                ON participants(is_owner, match_id);
            CREATE INDEX IF NOT EXISTS participants_owner_account
                ON participants(owner_account_id, match_id);
            CREATE INDEX IF NOT EXISTS matches_game_creation
                ON matches(game_creation DESC);
            """
        )
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.commit()
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The Riot match-history database schema could not be created.") from error


def ensure_database_initialized(connection: sqlite3.Connection) -> None:
    try:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The Riot match-history database could not be read.") from error
    if version != SCHEMA_VERSION:
        initialize_database(connection)


def _riot_id(player: dict[str, Any]) -> str:
    game_name = player.get("riotIdGameName") or player.get("gameName")
    tag_line = player.get("riotIdTagline") or player.get("riotIdTagLine") or player.get("tagLine")
    if isinstance(game_name, str) and isinstance(tag_line, str):
        clean_name = game_name.strip()
        clean_tag = tag_line.strip()
        if clean_name and clean_tag:
            return f"{clean_name}#{clean_tag}"

    direct_id = player.get("riotId")
    if isinstance(direct_id, str) and direct_id.strip():
        return direct_id.strip()

    summoner_name = player.get("summonerName")
    if isinstance(summoner_name, str) and summoner_name.strip():
        return summoner_name.strip()
    return ""


def _is_remake_match(info: dict[str, Any], duration: int) -> bool:
    if duration < REMAKE_DURATION_SECONDS:
        return True
    end_result = info.get("endOfGameResult")
    return isinstance(end_result, str) and end_result in ABORTED_GAME_RESULTS


def _is_same_team(
    own_team: int,
    own_subteam: int,
    other_team: int,
    other_subteam: int,
) -> bool:
    if own_subteam > 0 or other_subteam > 0:
        return own_subteam == other_subteam
    return own_team == other_team


def _participant_stats(participant: dict[str, Any]) -> dict[str, Any]:
    challenges = participant.get("challenges")
    kill_participation = (
        float(challenges.get("killParticipation") or 0)
        if isinstance(challenges, dict)
        else 0.0
    )
    perks = participant.get("perks")
    runes = []
    if isinstance(perks, dict) and isinstance(perks.get("styles"), list):
        for style in perks["styles"]:
            selections = style.get("selections") if isinstance(style, dict) else None
            if not isinstance(selections, list):
                continue
            runes.extend(
                int(selection["perk"])
                for selection in selections
                if isinstance(selection, dict) and selection.get("perk")
            )
    return {
        "puuid": participant.get("puuid"),
        "riot_id": _riot_id(participant),
        "team_id": int(participant.get("teamId") or 0),
        "subteam_id": int(participant.get("playerSubteamId") or 0),
        "win": bool(participant.get("win")),
        "champion_id": int(participant.get("championId") or 0),
        "champion_name": str(participant.get("championName") or "Unknown"),
        "kills": int(participant.get("kills") or 0),
        "deaths": int(participant.get("deaths") or 0),
        "assists": int(participant.get("assists") or 0),
        "kill_participation": kill_participation,
        "champ_level": int(participant.get("champLevel") or 0),
        "gold_earned": int(participant.get("goldEarned") or 0),
        "minions_killed": int(participant.get("totalMinionsKilled") or 0)
        + int(participant.get("neutralMinionsKilled") or 0),
        "summoner1_id": int(participant.get("summoner1Id") or 0),
        "summoner2_id": int(participant.get("summoner2Id") or 0),
        "runes": runes,
        "items": [int(participant.get(f"item{index}") or 0) for index in range(7)],
    }


def _find_account_row(
    connection: sqlite3.Connection,
    *,
    puuid: str | None = None,
    riot_id: str | None = None,
    lcu_puuid: str | None = None,
) -> sqlite3.Row | None:
    if lcu_puuid:
        row = connection.execute(
            "SELECT * FROM accounts WHERE lcu_puuid = ?", (lcu_puuid,)
        ).fetchone()
        if row is not None:
            return row
    if puuid:
        row = connection.execute("SELECT * FROM accounts WHERE puuid = ?", (puuid,)).fetchone()
        if row is not None:
            return row
    if riot_id:
        key = riot_id.strip().casefold()
        if key:
            row = connection.execute(
                "SELECT * FROM accounts WHERE riot_id_key = ?", (key,)
            ).fetchone()
            if row is not None:
                return row
    return None


def get_accounts(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure_database_initialized(connection)
    try:
        rows = connection.execute("SELECT * FROM accounts ORDER BY id").fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The League accounts could not be read from the local database.") from error


def get_account(
    connection: sqlite3.Connection,
    *,
    puuid: str | None = None,
    riot_id: str | None = None,
    lcu_puuid: str | None = None,
) -> dict[str, Any] | None:
    ensure_database_initialized(connection)
    try:
        if puuid is None and riot_id is None and lcu_puuid is None:
            row = connection.execute("SELECT * FROM accounts ORDER BY id LIMIT 1").fetchone()
        else:
            row = _find_account_row(
                connection, puuid=puuid, riot_id=riot_id, lcu_puuid=lcu_puuid
            )
        return dict(row) if row is not None else None
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The League account could not be read from the local database.") from error


def save_account(
    connection: sqlite3.Connection,
    puuid: str,
    riot_id: str,
    region: str,
    *,
    lcu_puuid: str | None = None,
    reset_complete: bool = False,
) -> int:
    initialize_database(connection)
    clean_riot_id = riot_id.strip()
    riot_id_key = clean_riot_id.casefold()
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        existing = _find_account_row(
            connection, puuid=puuid, riot_id=clean_riot_id, lcu_puuid=lcu_puuid
        )
        if existing is not None:
            account_id = int(existing["id"])
            preserved_complete = 0 if reset_complete else int(existing["import_complete"])
            effective_lcu_puuid = lcu_puuid or existing["lcu_puuid"]
            connection.execute(
                """
                UPDATE accounts
                SET puuid = ?,
                    lcu_puuid = ?,
                    riot_id = ?,
                    riot_id_key = ?,
                    routing_region = ?,
                    import_complete = ?,
                    imported_at = ?
                WHERE id = ?
                """,
                (
                    puuid,
                    effective_lcu_puuid,
                    clean_riot_id,
                    riot_id_key,
                    region,
                    preserved_complete,
                    now_iso,
                    account_id,
                ),
            )
            connection.commit()
            return account_id

        cursor = connection.execute(
            """
            INSERT INTO accounts (
                puuid, lcu_puuid, riot_id, riot_id_key, routing_region,
                import_complete, unavailable_matches, imported_at
            )
            VALUES (?, ?, ?, ?, ?, 0, 0, ?)
            """,
            (puuid, lcu_puuid, clean_riot_id, riot_id_key, region, now_iso),
        )
        connection.commit()
        return int(cursor.lastrowid)
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The League account could not be saved to the local database.") from error


def has_match(connection: sqlite3.Connection, match_id: str) -> bool:
    try:
        return (
            connection.execute("SELECT 1 FROM matches WHERE match_id = ?", (match_id,)).fetchone()
            is not None
        )
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The local match database could not be queried.") from error


def get_existing_match_ids(connection: sqlite3.Connection) -> set[str]:
    try:
        rows = connection.execute("SELECT match_id FROM matches").fetchall()
        return {str(row["match_id"]) for row in rows}
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The local match database could not be queried.") from error


def get_skipped_match_ids(connection: sqlite3.Connection) -> set[str]:
    try:
        rows = connection.execute("SELECT match_id FROM skipped_matches").fetchall()
        return {str(row["match_id"]) for row in rows}
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The local match database could not be queried.") from error


def record_skipped_match(connection: sqlite3.Connection, match_id: str, reason: str) -> None:
    try:
        with connection:
            connection.execute(
                """
                INSERT OR REPLACE INTO skipped_matches (match_id, reason, recorded_at)
                VALUES (?, ?, ?)
                """,
                (match_id, reason, datetime.now(timezone.utc).isoformat()),
            )
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The skipped match could not be recorded.") from error


def get_match_creation_seconds(connection: sqlite3.Connection, match_id: str) -> int | None:
    try:
        row = connection.execute(
            "SELECT game_creation FROM matches WHERE match_id = ?",
            (match_id,),
        ).fetchone()
        if row is None:
            return None
        creation = int(row["game_creation"])
        return creation // 1000 if creation > 10_000_000_000 else creation
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The local match database could not be queried.") from error


def save_match(
    connection: sqlite3.Connection,
    match_id: str,
    payload: dict[str, Any],
    *,
    owner_puuid: str | None = None,
    owner_account_id: int | None = None,
) -> None:
    info = payload.get("info")
    if not isinstance(info, dict):
        raise HistoryDatabaseError(f"Riot returned match {match_id} without match details.")
    participants = info.get("participants")
    if not isinstance(participants, list):
        raise HistoryDatabaseError(f"Riot returned match {match_id} without participants.")
    try:
        effective_owner_puuid = owner_puuid
        effective_account_id = owner_account_id
        owner_riot_id_key = ""

        if effective_account_id is not None and effective_owner_puuid is None:
            acc_row = connection.execute(
                "SELECT puuid, riot_id_key FROM accounts WHERE id = ?",
                (effective_account_id,),
            ).fetchone()
            if acc_row is not None:
                effective_owner_puuid = acc_row["puuid"]
                owner_riot_id_key = str(acc_row["riot_id_key"] or "")
        elif effective_owner_puuid is not None and effective_account_id is None:
            acc_row = connection.execute(
                "SELECT id, riot_id_key FROM accounts WHERE puuid = ?",
                (effective_owner_puuid,),
            ).fetchone()
            if acc_row is not None:
                effective_account_id = int(acc_row["id"])
                owner_riot_id_key = str(acc_row["riot_id_key"] or "")
        elif effective_owner_puuid is None and effective_account_id is None:
            acc_row = connection.execute(
                "SELECT id, puuid, riot_id_key FROM accounts ORDER BY id LIMIT 1"
            ).fetchone()
            if acc_row is not None:
                effective_account_id = int(acc_row["id"])
                effective_owner_puuid = acc_row["puuid"]
                owner_riot_id_key = str(acc_row["riot_id_key"] or "")

        creation = int(info["gameCreation"])
        duration = int(info["gameDuration"])
        queue_id = int(info.get("queueId") or 0)
        game_mode = str(info.get("gameMode") or "UNKNOWN")
        game_version = str(info.get("gameVersion") or "")
        is_remake = int(_is_remake_match(info, duration))
        json_data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO matches (
                    match_id, game_creation, game_duration, queue_id,
                    game_mode, game_version, is_remake, match_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    match_id,
                    creation,
                    duration,
                    queue_id,
                    game_mode,
                    game_version,
                    is_remake,
                    json_data,
                ),
            )
            for participant_id, participant in enumerate(participants, start=1):
                if not isinstance(participant, dict):
                    continue
                stats = _participant_stats(participant)
                riot_id_key = stats["riot_id"].casefold()
                is_owner = int(
                    bool(effective_owner_puuid and stats["puuid"] == effective_owner_puuid)
                    or bool(
                        not effective_owner_puuid
                        and owner_riot_id_key
                        and riot_id_key == owner_riot_id_key
                    )
                )
                row_owner_account_id = effective_account_id if is_owner else None
                connection.execute(
                    """
                    INSERT OR REPLACE INTO participants (
                        match_id, participant_id, puuid, riot_id, riot_id_key,
                        is_owner, owner_account_id,
                        team_id, subteam_id, win, champion_id, champion_name,
                        kills, deaths, assists, kill_participation,
                        champ_level, gold_earned, minions_killed, summoner1_id, summoner2_id,
                        runes_json, item0, item1, item2, item3, item4, item5, item6
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    (
                        match_id,
                        participant_id,
                        stats["puuid"],
                        stats["riot_id"],
                        riot_id_key,
                        is_owner,
                        row_owner_account_id,
                        stats["team_id"],
                        stats["subteam_id"],
                        int(stats["win"]),
                        stats["champion_id"],
                        stats["champion_name"],
                        stats["kills"],
                        stats["deaths"],
                        stats["assists"],
                        stats["kill_participation"],
                        stats["champ_level"],
                        stats["gold_earned"],
                        stats["minions_killed"],
                        stats["summoner1_id"],
                        stats["summoner2_id"],
                        json.dumps(stats["runes"]),
                        *stats["items"],
                    ),
                )
    except (KeyError, TypeError, ValueError, sqlite3.Error) as error:
        raise HistoryDatabaseError(f"Riot match {match_id} could not be saved.") from error


def finish_import(
    connection: sqlite3.Connection,
    complete: bool,
    unavailable: int = 0,
    *,
    account_id: int | None = None,
) -> None:
    try:
        if account_id is None:
            row = connection.execute("SELECT id FROM accounts ORDER BY id LIMIT 1").fetchone()
            if row is None:
                return
            account_id = int(row["id"])
        connection.execute(
            """
            UPDATE accounts
            SET import_complete = ?,
                unavailable_matches = MAX(unavailable_matches, ?),
                imported_at = ?
            WHERE id = ?
            """,
            (int(complete), unavailable, datetime.now(timezone.utc).isoformat(), account_id),
        )
        connection.commit()
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The import status could not be saved.") from error


def _empty_stats() -> dict[str, int]:
    return {
        "games_against": 0,
        "wins_against": 0,
        "losses_against": 0,
        "games_with": 0,
        "wins_with": 0,
        "losses_with": 0,
    }


def _is_valid_player_puuid(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and value != "BOT"


def _bind_lcu_puuid_if_matching(
    connection: sqlite3.Connection,
    accounts: list[sqlite3.Row],
    summoner: dict[str, Any],
) -> None:
    lcu_puuid = summoner.get("puuid")
    own_riot_id_key = _riot_id(summoner).casefold()
    if not isinstance(lcu_puuid, str) or not lcu_puuid or not own_riot_id_key:
        return
    for account in accounts:
        if account["riot_id_key"] == own_riot_id_key and not account["lcu_puuid"]:
            try:
                with connection:
                    connection.execute(
                        "UPDATE accounts SET lcu_puuid = ? WHERE id = ?",
                        (lcu_puuid, int(account["id"])),
                    )
            except sqlite3.Error:
                pass
            return


def get_roster_history(roster: list[dict[str, Any]], summoner: dict[str, Any]) -> HistorySummary:
    stats = [_empty_stats() for _ in roster]
    try:
        with database_connection() as connection:
            ensure_database_initialized(connection)
            accounts = connection.execute("SELECT * FROM accounts ORDER BY id").fetchall()
            if not accounts:
                return HistorySummary(
                    stats,
                    False,
                    False,
                    0,
                    "No Riot match history has been imported yet.",
                )

            _bind_lcu_puuid_if_matching(connection, accounts, summoner)
            account_names = [str(acc["riot_id"]) for acc in accounts]
            match_count = int(connection.execute("SELECT COUNT(*) FROM matches").fetchone()[0])

            key_to_indices: dict[str, list[int]] = {}
            for index, player in enumerate(roster):
                if player.get("is_self"):
                    continue
                riot_id_key = str(player.get("riot_id") or "").strip().casefold()
                if riot_id_key:
                    key_to_indices.setdefault(riot_id_key, []).append(index)

            if key_to_indices and match_count > 0:
                target_keys = list(key_to_indices.keys())
                placeholders = ",".join("?" for _ in target_keys)
                identity_rows = connection.execute(
                    f"""
                    SELECT DISTINCT riot_id_key, puuid
                    FROM participants
                    WHERE is_owner = 0 AND riot_id_key IN ({placeholders})
                    """,
                    target_keys,
                ).fetchall()

                matched_keys: set[str] = set()
                puuid_to_indices: dict[str, set[int]] = {}
                for identity in identity_rows:
                    key = str(identity["riot_id_key"])
                    matched_keys.add(key)
                    puuid = identity["puuid"]
                    if _is_valid_player_puuid(puuid):
                        puuid_to_indices.setdefault(str(puuid), set()).update(key_to_indices[key])

                if matched_keys:
                    clauses = [f"other.riot_id_key IN ({','.join('?' for _ in matched_keys)})"]
                    params: list[Any] = list(matched_keys)
                    if puuid_to_indices:
                        clauses.append(
                            f"other.puuid IN ({','.join('?' for _ in puuid_to_indices)})"
                        )
                        params.extend(puuid_to_indices.keys())

                    rows = connection.execute(
                        f"""
                        SELECT
                            m.match_id,
                            own.team_id AS own_team,
                            own.subteam_id AS own_subteam,
                            own.win AS own_win,
                            other.riot_id_key AS other_riot_id_key,
                            other.puuid AS other_puuid,
                            other.team_id AS other_team,
                            other.subteam_id AS other_subteam
                        FROM matches AS m
                        JOIN participants AS own
                            ON own.match_id = m.match_id AND own.is_owner = 1
                        JOIN participants AS other
                            ON other.match_id = m.match_id
                           AND other.is_owner = 0
                           AND ({' OR '.join(clauses)})
                        WHERE m.is_remake = 0
                        """,
                        params,
                    ).fetchall()

                    seen_per_player: set[tuple[int, str]] = set()
                    for row in rows:
                        indices: set[int] = set()
                        row_key = str(row["other_riot_id_key"])
                        if row_key in key_to_indices:
                            indices.update(key_to_indices[row_key])
                        row_puuid = row["other_puuid"]
                        if _is_valid_player_puuid(row_puuid) and str(row_puuid) in puuid_to_indices:
                            indices.update(puuid_to_indices[str(row_puuid)])

                        relation = (
                            "with"
                            if _is_same_team(
                                int(row["own_team"]),
                                int(row["own_subteam"]),
                                int(row["other_team"]),
                                int(row["other_subteam"]),
                            )
                            else "against"
                        )
                        result_key = f"{'wins' if row['own_win'] else 'losses'}_{relation}"
                        match_id = str(row["match_id"])
                        for index in indices:
                            pair = (index, match_id)
                            if pair in seen_per_player:
                                continue
                            seen_per_player.add(pair)
                            stats[index][f"games_{relation}"] += 1
                            stats[index][result_key] += 1

            incomplete_accounts = [str(a["riot_id"]) for a in accounts if not a["import_complete"]]
            total_unavailable = sum(int(a["unavailable_matches"] or 0) for a in accounts)
            message = None
            if incomplete_accounts:
                label = ", ".join(incomplete_accounts)
                message = f"The Riot history import is incomplete for {label}; some matches may be missing."
            elif total_unavailable:
                message = (
                    f"{total_unavailable} Riot match details were unavailable "
                    "during import."
                )
            return HistorySummary(
                stats=stats,
                available=match_count > 0,
                complete=not incomplete_accounts and total_unavailable == 0,
                matches_scanned=match_count,
                message=message,
                accounts=account_names,
            )
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The Riot match-history database could not be read.") from error


def _participant_from_prefixed_row(row: sqlite3.Row, prefix: str) -> dict[str, Any]:
    return {
        "riot_id": row[f"{prefix}riot_id"] or "Unknown player",
        "champion_id": row[f"{prefix}champion_id"],
        "champion_name": row[f"{prefix}champion_name"],
        "team_id": row[f"{prefix}team_id"],
        "win": bool(row[f"{prefix}win"]),
        "kills": row[f"{prefix}kills"],
        "deaths": row[f"{prefix}deaths"],
        "assists": row[f"{prefix}assists"],
        "kill_participation": row[f"{prefix}kill_participation"],
        "champ_level": row[f"{prefix}champ_level"],
        "gold_earned": row[f"{prefix}gold_earned"],
        "minions_killed": row[f"{prefix}minions_killed"],
        "summoner1_id": row[f"{prefix}summoner1_id"],
        "summoner2_id": row[f"{prefix}summoner2_id"],
        "runes": json.loads(row[f"{prefix}runes_json"]),
        "items": [row[f"{prefix}item{index}"] for index in range(7)],
    }


def _participant_select_sql(alias: str, prefix: str) -> str:
    return ", ".join(f"{alias}.{col} AS {prefix}{col}" for col in _PARTICIPANT_COLUMNS)


def get_player_history(riot_id: str) -> dict[str, Any]:
    riot_id_key = riot_id.strip().casefold()
    if not riot_id_key:
        raise HistoryValidationError("A non-empty Riot ID is required.")
    try:
        with database_connection() as connection:
            ensure_database_initialized(connection)
            has_any_account = connection.execute("SELECT 1 FROM accounts LIMIT 1").fetchone()
            if has_any_account is None:
                raise HistoryNotFoundError(
                    "Import Riot match history before opening player details."
                )

            puuid_rows = connection.execute(
                """
                SELECT DISTINCT puuid
                FROM participants
                WHERE is_owner = 0
                  AND riot_id_key = ?
                  AND puuid IS NOT NULL
                  AND puuid != ''
                  AND puuid != 'BOT'
                """,
                (riot_id_key,),
            ).fetchall()
            matched_puuids = [str(row["puuid"]) for row in puuid_rows]

            match_filter = "other.riot_id_key = ?"
            params: list[Any] = [riot_id_key]
            if matched_puuids:
                placeholders = ",".join("?" for _ in matched_puuids)
                match_filter = f"(other.riot_id_key = ? OR other.puuid IN ({placeholders}))"
                params.extend(matched_puuids)

            own_cols = _participant_select_sql("own", "own_")
            other_cols = _participant_select_sql("other", "other_")
            rows = connection.execute(
                f"""
                SELECT
                    m.match_id, m.game_creation, m.game_duration, m.queue_id,
                    m.game_mode, m.game_version, m.is_remake,
                    {own_cols},
                    {other_cols}
                FROM matches AS m
                JOIN participants AS own
                    ON own.match_id = m.match_id AND own.is_owner = 1
                JOIN participants AS other
                    ON other.match_id = m.match_id
                   AND other.is_owner = 0
                   AND {match_filter}
                ORDER BY m.game_creation DESC
                """,
                params,
            ).fetchall()

            matches = []
            summary = {
                "games_with": 0,
                "wins_with": 0,
                "losses_with": 0,
                "games_against": 0,
                "wins_against": 0,
                "losses_against": 0,
            }
            seen_match_ids: set[str] = set()
            for row in rows:
                match_id = str(row["match_id"])
                if match_id in seen_match_ids:
                    continue
                seen_match_ids.add(match_id)

                relation = (
                    "with"
                    if _is_same_team(
                        int(row["own_team_id"]),
                        int(row["own_subteam_id"]),
                        int(row["other_team_id"]),
                        int(row["other_subteam_id"]),
                    )
                    else "against"
                )
                is_remake = bool(row["is_remake"])
                if not is_remake:
                    result_key = "wins" if row["own_win"] else "losses"
                    summary[f"games_{relation}"] += 1
                    summary[f"{result_key}_{relation}"] += 1

                matches.append(
                    {
                        "match_id": match_id,
                        "game_creation": row["game_creation"],
                        "game_duration": row["game_duration"],
                        "queue_id": row["queue_id"],
                        "game_mode": row["game_mode"],
                        "game_version": row["game_version"],
                        "relation": relation,
                        "win": bool(row["own_win"]),
                        "is_remake": is_remake,
                        "own": _participant_from_prefixed_row(row, "own_"),
                        "player": _participant_from_prefixed_row(row, "other_"),
                    }
                )
            return {"riot_id": riot_id.strip(), "summary": summary, "matches": matches}
    except HistoryDatabaseError:
        raise
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The Riot match-history database could not be read.") from error


def get_match_detail(match_id: str) -> dict[str, Any]:
    try:
        with database_connection() as connection:
            ensure_database_initialized(connection)
            row = connection.execute(
                "SELECT match_json FROM matches WHERE match_id = ?", (match_id,)
            ).fetchone()
            if row is None:
                raise HistoryNotFoundError("That match was not found in the local database.")
            payload = json.loads(row["match_json"])
            info = payload["info"]
            participants = info.get("participants", [])
            teams = info.get("teams", [])
            players = []
            for participant in participants:
                player = _participant_stats(participant)
                player["riot_id"] = player["riot_id"] or "Unknown player"
                player["team_position"] = str(participant.get("teamPosition") or "")
                player["role"] = str(participant.get("role") or "")
                player["wards_placed"] = int(participant.get("wardsPlaced") or 0)
                player["wards_killed"] = int(participant.get("wardsKilled") or 0)
                player["damage_to_champions"] = int(
                    participant.get("totalDamageDealtToChampions") or 0
                )
                del player["puuid"]
                del player["subteam_id"]
                players.append(player)
            return {
                "match_id": payload.get("metadata", {}).get("matchId", match_id),
                "game_creation": int(info.get("gameCreation") or 0),
                "game_duration": int(info.get("gameDuration") or 0),
                "game_mode": str(info.get("gameMode") or "UNKNOWN"),
                "queue_id": int(info.get("queueId") or 0),
                "game_version": str(info.get("gameVersion") or ""),
                "teams": teams,
                "players": players,
            }
    except HistoryDatabaseError:
        raise
    except (sqlite3.Error, json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        raise HistoryDatabaseError("The stored Riot match could not be read.") from error


def get_accounts_with_stats() -> dict[str, Any]:
    try:
        with database_connection() as connection:
            ensure_database_initialized(connection)
            total_matches = int(connection.execute("SELECT COUNT(*) FROM matches").fetchone()[0])
            rows = connection.execute(
                """
                SELECT
                    a.id,
                    a.riot_id,
                    a.routing_region,
                    a.import_complete,
                    a.unavailable_matches,
                    a.imported_at,
                    COUNT(DISTINCT p.match_id) AS match_count,
                    MIN(m.game_creation) AS oldest_match,
                    MAX(m.game_creation) AS newest_match
                FROM accounts AS a
                LEFT JOIN participants AS p
                    ON p.owner_account_id = a.id AND p.is_owner = 1
                LEFT JOIN matches AS m
                    ON m.match_id = p.match_id
                GROUP BY a.id
                ORDER BY a.id ASC
                """
            ).fetchall()
            accounts = [
                {
                    "id": int(row["id"]),
                    "riot_id": str(row["riot_id"]),
                    "routing_region": str(row["routing_region"]),
                    "import_complete": bool(row["import_complete"]),
                    "unavailable_matches": int(row["unavailable_matches"] or 0),
                    "imported_at": str(row["imported_at"]),
                    "match_count": int(row["match_count"] or 0),
                    "oldest_match": int(row["oldest_match"]) if row["oldest_match"] is not None else None,
                    "newest_match": int(row["newest_match"]) if row["newest_match"] is not None else None,
                }
                for row in rows
            ]
            return {"total_matches": total_matches, "accounts": accounts}
    except sqlite3.Error as error:
        raise HistoryDatabaseError("The stored accounts could not be read.") from error


def get_frequent_players(
    *,
    min_games: int = 5,
    search: str = "",
    relation: str = "all",
    sort_by: str = "total_games",
    sort_dir: str = "desc",
    limit: int = 200,
) -> dict[str, Any]:
    if min_games < 1:
        raise HistoryValidationError("min_games must be at least 1.")
    if relation not in {"all", "with", "against", "both"}:
        raise HistoryValidationError("relation must be one of: all, with, against, both.")
    valid_sorts = {
        "total_games",
        "games_with",
        "winrate_with",
        "games_against",
        "winrate_against",
        "last_played",
    }
    if sort_by not in valid_sorts:
        raise HistoryValidationError(f"Unsupported sort_by value: {sort_by}")
    if sort_dir not in {"asc", "desc"}:
        raise HistoryValidationError("sort_dir must be 'asc' or 'desc'.")
    bounded_limit = max(1, min(limit, 1000))
    search_key = search.strip().casefold()

    try:
        with database_connection() as connection:
            ensure_database_initialized(connection)
            total_matches = int(connection.execute("SELECT COUNT(*) FROM matches").fetchone()[0])
            own_keys = {
                str(r["riot_id_key"])
                for r in connection.execute("SELECT riot_id_key FROM accounts").fetchall()
                if r["riot_id_key"]
            }
            if total_matches == 0:
                return {
                    "total_matches": 0,
                    "total_players_matched": 0,
                    "min_games": min_games,
                    "players": [],
                }

            rows = connection.execute(
                """
                SELECT
                    m.match_id,
                    m.game_creation,
                    own.team_id AS own_team,
                    own.subteam_id AS own_subteam,
                    own.win AS own_win,
                    own.riot_id AS own_riot_id,
                    other.riot_id AS other_riot_id,
                    other.riot_id_key AS other_riot_id_key,
                    other.puuid AS other_puuid,
                    other.team_id AS other_team,
                    other.subteam_id AS other_subteam
                FROM matches AS m
                JOIN participants AS own
                    ON own.match_id = m.match_id AND own.is_owner = 1
                JOIN participants AS other
                    ON other.match_id = m.match_id AND other.is_owner = 0
                WHERE m.is_remake = 0
                  AND (
                      other.riot_id_key != ''
                      OR (other.puuid IS NOT NULL AND other.puuid != '' AND other.puuid != 'BOT')
                  )
                """
            ).fetchall()

            # Union-Find over identity tokens so Riot ID changes and key rotations merge cleanly.
            parent: dict[str, str] = {}

            def find(token: str) -> str:
                root = token
                while parent.get(root, root) != root:
                    root = parent[root]
                curr = token
                while parent.get(curr, curr) != root:
                    nxt = parent[curr]
                    parent[curr] = root
                    curr = nxt
                return root

            def union(a: str, b: str) -> None:
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[rb] = ra

            row_tokens: list[tuple[sqlite3.Row, str]] = []
            for row in rows:
                riot_key = str(row["other_riot_id_key"] or "")
                if riot_key and riot_key in own_keys:
                    continue
                puuid = row["other_puuid"]
                tokens: list[str] = []
                if riot_key:
                    tokens.append(f"id:{riot_key}")
                if _is_valid_player_puuid(puuid):
                    tokens.append(f"puuid:{puuid}")
                if not tokens:
                    continue
                for tok in tokens:
                    parent.setdefault(tok, tok)
                for tok in tokens[1:]:
                    union(tokens[0], tok)
                row_tokens.append((row, tokens[0]))

            grouped: dict[str, dict[str, Any]] = {}
            for row, tok in row_tokens:
                root = find(tok)
                entry = grouped.get(root)
                if entry is None:
                    entry = {
                        "latest_riot_id": "",
                        "latest_name_ts": -1,
                        "all_riot_ids": set(),
                        "seen_matches": set(),
                        "games_with": 0,
                        "wins_with": 0,
                        "losses_with": 0,
                        "games_against": 0,
                        "wins_against": 0,
                        "losses_against": 0,
                        "last_played": 0,
                        "own_accounts": set(),
                    }
                    grouped[root] = entry

                creation = int(row["game_creation"] or 0)
                other_riot_id = str(row["other_riot_id"] or "").strip()
                if other_riot_id:
                    entry["all_riot_ids"].add(other_riot_id)
                    if creation >= entry["latest_name_ts"]:
                        entry["latest_name_ts"] = creation
                        entry["latest_riot_id"] = other_riot_id

                match_id = str(row["match_id"])
                if match_id in entry["seen_matches"]:
                    continue
                entry["seen_matches"].add(match_id)

                if creation > entry["last_played"]:
                    entry["last_played"] = creation

                own_riot_id = str(row["own_riot_id"] or "").strip()
                if own_riot_id:
                    entry["own_accounts"].add(own_riot_id)

                rel = (
                    "with"
                    if _is_same_team(
                        int(row["own_team"]),
                        int(row["own_subteam"]),
                        int(row["other_team"]),
                        int(row["other_subteam"]),
                    )
                    else "against"
                )
                entry[f"games_{rel}"] += 1
                entry[f"{'wins' if row['own_win'] else 'losses'}_{rel}"] += 1

            players: list[dict[str, Any]] = []
            for entry in grouped.values():
                display_id = entry["latest_riot_id"]
                if not display_id:
                    continue
                total_games = entry["games_with"] + entry["games_against"]
                if relation == "with" and entry["games_with"] < min_games:
                    continue
                if relation == "against" and entry["games_against"] < min_games:
                    continue
                if relation == "both" and not (
                    entry["games_with"] > 0 and entry["games_against"] > 0 and total_games >= min_games
                ):
                    continue
                if relation == "all" and total_games < min_games:
                    continue

                previous_ids = sorted(
                    name for name in entry["all_riot_ids"] if name.casefold() != display_id.casefold()
                )
                if search_key:
                    haystack = [display_id.casefold(), *(n.casefold() for n in previous_ids)]
                    if not any(search_key in item for item in haystack):
                        continue

                players.append(
                    {
                        "riot_id": display_id,
                        "previous_riot_ids": previous_ids,
                        "total_games": total_games,
                        "games_with": entry["games_with"],
                        "wins_with": entry["wins_with"],
                        "losses_with": entry["losses_with"],
                        "games_against": entry["games_against"],
                        "wins_against": entry["wins_against"],
                        "losses_against": entry["losses_against"],
                        "last_played": entry["last_played"],
                        "own_accounts": sorted(entry["own_accounts"]),
                    }
                )

            reverse = sort_dir == "desc"

            def sort_key(item: dict[str, Any]) -> tuple[float, int, int]:
                if sort_by == "winrate_with":
                    primary = (
                        item["wins_with"] / item["games_with"]
                        if item["games_with"] > 0
                        else (-1.0 if reverse else 2.0)
                    )
                elif sort_by == "winrate_against":
                    primary = (
                        item["wins_against"] / item["games_against"]
                        if item["games_against"] > 0
                        else (-1.0 if reverse else 2.0)
                    )
                else:
                    primary = float(item[sort_by])
                return (primary, item["total_games"], item["last_played"])

            players.sort(key=sort_key, reverse=reverse)
            return {
                "total_matches": total_matches,
                "total_players_matched": len(players),
                "min_games": min_games,
                "players": players[:bounded_limit],
            }
    except HistoryDatabaseError:
        raise
    except sqlite3.Error as error:
        raise HistoryDatabaseError("Frequent player stats could not be computed.") from error
