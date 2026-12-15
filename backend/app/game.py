import asyncio
from typing import Any
from urllib.parse import quote

from app.history import HistoryDatabaseError, HistorySummary, get_roster_history
from app.lcu import LCUUnavailableError, request_lcu, request_live_client

GAME_PHASES_WITH_ROSTER = {"GameStart", "InProgress"}

_champion_names_cache: dict[int, str] | None = None


def _riot_id(player: dict[str, Any]) -> str:
    direct_id = player.get("riotId")
    if isinstance(direct_id, str) and direct_id.strip():
        return direct_id.strip()

    game_name = player.get("riotIdGameName") or player.get("gameName")
    tag_line = player.get("riotIdTagLine") or player.get("riotIdTagline") or player.get("tagLine")
    if isinstance(game_name, str) and isinstance(tag_line, str):
        clean_name = game_name.strip()
        clean_tag = tag_line.strip()
        if clean_name and clean_tag:
            return f"{clean_name}#{clean_tag}"

    summoner_name = player.get("summonerName") or player.get("displayName")
    return summoner_name.strip() if isinstance(summoner_name, str) and summoner_name.strip() else "Unknown player"


def _exact_riot_id(player: dict[str, Any]) -> str | None:
    riot_id = _riot_id(player)
    return riot_id.casefold() if "#" in riot_id else None


def _game_name(player: dict[str, Any]) -> str | None:
    game_name = player.get("riotIdGameName") or player.get("gameName")
    if isinstance(game_name, str) and game_name.strip():
        return game_name.strip().casefold()
    riot_id = _riot_id(player)
    return riot_id.partition("#")[0].strip().casefold() if riot_id != "Unknown player" else None


def _is_local_player(
    player: dict[str, Any],
    summoner: dict[str, Any],
    active_player: dict[str, Any],
    unique_game_names: set[str],
) -> bool:
    own_puuid = summoner.get("puuid")
    player_puuid = player.get("puuid")
    if isinstance(own_puuid, str) and own_puuid and isinstance(player_puuid, str) and player_puuid:
        return player_puuid == own_puuid

    player_id = _exact_riot_id(player)
    player_name = _game_name(player)
    own_ids = {_exact_riot_id(identity) for identity in (summoner, active_player)}
    own_ids.discard(None)
    if player_id and own_ids:
        return player_id in own_ids

    for own_identity in (summoner, active_player):
        own_name = _game_name(own_identity)
        if player_name and player_name == own_name and player_name in unique_game_names:
            return True
    return False


def _team(value: Any) -> str | None:
    if isinstance(value, int):
        if value in {1, 100}:
            return "blue"
        if value in {2, 200}:
            return "red"
        return f"team_{value}"
    if not isinstance(value, str):
        return None
    normalized = value.upper()
    if normalized in {"ORDER", "BLUE"}:
        return "blue"
    if normalized in {"CHAOS", "RED"}:
        return "red"
    return normalized.lower() if normalized else None


def _loading_response(message: str) -> dict[str, Any]:
    return {
        "status": "loading",
        "message": message,
        "players": [],
        "history_available": False,
        "history_complete": False,
        "matches_scanned": 0,
        "imported_accounts": [],
    }


def _empty_history_dict() -> dict[str, None]:
    return {
        "games_against": None,
        "wins_against": None,
        "losses_against": None,
        "games_with": None,
        "wins_with": None,
        "losses_with": None,
    }


async def _champion_names() -> dict[int, str]:
    global _champion_names_cache
    if _champion_names_cache is not None:
        return _champion_names_cache
    try:
        summary = await request_lcu("/lol-game-data/assets/v1/champion-summary.json")
    except LCUUnavailableError:
        return {}
    if not isinstance(summary, list):
        return {}
    mapping: dict[int, str] = {}
    for entry in summary:
        if not isinstance(entry, dict):
            continue
        champ_id = entry.get("id")
        name = entry.get("name")
        if isinstance(champ_id, int) and champ_id > 0 and isinstance(name, str) and name:
            mapping[champ_id] = name
    if mapping:
        _champion_names_cache = mapping
    return mapping


async def _resolve_lcu_riot_id(player: dict[str, Any]) -> str:
    direct = _riot_id(player)
    if "#" in direct:
        return direct
    puuid = player.get("puuid")
    if isinstance(puuid, str) and puuid and puuid != "00000000-0000-0000-0000-000000000000":
        try:
            profile = await request_lcu(f"/lol-summoner/v2/summoners/puuid/{quote(puuid, safe='')}")
            if isinstance(profile, dict):
                resolved = _riot_id(profile)
                if "#" in resolved or (resolved != "Unknown player" and direct == "Unknown player"):
                    return resolved
        except LCUUnavailableError:
            pass
    return direct


def _parse_live_client_roster(
    game_data: dict[str, Any],
    summoner: dict[str, Any],
) -> tuple[list[dict[str, Any]], str | None] | None:
    raw_players = game_data.get("allPlayers")
    if not isinstance(raw_players, list):
        return None

    active_player = game_data.get("activePlayer")
    active_player = active_player if isinstance(active_player, dict) else {}
    valid_players = [
        player
        for player in raw_players
        if isinstance(player, dict) and _team(player.get("team")) is not None
    ]
    if not valid_players:
        return None

    game_names = [_game_name(player) for player in valid_players]
    unique_game_names = {
        name for name in game_names if name and game_names.count(name) == 1
    }
    own_team = None
    players: list[dict[str, Any]] = []

    for raw_player in valid_players:
        team = _team(raw_player.get("team"))
        is_self = _is_local_player(raw_player, summoner, active_player, unique_game_names)
        if is_self:
            own_team = team
        champion = raw_player.get("championName")
        players.append(
            {
                "riot_id": _riot_id(raw_player),
                "champion": champion if isinstance(champion, str) and champion else None,
                "team": team,
                "is_self": is_self,
            }
        )

    if own_team is None:
        return None

    for player in players:
        player["team"] = "ally" if player["team"] == own_team else "enemy"

    game_info = game_data.get("gameData")
    game_mode = game_info.get("gameMode") if isinstance(game_info, dict) else None
    return players, game_mode if isinstance(game_mode, str) else None


async def _read_lcu_session_roster(
    summoner: dict[str, Any],
) -> tuple[list[dict[str, Any]], str | None] | None:
    try:
        session = await request_lcu("/lol-gameflow/v1/session")
    except LCUUnavailableError:
        return None
    if not isinstance(session, dict):
        return None

    game_data = session.get("gameData")
    if not isinstance(game_data, dict):
        return None

    team_one = [p for p in (game_data.get("teamOne") or []) if isinstance(p, dict)]
    team_two = [p for p in (game_data.get("teamTwo") or []) if isinstance(p, dict)]
    if not team_one and not team_two:
        return None

    tagged_players: list[tuple[dict[str, Any], str]] = [
        *((player, "blue") for player in team_one),
        *((player, "red") for player in team_two),
    ]
    single_bucket = bool(team_one and not team_two)

    needs_champions = any(
        (not isinstance(player.get("championName"), str) or not player.get("championName"))
        and isinstance(player.get("championId"), int)
        for player, _ in tagged_players
    )
    if needs_champions:
        resolved_ids, champion_map = await asyncio.gather(
            asyncio.gather(*(_resolve_lcu_riot_id(player) for player, _ in tagged_players)),
            _champion_names(),
        )
    else:
        resolved_ids = await asyncio.gather(
            *(_resolve_lcu_riot_id(player) for player, _ in tagged_players)
        )
        champion_map = {}

    game_names = [_game_name({"riotId": rid, **player}) for (player, _), rid in zip(tagged_players, resolved_ids)]
    unique_game_names = {
        name for name in game_names if name and game_names.count(name) == 1
    }

    own_group: Any = None
    players: list[dict[str, Any]] = []
    for (raw_player, side), riot_id in zip(tagged_players, resolved_ids):
        candidate = {**raw_player, "riotId": riot_id}
        is_self = _is_local_player(candidate, summoner, {}, unique_game_names)
        if single_bucket:
            subteam = raw_player.get("playerSubteamId") or raw_player.get("subteamId")
            group: Any = subteam if isinstance(subteam, int) and subteam > 0 else raw_player.get("puuid") or riot_id
        else:
            group = side
        if is_self:
            own_group = group

        champ_name = raw_player.get("championName")
        if not isinstance(champ_name, str) or not champ_name:
            champ_id = raw_player.get("championId")
            champ_name = champion_map.get(champ_id) if isinstance(champ_id, int) else None

        players.append(
            {
                "riot_id": riot_id,
                "champion": champ_name,
                "team": group,
                "is_self": is_self,
            }
        )

    if own_group is None:
        return None

    for player in players:
        player["team"] = "ally" if player["team"] == own_group else "enemy"

    queue = game_data.get("queue")
    game_mode = (
        queue.get("gameMode")
        if isinstance(queue, dict) and isinstance(queue.get("gameMode"), str)
        else game_data.get("gameMode")
    )
    return players, game_mode if isinstance(game_mode, str) else None


async def _attach_history(
    status: str,
    players: list[dict[str, Any]],
    game_mode: str | None,
    summoner: dict[str, Any],
) -> dict[str, Any]:
    own_riot_id = _riot_id(summoner)
    try:
        history: HistorySummary = await asyncio.to_thread(get_roster_history, players, summoner)
    except HistoryDatabaseError as error:
        return {
            "status": status,
            "message": str(error),
            "own_riot_id": own_riot_id,
            "game_mode": game_mode,
            "players": [{**player, "history": _empty_history_dict()} for player in players],
            "history_available": False,
            "history_complete": False,
            "matches_scanned": 0,
            "imported_accounts": [],
        }

    for player, stats in zip(players, history.stats):
        player["history"] = stats

    return {
        "status": status,
        "message": history.message,
        "own_riot_id": own_riot_id,
        "game_mode": game_mode,
        "players": players,
        "history_available": history.available,
        "history_complete": history.complete,
        "matches_scanned": history.matches_scanned,
        "imported_accounts": history.accounts,
    }


async def read_current_game() -> dict[str, Any]:
    try:
        phase = await request_lcu("/lol-gameflow/v1/gameflow-phase")
    except LCUUnavailableError as error:
        return {
            "status": "client_offline",
            "message": str(error),
            "players": [],
        }

    if phase not in GAME_PHASES_WITH_ROSTER:
        return {
            "status": "not_in_game",
            "message": "No loading screen or live game is active in your League client.",
            "players": [],
        }

    try:
        summoner = await request_lcu("/lol-summoner/v1/current-summoner")
    except LCUUnavailableError as error:
        return _loading_response(f"Waiting for local League account data: {error}")

    if not isinstance(summoner, dict):
        return _loading_response("Waiting for the local game client to provide account data.")

    # During InProgress, prefer Live Client Data (port 2999) when it is up.
    if phase == "InProgress":
        try:
            game_data = await request_live_client("/liveclientdata/allgamedata")
        except LCUUnavailableError:
            game_data = None

        if isinstance(game_data, dict):
            parsed = _parse_live_client_roster(game_data, summoner)
            if parsed is not None:
                players, game_mode = parsed
                return await _attach_history("in_game", players, game_mode, summoner)

    # During GameStart (loading screen) or before port 2999 opens, read the LCU gameflow session.
    lcu_roster = await _read_lcu_session_roster(summoner)
    if lcu_roster is not None:
        players, game_mode = lcu_roster
        return await _attach_history("loading", players, game_mode, summoner)

    return _loading_response("Loading screen detected; waiting for player data.")
