import {
  getFrequentPlayers,
  type FrequentPlayer,
  type FrequentPlayersQuery,
  type FrequentPlayersResponse,
  type FrequentSortBy,
} from "../api";
import { buildEmptyState, isAbortError, makeButton, makeElement } from "../dom";
import { formatDate, winRatePercent } from "../format";

export interface FrequentPlayersViewCallbacks {
  onOpenPlayer: (riotId: string) => void;
}

export class FrequentPlayersView {
  private container: HTMLElement;
  private callbacks: FrequentPlayersViewCallbacks;
  private query: Required<FrequentPlayersQuery> = {
    min_games: 5,
    search: "",
    relation: "all",
    sort_by: "total_games",
    sort_dir: "desc",
    limit: 250,
  };
  private controller: AbortController | null = null;
  private debounceTimer: number | null = null;
  private tableHost: HTMLElement | null = null;
  private statusBadge: HTMLElement | null = null;
  private summaryText: HTMLElement | null = null;

  constructor(container: HTMLElement, callbacks: FrequentPlayersViewCallbacks) {
    this.container = container;
    this.callbacks = callbacks;
  }

  public mount(): void {
    const controls = makeElement("section", "search-panel");
    const heading = makeElement("div", "search-heading");
    const headingLeft = makeElement("div", "");
    headingLeft.append(
      makeElement("div", "eyebrow", "RECURRING PLAYERS"),
      makeElement("h2", "", "Everyone you’ve played with or against"),
    );
    heading.append(headingLeft, makeElement("span", "search-index", "COMBINED ACROSS ALL ACCOUNTS"));

    const filterBar = makeElement("div", "filter-bar");

    // Min-games presets + custom input
    const minGroup = makeElement("div", "filter-group");
    minGroup.append(makeElement("span", "filter-label", "MIN GAMES"));
    const presetRow = makeElement("div", "pill-row");
    const presetButtons: HTMLButtonElement[] = [];

    const customInput = document.createElement("input");
    customInput.type = "number";
    customInput.min = "1";
    customInput.max = "500";
    customInput.value = String(this.query.min_games);
    customInput.className = "field-input field-number";
    customInput.setAttribute("aria-label", "Minimum games");

    const syncPresetActive = (): void => {
      for (const btn of presetButtons) {
        btn.classList.toggle("is-active", Number(btn.dataset.min) === this.query.min_games);
      }
      customInput.value = String(this.query.min_games);
    };

    for (const preset of [2, 5, 10, 25]) {
      const btn = makeButton("pill-button", `${preset}+`, () => {
        this.query.min_games = preset;
        syncPresetActive();
        void this.load();
      });
      btn.dataset.min = String(preset);
      if (preset === this.query.min_games) btn.classList.add("is-active");
      presetButtons.push(btn);
      presetRow.append(btn);
    }

    customInput.addEventListener("change", () => {
      const parsed = Math.max(1, Math.min(500, Math.floor(Number(customInput.value) || 1)));
      this.query.min_games = parsed;
      syncPresetActive();
      void this.load();
    });
    presetRow.append(customInput);
    minGroup.append(presetRow);

    // Relation filter
    const relationGroup = makeElement("div", "filter-group");
    relationGroup.append(makeElement("span", "filter-label", "RELATION"));
    const relationRow = makeElement("div", "pill-row");
    const relationButtons: HTMLButtonElement[] = [];
    for (const [value, label] of [
      ["all", "ALL"],
      ["with", "WITH"],
      ["against", "AGAINST"],
      ["both", "BOTH"],
    ] as const) {
      const btn = makeButton("pill-button", label, () => {
        this.query.relation = value;
        for (const item of relationButtons) {
          item.classList.toggle("is-active", item.dataset.rel === value);
        }
        void this.load();
      });
      btn.dataset.rel = value;
      if (value === this.query.relation) btn.classList.add("is-active");
      relationButtons.push(btn);
      relationRow.append(btn);
    }
    relationGroup.append(relationRow);

    // Search box
    const searchGroup = makeElement("div", "filter-group filter-grow");
    searchGroup.append(makeElement("span", "filter-label", "SEARCH RIOT ID"));
    const searchInput = document.createElement("input");
    searchInput.type = "search";
    searchInput.placeholder = "Filter by Riot ID (e.g. PlayerName#EUW)…";
    searchInput.value = this.query.search;
    searchInput.className = "field-input";
    searchInput.addEventListener("input", () => {
      this.query.search = searchInput.value;
      if (this.debounceTimer !== null) window.clearTimeout(this.debounceTimer);
      this.debounceTimer = window.setTimeout(() => void this.load(), 180);
    });
    searchGroup.append(searchInput);

    filterBar.append(minGroup, relationGroup, searchGroup);
    controls.append(heading, filterBar);

    // Result panel
    const panel = makeElement("section", "result-panel");
    panel.setAttribute("aria-live", "polite");
    const panelHeading = makeElement("div", "panel-heading");
    const panelLeft = makeElement("div", "");
    this.summaryText = makeElement("h2", "", "Loading frequent players…");
    panelLeft.append(makeElement("div", "eyebrow", "PLAYER TABLE"), this.summaryText);
    this.statusBadge = makeElement("span", "result-state is-searching", "LOADING");
    panelHeading.append(panelLeft, this.statusBadge);

    this.tableHost = makeElement("div", "result-content");
    this.tableHost.replaceChildren(
      buildEmptyState("Loading database", "Aggregating your match history across all accounts."),
    );
    panel.append(panelHeading, this.tableHost);

    this.container.replaceChildren(controls, panel);
    void this.load();
  }

  public unmount(): void {
    this.controller?.abort();
    if (this.debounceTimer !== null) {
      window.clearTimeout(this.debounceTimer);
      this.debounceTimer = null;
    }
  }

  public async load(): Promise<void> {
    if (!this.tableHost || !this.statusBadge || !this.summaryText) return;
    this.controller?.abort();
    this.controller = new AbortController();
    const signal = this.controller.signal;

    this.statusBadge.textContent = "LOADING";
    this.statusBadge.className = "result-state is-searching";

    try {
      const data = await getFrequentPlayers(this.query, signal);
      this.renderData(data);
    } catch (error) {
      if (isAbortError(error)) return;
      const message = error instanceof Error ? error.message : "Could not load frequent players.";
      this.statusBadge.textContent = "ERROR";
      this.statusBadge.className = "result-state is-error";
      this.summaryText.textContent = "Could not load player table";
      this.tableHost.replaceChildren(buildEmptyState("Database query failed", message, true));
    }
  }

  private toggleSort(column: FrequentSortBy): void {
    if (this.query.sort_by === column) {
      this.query.sort_dir = this.query.sort_dir === "desc" ? "asc" : "desc";
    } else {
      this.query.sort_by = column;
      this.query.sort_dir = "desc";
    }
    void this.load();
  }

  private renderWinRateCell(wins: number, games: number): HTMLElement {
    const td = document.createElement("td");
    td.className = "cell-wr";
    const pct = winRatePercent(wins, games);
    if (pct === null) {
      td.append(makeElement("span", "wr-empty", "—"));
      return td;
    }
    const tone = pct >= 55 ? "is-good" : pct < 45 ? "is-bad" : "is-even";
    const wrap = makeElement("div", "wr-meter");
    const label = makeElement("span", `wr-value ${tone}`, `${pct}%`);
    const track = makeElement("span", "wr-track");
    const fill = makeElement("span", `wr-fill ${tone}`);
    fill.style.width = `${pct}%`;
    track.append(fill);
    wrap.append(label, track);
    td.append(wrap);
    return td;
  }

  private renderData(data: FrequentPlayersResponse): void {
    if (!this.tableHost || !this.statusBadge || !this.summaryText) return;

    this.statusBadge.textContent = `${data.total_players_matched} PLAYERS`;
    this.statusBadge.className = "result-state is-live";
    this.summaryText.textContent =
      data.total_matches > 0
        ? `${data.total_players_matched.toLocaleString()} players with ${data.min_games}+ games`
        : "No matches imported yet";

    if (data.total_matches === 0) {
      this.tableHost.replaceChildren(
        buildEmptyState(
          "No matches in your database",
          "Open Accounts & Sync to add an account and collect your Riot match history.",
        ),
      );
      return;
    }

    if (data.players.length === 0) {
      this.tableHost.replaceChildren(
        buildEmptyState(
          "No players match those filters",
          `Try lowering the minimum games threshold (currently ${data.min_games}+) or clearing your search.`,
        ),
      );
      return;
    }

    const notice = makeElement(
      "p",
      "notice",
      `Showing ${data.players.length.toLocaleString()} of ${data.total_players_matched.toLocaleString()} players across ${data.total_matches.toLocaleString()} imported matches (remakes excluded). Click any row to open every shared match.`,
    );

    const scroll = makeElement("div", "table-scroll");
    const table = makeElement("table", "players-table");
    const thead = document.createElement("thead");
    const headerRow = document.createElement("tr");

    const addHeader = (label: string, sortKey?: FrequentSortBy, alignRight = false): void => {
      const th = document.createElement("th");
      if (alignRight) th.className = "col-num";
      if (sortKey) {
        const active = this.query.sort_by === sortKey;
        const arrow = active ? (this.query.sort_dir === "desc" ? " ↓" : " ↑") : "";
        const btn = makeButton(
          `sort-button${active ? " is-active" : ""}`,
          `${label}${arrow}`,
          () => this.toggleSort(sortKey),
        );
        th.append(btn);
      } else {
        th.textContent = label;
      }
      headerRow.append(th);
    };

    addHeader("PLAYER");
    addHeader("TOTAL", "total_games", true);
    addHeader("WITH", "games_with", true);
    addHeader("WITH WR", "winrate_with");
    addHeader("AGAINST", "games_against", true);
    addHeader("AGAINST WR", "winrate_against");
    addHeader("LAST MET", "last_played", true);
    thead.append(headerRow);

    const tbody = document.createElement("tbody");
    for (const player of data.players) {
      tbody.append(this.renderRow(player));
    }

    table.append(thead, tbody);
    scroll.append(table);
    this.tableHost.replaceChildren(notice, scroll);
  }

  private renderRow(player: FrequentPlayer): HTMLTableRowElement {
    const tr = document.createElement("tr");
    tr.className = "player-table-row";

    const nameCell = document.createElement("td");
    const openBtn = makeButton("table-player-button", "", () => {
      this.callbacks.onOpenPlayer(player.riot_id);
    });
    openBtn.append(makeElement("strong", "table-player-name", player.riot_id));
    const subParts: string[] = [];
    if (player.previous_riot_ids.length > 0) {
      subParts.push(`prev: ${player.previous_riot_ids.slice(0, 2).join(", ")}`);
    }
    if (player.own_accounts.length > 1) {
      subParts.push(`${player.own_accounts.length} of your accounts`);
    }
    if (subParts.length > 0) {
      openBtn.append(makeElement("span", "table-player-sub", subParts.join(" · ")));
    }
    nameCell.append(openBtn);

    const totalCell = makeElement("td", "col-num cell-total", String(player.total_games));

    const withCell = makeElement("td", "col-num cell-record");
    withCell.append(
      makeElement("strong", "", String(player.games_with)),
      makeElement(
        "span",
        "cell-wl",
        player.games_with > 0 ? `${player.wins_with}W - ${player.losses_with}L` : "—",
      ),
    );

    const withWrCell = this.renderWinRateCell(player.wins_with, player.games_with);

    const againstCell = makeElement("td", "col-num cell-record");
    againstCell.append(
      makeElement("strong", "", String(player.games_against)),
      makeElement(
        "span",
        "cell-wl",
        player.games_against > 0 ? `${player.wins_against}W - ${player.losses_against}L` : "—",
      ),
    );

    const againstWrCell = this.renderWinRateCell(player.wins_against, player.games_against);

    const lastCell = makeElement(
      "td",
      "col-num cell-date",
      player.last_played ? formatDate(player.last_played) : "—",
    );

    tr.append(nameCell, totalCell, withCell, withWrCell, againstCell, againstWrCell, lastCell);
    return tr;
  }
}
