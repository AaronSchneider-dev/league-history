export type RoutingRegion = "americas" | "asia" | "europe" | "sea";

export interface PlayerHistory {
  games_against: number | null;
  wins_against: number | null;
  losses_against: number | null;
  games_with: number | null;
  wins_with: number | null;
  losses_with: number | null;
}

export interface CurrentPlayer {
  riot_id: string;
  champion: string | null;
  team: "ally" | "enemy";
  is_self: boolean;
  history: PlayerHistory;
}

export interface CurrentGame {
  status: "client_offline" | "not_in_game" | "loading" | "in_game";
  message: string | null;
  own_riot_id: string | null;
  game_mode: string | null;
  players: CurrentPlayer[];
  history_available: boolean;
  history_complete: boolean;
  matches_scanned: number;
  imported_accounts?: string[];
}

export interface PlayerMatch {
  match_id: string;
  game_creation: number;
  game_duration: number;
  queue_id: number;
  game_mode: string;
  game_version: string;
  relation: "with" | "against";
  win: boolean;
  is_remake?: boolean;
  own: MatchParticipant;
  player: MatchParticipant;
}

export interface PlayerHistoryDetails {
  riot_id: string;
  summary: {
    games_with: number;
    wins_with: number;
    losses_with: number;
    games_against: number;
    wins_against: number;
    losses_against: number;
  };
  matches: PlayerMatch[];
}

export interface MatchParticipant {
  riot_id: string;
  champion_id: number;
  champion_name: string;
  team_id: number;
  win: boolean;
  kills: number;
  deaths: number;
  assists: number;
  kill_participation?: number;
  champ_level: number;
  gold_earned: number;
  minions_killed: number;
  summoner1_id: number;
  summoner2_id: number;
  runes?: number[];
  items: number[];
  team_position?: string;
  role?: string;
  wards_placed?: number;
  wards_killed?: number;
  damage_to_champions?: number;
}

export interface MatchDetail {
  match_id: string;
  game_creation: number;
  game_duration: number;
  game_mode: string;
  queue_id: number;
  game_version: string;
  teams: Array<{
    teamId: number;
    win: boolean;
    objectives?: Record<string, { first: boolean; kills: number }>;
  }>;
  players: MatchParticipant[];
}

export interface FrequentPlayer {
  riot_id: string;
  previous_riot_ids: string[];
  total_games: number;
  games_with: number;
  wins_with: number;
  losses_with: number;
  games_against: number;
  wins_against: number;
  losses_against: number;
  last_played: number;
  own_accounts: string[];
}

export interface FrequentPlayersResponse {
  total_matches: number;
  total_players_matched: number;
  min_games: number;
  players: FrequentPlayer[];
}

export type FrequentSortBy =
  | "total_games"
  | "games_with"
  | "winrate_with"
  | "games_against"
  | "winrate_against"
  | "last_played";

export interface FrequentPlayersQuery {
  min_games?: number;
  search?: string;
  relation?: "all" | "with" | "against" | "both";
  sort_by?: FrequentSortBy;
  sort_dir?: "asc" | "desc";
  limit?: number;
}

export interface StoredAccount {
  id: number;
  riot_id: string;
  routing_region: RoutingRegion;
  import_complete: boolean;
  unavailable_matches: number;
  imported_at: string;
  match_count: number;
  oldest_match: number | null;
  newest_match: number | null;
}

export interface AccountsResponse {
  total_matches: number;
  accounts: StoredAccount[];
}

export interface ImportJobStatus {
  status: "idle" | "running" | "completed" | "stopped" | "failed";
  mode: "all_accounts" | "single_account" | null;
  current_account: string | null;
  account_index: number;
  accounts_total: number;
  imported_this_run: number;
  unavailable_this_run: number;
  total_stored: number;
  message: string | null;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
  recent_events: string[];
}

export interface ImportStartPayload {
  api_key: string;
  riot_id?: string;
  region?: RoutingRegion;
  full?: boolean;
  years?: number;
}

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? "";

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${apiBaseUrl}${path}`, init);
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const body = (await response.json()) as { detail?: string };
      detail = body.detail ?? detail;
    } catch {
      // Keep the HTTP status message when the server response is not JSON.
    }
    throw new Error(detail);
  }
  return (await response.json()) as T;
}

export const getCurrentGame = (signal?: AbortSignal): Promise<CurrentGame> =>
  requestJson<CurrentGame>("/api/current-game", { signal });

export const getPlayerHistory = (
  riotId: string,
  signal?: AbortSignal,
): Promise<PlayerHistoryDetails> =>
  requestJson<PlayerHistoryDetails>(`/api/history/players/${encodeURIComponent(riotId)}`, {
    signal,
  });

export const getMatchDetail = (matchId: string, signal?: AbortSignal): Promise<MatchDetail> =>
  requestJson<MatchDetail>(`/api/history/matches/${encodeURIComponent(matchId)}`, { signal });

export const getFrequentPlayers = (
  query: FrequentPlayersQuery,
  signal?: AbortSignal,
): Promise<FrequentPlayersResponse> => {
  const params = new URLSearchParams();
  if (query.min_games !== undefined) params.set("min_games", String(query.min_games));
  if (query.search) params.set("search", query.search);
  if (query.relation) params.set("relation", query.relation);
  if (query.sort_by) params.set("sort_by", query.sort_by);
  if (query.sort_dir) params.set("sort_dir", query.sort_dir);
  if (query.limit !== undefined) params.set("limit", String(query.limit));
  return requestJson<FrequentPlayersResponse>(`/api/history/frequent-players?${params.toString()}`, {
    signal,
  });
};

export const getAccounts = (signal?: AbortSignal): Promise<AccountsResponse> =>
  requestJson<AccountsResponse>("/api/accounts", { signal });

export const getImportStatus = (signal?: AbortSignal): Promise<ImportJobStatus> =>
  requestJson<ImportJobStatus>("/api/import/status", { signal });

export const startImport = (payload: ImportStartPayload): Promise<ImportJobStatus> =>
  requestJson<ImportJobStatus>("/api/import/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });

export const stopImport = (): Promise<ImportJobStatus> =>
  requestJson<ImportJobStatus>("/api/import/stop", { method: "POST" });
