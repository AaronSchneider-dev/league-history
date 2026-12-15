import "./style.css";
import {
  getCurrentGame,
  getImportStatus,
  getMatchDetail,
  getPlayerHistory,
  type CurrentGame,
  type CurrentPlayer,
  type MatchDetail,
  type MatchParticipant,
  type PlayerHistoryDetails,
  type PlayerMatch,
} from "./api";
import {
  appendChampionIcon,
  appendItemIcons,
  appendRuneIcons,
  appendSpellIcons,
} from "./ddragon";
import { buildEmptyState, isAbortError, makeButton, makeElement } from "./dom";
import { formatDate, formatDuration, kda, killParticipation, queueName } from "./format";
import { AccountsView } from "./views/accounts";
import { FrequentPlayersView } from "./views/players";

const AUTO_WATCH_INTERVAL_MS = 4000;

type PageId = "live" | "players" | "accounts";
type DetailSubView = "none" | "player" | "match";
type PlayerRelationFilter = "all" | "with" | "against";

const app = document.querySelector<HTMLDivElement>("#app");
if (!app) {
  throw new Error("App root element is missing.");
}

app.innerHTML = `
  <main class="shell">
    <header class="topbar">
      <a class="brand" href="#live" aria-label="League History home">
        <span class="brand-mark">LH</span>
        <span>LEAGUE <b>HISTORY</b></span>
      </a>
      <nav class="topnav" aria-label="Primary pages">
        <a class="nav-tab" data-page="live" href="#live">LIVE MATCH</a>
        <a class="nav-tab" data-page="players" href="#players">FREQUENT PLAYERS</a>
        <a class="nav-tab" data-page="accounts" href="#accounts">
          <span>ACCOUNTS &amp; SYNC</span>
          <span class="nav-sync-dot" id="nav-sync-dot" hidden aria-label="Import running"></span>
        </a>
      </nav>
    </header>

    <section class="intro">
      <div class="eyebrow" id="page-eyebrow"><span></span> YOUR MATCH HISTORY</div>
      <h1 id="page-title">Remember who’s on the <em>rift.</em></h1>
      <p id="page-subtitle">Spot familiar teammates and opponents during the loading screen or in game, then inspect every match together.</p>
    </section>

    <div id="page-root"></div>

    <footer>
      <span>RIOT MATCH-V5 · LOCAL SQLITE DATABASE</span>
      <span>LOCAL HISTORY TOOL</span>
    </footer>
  </main>
`;

const pageEyebrow = document.querySelector<HTMLDivElement>("#page-eyebrow")!;
const pageTitle = document.querySelector<HTMLHeadingElement>("#page-title")!;
const pageSubtitle = document.querySelector<HTMLParagraphElement>("#page-subtitle")!;
const pageRoot = document.querySelector<HTMLDivElement>("#page-root")!;
const navSyncDot = document.querySelector<HTMLSpanElement>("#nav-sync-dot")!;
const navTabs = [...document.querySelectorAll<HTMLAnchorElement>(".nav-tab")];

let activePage: PageId = "live";
let detailMode: DetailSubView = "none";
let detailReturnPage: PageId = "live";

let currentGame: CurrentGame | null = null;
let selectedPlayer: PlayerHistoryDetails | null = null;
let playerRelationFilter: PlayerRelationFilter = "all";
let activeController: AbortController | null = null;
let requestSequence = 0;

let autoWatchEnabled = false;
let autoWatchTimer: number | null = null;
let pollInFlight = false;

// Live page DOM refs (set when Live Match page is mounted)
let checkButton: HTMLButtonElement | null = null;
let watchButton: HTMLButtonElement | null = null;
let resultHeading: HTMLHeadingElement | null = null;
let resultState: HTMLSpanElement | null = null;
let resultContent: HTMLDivElement | null = null;

// Sub-page instances
const playersView = new FrequentPlayersView(pageRoot, {
  onOpenPlayer: (riotId) => {
    detailReturnPage = "players";
    void openPlayer(riotId);
  },
});

const accountsView = new AccountsView(pageRoot, {
  onImportStateChange: (running) => {
    navSyncDot.hidden = !running;
  },
});

function beginRequest(): { id: number; signal: AbortSignal } {
  activeController?.abort();
  activeController = new AbortController();
  requestSequence += 1;
  return { id: requestSequence, signal: activeController.signal };
}

function setIntro(eyebrow: string, titleHtml: string, subtitle: string): void {
  pageEyebrow.replaceChildren(document.createElement("span"), document.createTextNode(` ${eyebrow}`));
  pageTitle.innerHTML = titleHtml;
  pageSubtitle.textContent = subtitle;
}

function makeRosterStat(label: string, value: string): HTMLElement {
  const stat = makeElement("span", "roster-stat");
  stat.append(
    makeElement("span", "roster-stat-label", label),
    makeElement("strong", "roster-stat-value", value),
  );
  return stat;
}

function totalEncounters(player: CurrentPlayer): number {
  return (player.history.games_with ?? 0) + (player.history.games_against ?? 0);
}

function formatRecord(wins: number | null, losses: number | null, games: number | null): string {
  if (games === null || wins === null || losses === null) return "—";
  if (games === 0) return "0 games";
  return `${wins}W - ${losses}L`;
}

function renderMessageInto(
  target: HTMLElement,
  title: string,
  message: string,
  error = false,
  backButton?: HTMLButtonElement,
): void {
  const empty = buildEmptyState(title, message, error);
  if (backButton) target.replaceChildren(backButton, empty);
  else target.replaceChildren(empty);
}

// ---------- Live Match Page ----------

function mountLivePage(): void {
  detailMode = "none";
  setIntro(
    "YOUR MATCH HISTORY",
    "Remember who’s on the <em>rift.</em>",
    "Spot familiar teammates and opponents during the loading screen or in game, then inspect every match together.",
  );

  const searchPanel = makeElement("section", "search-panel");
  const searchHeading = makeElement("div", "search-heading");
  const searchLeft = makeElement("div", "");
  searchLeft.append(
    makeElement("div", "eyebrow", "CURRENT MATCH"),
    makeElement("h2", "", "Check your match history"),
  );
  searchHeading.append(searchLeft, makeElement("span", "search-index", "LOCAL CLIENT · RIOT MATCH DATABASE"));

  const searchForm = makeElement("div", "search-form");
  checkButton = makeElement("button", "primary-button");
  checkButton.type = "button";
  checkButton.append(
    makeElement("span", "", "GET CURRENT MATCH"),
    makeElement("span", "", "→"),
  );
  checkButton.addEventListener("click", () => void checkCurrentMatch(false));

  watchButton = makeElement("button", `watch-toggle${autoWatchEnabled ? " is-active" : ""}`);
  watchButton.type = "button";
  watchButton.setAttribute("aria-pressed", String(autoWatchEnabled));
  watchButton.append(
    makeElement("span", "watch-dot"),
    makeElement("span", "", autoWatchEnabled ? "AUTO-WATCH: ON" : "AUTO-WATCH: OFF"),
  );
  watchButton.addEventListener("click", () => setAutoWatch(!autoWatchEnabled));

  searchForm.append(checkButton, watchButton);
  searchPanel.append(
    searchHeading,
    searchForm,
    makeElement(
      "p",
      "search-hint",
      "Your local League client supplies the loading-screen and live roster with no Riot API key needed. History is searched across all your imported accounts.",
    ),
  );

  const resultPanel = makeElement("section", "result-panel");
  resultPanel.setAttribute("aria-live", "polite");
  const panelHeading = makeElement("div", "panel-heading");
  const panelLeft = makeElement("div", "");
  resultHeading = makeElement("h2", "", "Ready when you are");
  panelLeft.append(makeElement("div", "eyebrow", "MATCHUP HISTORY"), resultHeading);
  resultState = makeElement("span", "result-state", "AWAITING CHECK");
  panelHeading.append(panelLeft, resultState);

  resultContent = makeElement("div", "result-content");
  resultPanel.append(panelHeading, resultContent);

  pageRoot.replaceChildren(searchPanel, resultPanel);

  if (currentGame) {
    renderGame(currentGame);
  } else {
    renderMessageInto(
      resultContent,
      "Get into a game, then check your match",
      "Turn on Auto-Watch or click Get Current Match when your loading screen starts.",
    );
  }
}

function unmountLivePage(): void {
  checkButton = null;
  watchButton = null;
  resultHeading = null;
  resultState = null;
  resultContent = null;
}

function renderRoster(players: CurrentPlayer[], historyAvailable: boolean): HTMLElement {
  const grid = makeElement("div", "team-grid");
  for (const [team, title] of [
    ["ally", "YOUR TEAM"],
    ["enemy", "OPPONENTS"],
  ] as const) {
    const members = players.filter((player) => player.team === team);
    const column = makeElement("section", `team-column team-${team}`);
    const heading = makeElement("h3", "team-title", title);
    heading.append(makeElement("span", "team-count", String(members.length)));
    column.append(heading);

    if (members.length) {
      for (const player of members) {
        const seenBefore = historyAvailable && !player.is_self && totalEncounters(player) > 0;
        const clickable = !player.is_self && historyAvailable;
        const row = makeElement(
          clickable ? "button" : "article",
          `roster-player${clickable ? " is-clickable" : ""}${seenBefore ? " has-history" : ""}`,
        );
        if (row instanceof HTMLButtonElement) {
          row.type = "button";
          row.addEventListener("click", () => {
            detailReturnPage = "live";
            void openPlayer(player.riot_id);
          });
        }

        const identity = makeElement("span", "roster-identity");
        const nameRow = makeElement("span", "roster-name-row");
        nameRow.append(makeElement("strong", "roster-name", player.riot_id));
        if (seenBefore) {
          const total = totalEncounters(player);
          nameRow.append(
            makeElement(
              "span",
              "roster-seen-badge",
              `${total} PRIOR ${total === 1 ? "GAME" : "GAMES"}`,
            ),
          );
        }
        identity.append(
          nameRow,
          makeElement(
            "span",
            "roster-meta",
            `${player.is_self ? "YOU" : player.team === "enemy" ? "OPPONENT" : "ALLY"} · ${player.champion ?? "Unknown champion"}`,
          ),
        );
        row.append(identity);

        if (!player.is_self) {
          if (historyAvailable) {
            const total = totalEncounters(player);
            if (total > 0) {
              const stats = makeElement("span", "roster-history");
              stats.append(
                makeRosterStat(
                  "PLAYED WITH",
                  formatRecord(
                    player.history.wins_with,
                    player.history.losses_with,
                    player.history.games_with,
                  ),
                ),
                makeRosterStat(
                  "PLAYED AGAINST",
                  formatRecord(
                    player.history.wins_against,
                    player.history.losses_against,
                    player.history.games_against,
                  ),
                ),
                makeRosterStat("DETAILS", "MATCHES →"),
              );
              row.append(stats);
            } else {
              row.append(
                makeElement("span", "roster-first-meeting", "No prior games in your database"),
              );
            }
          } else {
            row.append(makeElement("span", "roster-unavailable", "History unavailable"));
          }
        }
        column.append(row);
      }
    } else {
      column.append(makeElement("p", "team-empty", "No players reported"));
    }
    grid.append(column);
  }
  return grid;
}

function renderGame(game: CurrentGame): void {
  currentGame = game;
  selectedPlayer = null;
  if (activePage !== "live" || detailMode !== "none" || !resultHeading || !resultState || !resultContent) {
    return;
  }

  const hasRoster =
    (game.status === "in_game" || game.status === "loading") && game.players.length > 0;

  if (!hasRoster) {
    const messages = {
      client_offline: [
        "League client not found",
        game.message ?? "Start the League client and try again.",
      ],
      not_in_game: [
        "No loading screen or live game",
        "Your client is not in a loading screen or live game. Champion select is intentionally ignored.",
      ],
      loading: [
        "Loading screen is starting",
        game.message ?? "Refresh in a moment to load the player list.",
      ],
      in_game: ["Game data unavailable", "The live game data could not be read."],
    } as const;
    const [title, message] = messages[game.status];
    resultHeading.textContent = title;
    resultState.textContent = game.status === "loading" ? "LOADING" : "NOT IN GAME";
    resultState.className = "result-state is-idle";
    renderMessageInto(resultContent, title, message);
    return;
  }

  const isLoadingScreen = game.status === "loading";
  resultHeading.textContent = game.game_mode
    ? `${isLoadingScreen ? "Loading" : "Live"} ${game.game_mode} match`
    : isLoadingScreen
      ? "Loading screen match"
      : "Your current match";
  resultState.textContent = isLoadingScreen ? "LOADING SCREEN" : "LIVE MATCH";
  resultState.className = isLoadingScreen ? "result-state is-idle" : "result-state is-live";

  const familiarCount = game.players.filter(
    (player) => !player.is_self && totalEncounters(player) > 0,
  ).length;

  const content: HTMLElement[] = [];
  if (game.history_available) {
    const accountsLabel =
      game.imported_accounts && game.imported_accounts.length > 1
        ? ` across ${game.imported_accounts.length} accounts (${game.imported_accounts.join(", ")})`
        : "";
    const familiarSummary =
      familiarCount > 0
        ? `Found ${familiarCount} familiar ${familiarCount === 1 ? "player" : "players"} in ${game.matches_scanned.toLocaleString()} imported matches${accountsLabel}.`
        : `No familiar players found in ${game.matches_scanned.toLocaleString()} imported matches${accountsLabel}.`;
    content.push(makeElement("p", "notice", familiarSummary));
  } else {
    content.push(
      makeElement(
        "p",
        "notice is-warning",
        game.message ??
          "Your current game is visible, but no Riot history is imported yet. Open Accounts & Sync to collect data.",
      ),
    );
  }
  if (game.history_available && !game.history_complete) {
    content.push(
      makeElement(
        "p",
        "notice is-warning",
        game.message ?? `History is partial (${game.matches_scanned.toLocaleString()} matches stored).`,
      ),
    );
  }
  content.push(renderRoster(game.players, game.history_available));
  resultContent.replaceChildren(...content);
}

// ---------- Shared Detail Views (Player History & Match Scoreboard) ----------

function ensureDetailPanel(): {
  heading: HTMLHeadingElement;
  state: HTMLSpanElement;
  content: HTMLDivElement;
} {
  if (activePage === "live" && resultHeading && resultState && resultContent) {
    return { heading: resultHeading, state: resultState, content: resultContent };
  }

  playersView.unmount();
  accountsView.unmount();
  const panel = makeElement("section", "result-panel");
  panel.setAttribute("aria-live", "polite");
  const panelHeading = makeElement("div", "panel-heading");
  const left = makeElement("div", "");
  const heading = makeElement("h2", "", "Player history");
  left.append(makeElement("div", "eyebrow", "MATCHUP DETAILS"), heading);
  const state = makeElement("span", "result-state is-searching", "LOADING");
  panelHeading.append(left, state);
  const content = makeElement("div", "result-content");
  panel.append(panelHeading, content);
  pageRoot.replaceChildren(panel);
  return { heading, state, content };
}

function makeReturnToSourceButton(): HTMLButtonElement {
  const label = detailReturnPage === "players" ? "← FREQUENT PLAYERS" : "← CURRENT MATCH";
  return makeButton("back-button", label, () => {
    detailMode = "none";
    selectedPlayer = null;
    if (detailReturnPage === "players") {
      mountPlayersPage();
    } else if (activePage === "live" && currentGame) {
      renderGame(currentGame);
    } else {
      mountLivePage();
    }
  });
}

async function openPlayer(riotId: string): Promise<void> {
  detailMode = "player";
  const { id, signal } = beginRequest();
  const panel = ensureDetailPanel();
  panel.heading.textContent = riotId;
  panel.state.textContent = "LOADING MATCHUPS";
  panel.state.className = "result-state is-searching";
  const backButton = makeReturnToSourceButton();
  renderMessageInto(
    panel.content,
    "Loading player history",
    `Finding stored matches with ${riotId}.`,
    false,
    backButton,
  );

  try {
    const details = await getPlayerHistory(riotId, signal);
    if (id !== requestSequence) return;
    selectedPlayer = details;
    playerRelationFilter = "all";
    renderPlayerHistory(details, panel);
  } catch (error) {
    if (isAbortError(error) || id !== requestSequence) return;
    const message = error instanceof Error ? error.message : "The player history could not be loaded.";
    panel.state.textContent = "HISTORY FAILED";
    panel.state.className = "result-state is-error";
    renderMessageInto(panel.content, "Could not load player history", message, true, backButton);
  }
}

function renderPlayerHistory(
  history: PlayerHistoryDetails,
  panel: { heading: HTMLHeadingElement; state: HTMLSpanElement; content: HTMLDivElement },
): void {
  detailMode = "player";
  panel.heading.textContent = history.riot_id;

  const filteredMatches =
    playerRelationFilter === "all"
      ? history.matches
      : history.matches.filter((match) => match.relation === playerRelationFilter);

  panel.state.textContent =
    playerRelationFilter === "all"
      ? `${history.matches.length} MATCHES`
      : `${filteredMatches.length} OF ${history.matches.length} MATCHES`;
  panel.state.className = "result-state is-live";

  const withCount = history.matches.filter((match) => match.relation === "with").length;
  const againstCount = history.matches.filter((match) => match.relation === "against").length;

  const setFilter = (next: PlayerRelationFilter): void => {
    playerRelationFilter = next;
    renderPlayerHistory(history, panel);
  };

  const back = makeReturnToSourceButton();
  const summary = makeElement("div", "relationship-summary");
  for (const [filterKey, label, games, wins, losses] of [
    [
      "with",
      "PLAYED TOGETHER",
      history.summary.games_with,
      history.summary.wins_with,
      history.summary.losses_with,
    ],
    [
      "against",
      "PLAYED AGAINST",
      history.summary.games_against,
      history.summary.wins_against,
      history.summary.losses_against,
    ],
  ] as const) {
    const isActive = playerRelationFilter === filterKey;
    const card = makeElement("button", `relationship-card${isActive ? " is-active" : ""}`);
    card.type = "button";
    card.setAttribute("aria-pressed", String(isActive));
    card.addEventListener("click", () => setFilter(isActive ? "all" : filterKey));
    card.append(
      makeElement("span", "roster-stat-label", label),
      makeElement("strong", "relationship-total", String(games)),
      makeElement("span", "relationship-record", `${wins} wins · ${losses} losses`),
    );
    summary.append(card);
  }

  const filterRow = makeElement("div", "player-match-filters");
  for (const [value, label] of [
    ["all", `ALL (${history.matches.length})`],
    ["with", `PLAYED TOGETHER (${withCount})`],
    ["against", `PLAYED AGAINST (${againstCount})`],
  ] as const) {
    const btn = makeButton(
      `pill-button${playerRelationFilter === value ? " is-active" : ""}`,
      label,
      () => setFilter(value),
    );
    btn.setAttribute("aria-pressed", String(playerRelationFilter === value));
    filterRow.append(btn);
  }

  const listHeading = makeElement("div", "match-list-heading");
  listHeading.append(
    makeElement(
      "span",
      "",
      playerRelationFilter === "with"
        ? "MATCHES PLAYED TOGETHER"
        : playerRelationFilter === "against"
          ? "MATCHES PLAYED AGAINST"
          : "MATCHES",
    ),
    makeElement("span", "", "RESULT · KDA · CS"),
  );
  const list = makeElement("div", "match-list");
  if (filteredMatches.length === 0) {
    const emptyText =
      playerRelationFilter === "with"
        ? "No stored matches played together with this player."
        : playerRelationFilter === "against"
          ? "No stored matches played against this player."
          : "No stored matches found with this player.";
    list.append(makeElement("p", "team-empty", emptyText));
  }
  for (const match of filteredMatches) {
    list.append(renderMatchRow(match, panel));
  }
  panel.content.replaceChildren(back, summary, filterRow, listHeading, list);
}

function renderMatchRow(
  match: PlayerMatch,
  panel: { heading: HTMLHeadingElement; state: HTMLSpanElement; content: HTMLDivElement },
): HTMLButtonElement {
  const isRemake = Boolean(match.is_remake);
  const outcomeClass = isRemake ? "match-remake" : match.win ? "match-win" : "match-loss";
  const badgeClass = isRemake ? "is-remake" : match.win ? "is-win" : "is-loss";
  const badgeText = isRemake ? "REMAKE" : match.win ? "VICTORY" : "DEFEAT";

  const row = makeElement("button", `match-row ${outcomeClass}`);
  row.type = "button";
  const result = makeElement("span", `match-result ${badgeClass}`, badgeText);
  const details = makeElement("span", "match-row-details");
  const ownAccountLabel =
    match.own.riot_id && match.own.riot_id !== "Unknown player"
      ? ` · AS ${match.own.riot_id.toUpperCase()}`
      : "";
  details.append(
    makeElement("strong", "match-queue", queueName(match.queue_id, match.game_mode)),
    makeElement(
      "span",
      "match-date",
      `${formatDuration(match.game_duration)} · ${formatDate(match.game_creation)}`,
    ),
    makeElement(
      "span",
      "match-relation",
      `${match.relation === "with" ? "PLAYED TOGETHER" : "PLAYED AGAINST"}${ownAccountLabel}`,
    ),
  );
  const champion = makeElement("span", "match-champion");
  appendChampionIcon(champion, match.own.champion_name, match.game_version);
  champion.append(
    makeElement("strong", "", match.own.champion_name),
    makeElement(
      "span",
      "",
      `${match.relation === "with" ? "with" : "vs"} ${match.player.champion_name}`,
    ),
  );
  const performance = makeElement("span", "match-performance");
  performance.append(
    makeElement("strong", "", kda(match.own)),
    makeElement(
      "span",
      "",
      `${match.own.minions_killed} CS · ${match.own.champ_level} LVL · ${killParticipation(match.own)}`,
    ),
  );
  const items = makeElement("span", "match-items");
  appendSpellIcons(items, [match.own.summoner1_id, match.own.summoner2_id], match.game_version);
  appendRuneIcons(items, match.own.runes ?? [], match.game_version);
  appendItemIcons(items, match.own.items, match.game_version);
  row.append(result, details, champion, performance, items, makeElement("span", "match-open", "→"));
  row.addEventListener("click", () => void openMatch(match.match_id, panel));
  return row;
}

async function openMatch(
  matchId: string,
  panel: { heading: HTMLHeadingElement; state: HTMLSpanElement; content: HTMLDivElement },
): Promise<void> {
  detailMode = "match";
  const { id, signal } = beginRequest();
  panel.state.textContent = "LOADING MATCH";
  panel.state.className = "result-state is-searching";
  const backButton = selectedPlayer
    ? makeButton("back-button", "← BACK TO PLAYER", () => {
        if (selectedPlayer) renderPlayerHistory(selectedPlayer, panel);
      })
    : makeReturnToSourceButton();
  renderMessageInto(
    panel.content,
    "Loading match scoreboard",
    `Opening match ${matchId}.`,
    false,
    backButton,
  );

  try {
    const detail = await getMatchDetail(matchId, signal);
    if (id !== requestSequence) return;
    renderMatchDetail(detail, panel);
  } catch (error) {
    if (isAbortError(error) || id !== requestSequence) return;
    const message = error instanceof Error ? error.message : "The match details could not be loaded.";
    panel.state.textContent = "MATCH FAILED";
    panel.state.className = "result-state is-error";
    renderMessageInto(panel.content, "Could not load match", message, true, backButton);
  }
}

function renderTeamObjectives(team: MatchDetail["teams"][number]): string {
  const objectives = team.objectives ?? {};
  return Object.entries(objectives)
    .filter(([, objective]) => objective.kills > 0)
    .map(([name, objective]) => `${name.replace(/_/g, " ")} ${objective.kills}`)
    .join(" · ");
}

function renderScorePlayer(player: MatchParticipant, version: string): HTMLElement {
  const row = makeElement("article", "score-player");
  const identity = makeElement("div", "score-identity");
  appendChampionIcon(identity, player.champion_name, version);
  identity.append(
    makeElement("strong", "score-player-name", player.riot_id),
    makeElement(
      "span",
      "score-player-meta",
      `${player.champion_name} · ${player.team_position || player.role || "—"} · Lv ${player.champ_level}`,
    ),
  );
  const stats = makeElement("div", "score-stats");
  stats.append(
    makeElement("strong", "score-kda", kda(player)),
    makeElement(
      "span",
      "score-economy",
      `${player.minions_killed} CS · ${player.gold_earned.toLocaleString()} gold · ${killParticipation(player)}${player.damage_to_champions ? ` · ${player.damage_to_champions.toLocaleString()} dmg` : ""}`,
    ),
  );
  const items = makeElement("div", "score-items");
  appendSpellIcons(items, [player.summoner1_id, player.summoner2_id], version);
  appendRuneIcons(items, player.runes ?? [], version);
  appendItemIcons(items, player.items, version);
  row.append(identity, stats, items);
  return row;
}

function teamLabel(teamId: number, index: number, totalTeams: number): string {
  if (totalTeams === 2) {
    if (teamId === 100) return "TEAM BLUE";
    if (teamId === 200) return "TEAM RED";
    return index === 0 ? "TEAM BLUE" : "TEAM RED";
  }
  return `TEAM ${index + 1}`;
}

function renderMatchDetail(
  match: MatchDetail,
  panel: { heading: HTMLHeadingElement; state: HTMLSpanElement; content: HTMLDivElement },
): void {
  detailMode = "match";
  panel.heading.textContent = queueName(match.queue_id, match.game_mode);
  panel.state.textContent = "MATCH SCOREBOARD";
  panel.state.className = "result-state is-live";

  const back = selectedPlayer
    ? makeButton("back-button", "← BACK TO PLAYER", () => {
        if (selectedPlayer) renderPlayerHistory(selectedPlayer, panel);
      })
    : makeReturnToSourceButton();

  const meta = makeElement(
    "p",
    "match-detail-meta",
    `${formatDate(match.game_creation)} · ${formatDuration(match.game_duration)} · Patch ${match.game_version || "—"}`,
  );
  const teams = makeElement("div", "scoreboard");
  const teamIds = [...new Set(match.players.map((player) => player.team_id))].sort((a, b) => a - b);
  for (const [index, teamId] of teamIds.entries()) {
    const players = match.players.filter((player) => player.team_id === teamId);
    const teamInfo = match.teams.find((team) => team.teamId === teamId);
    const won = teamInfo?.win ?? players.some((player) => player.win);
    const colorClass = teamId === 100 || (teamIds.length === 2 && index === 0) ? "team-blue" : "team-red";
    const outcomeClass = won ? "is-win" : "is-loss";
    const team = makeElement("section", `score-team ${colorClass} ${outcomeClass}`);
    const title = makeElement("div", "score-team-heading");
    title.append(
      makeElement("strong", "", teamLabel(teamId, index, teamIds.length)),
      makeElement("span", won ? "score-win" : "score-loss", won ? "VICTORY" : "DEFEAT"),
    );
    team.append(title);
    const objectives = renderTeamObjectives(teamInfo ?? { teamId, win: won });
    if (objectives) team.append(makeElement("p", "score-objectives", objectives));
    for (const player of players) team.append(renderScorePlayer(player, match.game_version));
    teams.append(team);
  }
  panel.content.replaceChildren(back, meta, teams);
}

// ---------- Live Polling ----------

async function checkCurrentMatch(silent = false): Promise<void> {
  if (silent) {
    if (pollInFlight || document.hidden) return;
    pollInFlight = true;
    try {
      const game = await getCurrentGame();
      currentGame = game;
      if (activePage === "live" && detailMode === "none") {
        renderGame(game);
      }
    } catch {
      // Keep the existing view intact during silent background polls.
    } finally {
      pollInFlight = false;
    }
    return;
  }

  selectedPlayer = null;
  detailMode = "none";
  const { id, signal } = beginRequest();
  if (checkButton) {
    checkButton.disabled = true;
    checkButton.querySelector("span")!.textContent = "READING LIVE ROSTER…";
  }
  if (resultHeading) resultHeading.textContent = "Checking your current game";
  if (resultState) {
    resultState.textContent = "SEARCHING";
    resultState.className = "result-state is-searching";
  }
  if (resultContent) {
    renderMessageInto(
      resultContent,
      "Reading League client",
      "Checking the current roster against your local Riot history database.",
    );
  }

  try {
    const game = await getCurrentGame(signal);
    if (id !== requestSequence) return;
    renderGame(game);
  } catch (error) {
    if (isAbortError(error) || id !== requestSequence) return;
    const message = error instanceof Error ? error.message : "The local lookup failed.";
    if (resultHeading) resultHeading.textContent = "Could not read the League client";
    if (resultState) {
      resultState.textContent = "LOOKUP FAILED";
      resultState.className = "result-state is-error";
    }
    if (resultContent) renderMessageInto(resultContent, "Lookup failed", message, true);
  } finally {
    if (id === requestSequence && checkButton) {
      checkButton.disabled = false;
      checkButton.querySelector("span")!.textContent = "GET CURRENT MATCH";
    }
  }
}

function setAutoWatch(enabled: boolean): void {
  autoWatchEnabled = enabled;
  if (watchButton) {
    watchButton.setAttribute("aria-pressed", String(enabled));
    watchButton.classList.toggle("is-active", enabled);
    watchButton.querySelectorAll("span")[1]!.textContent = enabled
      ? "AUTO-WATCH: ON"
      : "AUTO-WATCH: OFF";
  }

  if (autoWatchTimer !== null) {
    window.clearInterval(autoWatchTimer);
    autoWatchTimer = null;
  }

  if (enabled) {
    void checkCurrentMatch(false);
    autoWatchTimer = window.setInterval(() => {
      void checkCurrentMatch(true);
    }, AUTO_WATCH_INTERVAL_MS);
  }
}

// ---------- Page Router ----------

function mountPlayersPage(): void {
  detailMode = "none";
  setIntro(
    "PLAYER DATABASE",
    "Familiar <em>faces</em> across your games.",
    "Browse everyone you’ve met 5+ times with and against across all your imported accounts.",
  );
  playersView.mount();
}

function mountAccountsPage(): void {
  detailMode = "none";
  setIntro(
    "DATA COLLECTION",
    "Manage accounts &amp; <em>collect data.</em>",
    "Add accounts and pull new Riot Match-V5 games straight into your local SQLite database.",
  );
  accountsView.mount();
}

function parseHashPage(): PageId {
  const raw = window.location.hash.replace(/^#/, "").toLowerCase();
  if (raw === "players") return "players";
  if (raw === "accounts") return "accounts";
  return "live";
}

function navigateTo(page: PageId): void {
  activeController?.abort();
  unmountLivePage();
  playersView.unmount();
  accountsView.unmount();

  activePage = page;
  detailMode = "none";
  selectedPlayer = null;

  for (const tab of navTabs) {
    const isCurrent = tab.dataset.page === page;
    tab.classList.toggle("is-active", isCurrent);
    if (isCurrent) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }

  if (page === "players") mountPlayersPage();
  else if (page === "accounts") mountAccountsPage();
  else mountLivePage();
}

window.addEventListener("hashchange", () => {
  navigateTo(parseHashPage());
});

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && autoWatchEnabled) {
    void checkCurrentMatch(true);
  }
});

// Check once on startup if a background import is already running.
void getImportStatus()
  .then((status) => {
    navSyncDot.hidden = status.status !== "running";
  })
  .catch(() => {
    // Backend may still be starting.
  });

navigateTo(parseHashPage());
