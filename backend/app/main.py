from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app.game import read_current_game
from app.history import (
    HistoryDatabaseError,
    HistoryNotFoundError,
    HistoryValidationError,
    database_connection,
    get_accounts_with_stats,
    get_frequent_players,
    get_match_detail,
    get_player_history,
    initialize_database,
)
from app.import_jobs import ImportConflictError, import_job_manager
from app.lcu import close_client
from app.riot_import import RiotApiError


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    try:
        with database_connection() as connection:
            initialize_database(connection)
    except HistoryDatabaseError:
        pass
    try:
        yield
    finally:
        await close_client()


app = FastAPI(title="League History API", version="0.5.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


class HealthResponse(BaseModel):
    status: Literal["ok"]


class PlayerHistory(BaseModel):
    games_against: int | None = None
    wins_against: int | None = None
    losses_against: int | None = None
    games_with: int | None = None
    wins_with: int | None = None
    losses_with: int | None = None


class CurrentPlayer(BaseModel):
    riot_id: str
    champion: str | None
    team: Literal["ally", "enemy"]
    is_self: bool
    history: PlayerHistory


class CurrentGameResponse(BaseModel):
    status: Literal["client_offline", "not_in_game", "loading", "in_game"]
    message: str | None = None
    own_riot_id: str | None = None
    game_mode: str | None = None
    players: list[CurrentPlayer] = Field(default_factory=list)
    history_available: bool = False
    history_complete: bool = False
    matches_scanned: int = 0
    imported_accounts: list[str] = Field(default_factory=list)


class MatchParticipantResponse(BaseModel):
    riot_id: str
    champion_id: int
    champion_name: str
    team_id: int
    win: bool
    kills: int
    deaths: int
    assists: int
    kill_participation: float = 0.0
    champ_level: int
    gold_earned: int
    minions_killed: int
    summoner1_id: int
    summoner2_id: int
    runes: list[int] = Field(default_factory=list)
    items: list[int] = Field(default_factory=list)
    team_position: str | None = None
    role: str | None = None
    wards_placed: int | None = None
    wards_killed: int | None = None
    damage_to_champions: int | None = None


class PlayerRelationshipSummary(BaseModel):
    games_with: int = 0
    wins_with: int = 0
    losses_with: int = 0
    games_against: int = 0
    wins_against: int = 0
    losses_against: int = 0


class PlayerMatchResponse(BaseModel):
    match_id: str
    game_creation: int
    game_duration: int
    queue_id: int
    game_mode: str
    game_version: str
    relation: Literal["with", "against"]
    win: bool
    is_remake: bool = False
    own: MatchParticipantResponse
    player: MatchParticipantResponse


class PlayerHistoryDetailsResponse(BaseModel):
    riot_id: str
    summary: PlayerRelationshipSummary
    matches: list[PlayerMatchResponse] = Field(default_factory=list)


class MatchDetailResponse(BaseModel):
    match_id: str
    game_creation: int
    game_duration: int
    game_mode: str
    queue_id: int
    game_version: str
    teams: list[dict[str, Any]] = Field(default_factory=list)
    players: list[MatchParticipantResponse] = Field(default_factory=list)


class FrequentPlayerResponse(BaseModel):
    riot_id: str
    previous_riot_ids: list[str] = Field(default_factory=list)
    total_games: int
    games_with: int
    wins_with: int
    losses_with: int
    games_against: int
    wins_against: int
    losses_against: int
    last_played: int
    own_accounts: list[str] = Field(default_factory=list)


class FrequentPlayersResponse(BaseModel):
    total_matches: int
    total_players_matched: int
    min_games: int
    players: list[FrequentPlayerResponse] = Field(default_factory=list)


class StoredAccountResponse(BaseModel):
    id: int
    riot_id: str
    routing_region: str
    import_complete: bool
    unavailable_matches: int
    imported_at: str
    match_count: int
    oldest_match: int | None = None
    newest_match: int | None = None


class AccountsResponse(BaseModel):
    total_matches: int
    accounts: list[StoredAccountResponse] = Field(default_factory=list)


class ImportStartRequest(BaseModel):
    api_key: str
    riot_id: str | None = None
    region: Literal["americas", "asia", "europe", "sea"] | None = None
    full: bool = False
    years: int = Field(default=5, ge=1, le=10)


class ImportJobStatusResponse(BaseModel):
    status: Literal["idle", "running", "completed", "stopped", "failed"]
    mode: Literal["all_accounts", "single_account"] | None = None
    current_account: str | None = None
    account_index: int = 0
    accounts_total: int = 0
    imported_this_run: int = 0
    unavailable_this_run: int = 0
    total_stored: int = 0
    message: str | None = None
    error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    recent_events: list[str] = Field(default_factory=list)


@app.get("/api/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(status="ok")


@app.get("/api/current-game", response_model=CurrentGameResponse)
async def current_game() -> CurrentGameResponse:
    return CurrentGameResponse.model_validate(await read_current_game())


@app.get("/api/accounts", response_model=AccountsResponse)
def list_accounts() -> AccountsResponse:
    try:
        return AccountsResponse.model_validate(get_accounts_with_stats())
    except HistoryDatabaseError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/history/frequent-players", response_model=FrequentPlayersResponse)
def frequent_players(
    min_games: int = Query(default=5, ge=1, le=1000),
    search: str = Query(default=""),
    relation: Literal["all", "with", "against", "both"] = Query(default="all"),
    sort_by: Literal[
        "total_games",
        "games_with",
        "winrate_with",
        "games_against",
        "winrate_against",
        "last_played",
    ] = Query(default="total_games"),
    sort_dir: Literal["asc", "desc"] = Query(default="desc"),
    limit: int = Query(default=200, ge=1, le=1000),
) -> FrequentPlayersResponse:
    try:
        return FrequentPlayersResponse.model_validate(
            get_frequent_players(
                min_games=min_games,
                search=search,
                relation=relation,
                sort_by=sort_by,
                sort_dir=sort_dir,
                limit=limit,
            )
        )
    except HistoryValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except HistoryDatabaseError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/history/players/{riot_id}", response_model=PlayerHistoryDetailsResponse)
def player_history(riot_id: str) -> PlayerHistoryDetailsResponse:
    try:
        return PlayerHistoryDetailsResponse.model_validate(get_player_history(riot_id))
    except HistoryValidationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except HistoryNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except HistoryDatabaseError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/history/matches/{match_id}", response_model=MatchDetailResponse)
def match_detail(match_id: str) -> MatchDetailResponse:
    try:
        return MatchDetailResponse.model_validate(get_match_detail(match_id))
    except HistoryNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except HistoryDatabaseError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.get("/api/import/status", response_model=ImportJobStatusResponse)
def import_status() -> ImportJobStatusResponse:
    return ImportJobStatusResponse.model_validate(import_job_manager.get_status())


@app.post("/api/import/start", response_model=ImportJobStatusResponse)
def start_import(request: ImportStartRequest) -> ImportJobStatusResponse:
    try:
        status = import_job_manager.start_job(
            api_key=request.api_key,
            riot_id=request.riot_id,
            region=request.region,
            full=request.full,
            years=request.years,
        )
        return ImportJobStatusResponse.model_validate(status)
    except ImportConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except RiotApiError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except HistoryDatabaseError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.post("/api/import/stop", response_model=ImportJobStatusResponse)
def stop_import() -> ImportJobStatusResponse:
    return ImportJobStatusResponse.model_validate(import_job_manager.stop())
