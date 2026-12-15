import {
  getAccounts,
  getImportStatus,
  startImport,
  stopImport,
  type AccountsResponse,
  type ImportJobStatus,
  type RoutingRegion,
} from "../api";
import { buildEmptyState, isAbortError, makeButton, makeElement } from "../dom";
import { formatDate, formatDateTime } from "../format";

const POLL_INTERVAL_MS = 1500;

export interface AccountsViewCallbacks {
  onImportStateChange: (running: boolean) => void;
}

export class AccountsView {
  private container: HTMLElement;
  private callbacks: AccountsViewCallbacks;
  private controller: AbortController | null = null;
  private pollTimer: number | null = null;
  private lastStatus: ImportJobStatus | null = null;
  private accountsData: AccountsResponse | null = null;

  // Kept only in memory for the current page session (never persisted to storage).
  private apiKeyValue = "";
  private fullRescan = false;

  private apiKeyInput: HTMLInputElement | null = null;
  private collectAllButton: HTMLButtonElement | null = null;
  private stopButton: HTMLButtonElement | null = null;
  private addButton: HTMLButtonElement | null = null;
  private progressHost: HTMLElement | null = null;
  private accountsHost: HTMLElement | null = null;
  private accountsBadge: HTMLElement | null = null;
  private accountsHeading: HTMLElement | null = null;
  private feedbackEl: HTMLElement | null = null;

  constructor(container: HTMLElement, callbacks: AccountsViewCallbacks) {
    this.container = container;
    this.callbacks = callbacks;
  }

  public mount(): void {
    // 1. Collect / Sync Control Panel
    const syncPanel = makeElement("section", "search-panel");
    const syncHeading = makeElement("div", "search-heading");
    const syncLeft = makeElement("div", "");
    syncLeft.append(
      makeElement("div", "eyebrow", "RIOT MATCH-V5 SYNC"),
      makeElement("h2", "", "Collect match data"),
    );
    syncHeading.append(syncLeft, makeElement("span", "search-index", "MEMORY-ONLY KEY · LOCAL SQLITE"));

    const keyRow = makeElement("div", "key-row");
    const keyGroup = makeElement("div", "filter-group filter-grow");
    keyGroup.append(makeElement("label", "filter-label", "RIOT API KEY (TEMPORARY 24H OR PERSONAL)"));
    const keyInputWrap = makeElement("div", "key-input-wrap");
    const keyInput = document.createElement("input");
    keyInput.type = "password";
    keyInput.autocomplete = "off";
    keyInput.spellcheck = false;
    keyInput.placeholder = "Paste RGAPI-... key here (kept only in memory)";
    keyInput.value = this.apiKeyValue;
    keyInput.className = "field-input";
    keyInput.addEventListener("input", () => {
      this.apiKeyValue = keyInput.value;
    });
    this.apiKeyInput = keyInput;

    const revealBtn = makeButton("pill-button", "SHOW", () => {
      const showing = keyInput.type === "text";
      keyInput.type = showing ? "password" : "text";
      revealBtn.textContent = showing ? "SHOW" : "HIDE";
    });
    keyInputWrap.append(keyInput, revealBtn);
    keyGroup.append(keyInputWrap);
    keyRow.append(keyGroup);

    const actionBar = makeElement("div", "search-form");
    this.collectAllButton = makeButton(
      "primary-button",
      "COLLECT DATA (UPDATE ALL ACCOUNTS)",
      () => void this.handleCollectAll(),
    );
    this.stopButton = makeButton("stop-button", "STOP / PAUSE", () => void this.handleStop());
    this.stopButton.hidden = true;

    const fullLabel = makeElement("label", "checkbox-label");
    const fullCheckbox = document.createElement("input");
    fullCheckbox.type = "checkbox";
    fullCheckbox.checked = this.fullRescan;
    fullCheckbox.addEventListener("change", () => {
      this.fullRescan = fullCheckbox.checked;
    });
    fullLabel.append(fullCheckbox, makeElement("span", "", "Full rescan (ignore incremental stop)"));

    actionBar.append(this.collectAllButton, this.stopButton, fullLabel);

    const privacyHint = makeElement(
      "p",
      "search-hint",
      "Your Riot API key is sent only to your local backend on 127.0.0.1 to fetch Match-V5 data and is never saved to SQLite, files, or browser storage. Refreshing the page clears it.",
    );

    this.feedbackEl = makeElement("p", "notice is-warning");
    this.feedbackEl.hidden = true;

    this.progressHost = makeElement("div", "import-progress-host");
    syncPanel.append(syncHeading, keyRow, actionBar, privacyHint, this.feedbackEl, this.progressHost);

    // 2. Add Account Panel
    const addPanel = makeElement("section", "search-panel");
    const addHeading = makeElement("div", "search-heading");
    const addLeft = makeElement("div", "");
    addLeft.append(
      makeElement("div", "eyebrow", "ADD ACCOUNT"),
      makeElement("h2", "", "Track another League account"),
    );
    addHeading.append(addLeft, makeElement("span", "search-index", "ACCOUNT-V1 · COMBINED DATABASE"));

    const addForm = document.createElement("form");
    addForm.className = "add-account-form";

    const idGroup = makeElement("div", "filter-group filter-grow");
    idGroup.append(makeElement("label", "filter-label", "RIOT ID"));
    const riotIdInput = document.createElement("input");
    riotIdInput.type = "text";
    riotIdInput.placeholder = "GameName#EUW";
    riotIdInput.required = true;
    riotIdInput.className = "field-input";
    idGroup.append(riotIdInput);

    const regionGroup = makeElement("div", "filter-group");
    regionGroup.append(makeElement("label", "filter-label", "ROUTING REGION"));
    const regionSelect = document.createElement("select");
    regionSelect.className = "field-input field-select";
    for (const [value, label] of [
      ["europe", "Europe (EUW / EUNE / TR / RU)"],
      ["americas", "Americas (NA / BR / LAN / LAS)"],
      ["asia", "Asia (KR / JP)"],
      ["sea", "SEA (OCE / SG / VN / TW)"],
    ] as const) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      regionSelect.append(option);
    }
    regionGroup.append(regionSelect);

    this.addButton = makeElement("button", "primary-button add-submit-button", "ADD & COLLECT DATA");
    this.addButton.type = "submit";

    addForm.addEventListener("submit", (event) => {
      event.preventDefault();
      void this.handleCollectSingle(riotIdInput.value, regionSelect.value as RoutingRegion, () => {
        riotIdInput.value = "";
      });
    });
    addForm.append(idGroup, regionGroup, this.addButton);
    addPanel.append(addHeading, addForm);

    // 3. Stored Accounts Panel
    const listPanel = makeElement("section", "result-panel");
    listPanel.setAttribute("aria-live", "polite");
    const listHeading = makeElement("div", "panel-heading");
    const listLeft = makeElement("div", "");
    this.accountsHeading = makeElement("h2", "", "Stored accounts");
    listLeft.append(makeElement("div", "eyebrow", "DATABASE ACCOUNTS"), this.accountsHeading);
    this.accountsBadge = makeElement("span", "result-state is-searching", "LOADING");
    listHeading.append(listLeft, this.accountsBadge);

    this.accountsHost = makeElement("div", "result-content");
    this.accountsHost.replaceChildren(
      buildEmptyState("Loading accounts", "Reading stored League accounts from SQLite."),
    );
    listPanel.append(listHeading, this.accountsHost);

    this.container.replaceChildren(syncPanel, addPanel, listPanel);
    void this.refreshAll();
  }

  public unmount(): void {
    this.controller?.abort();
    this.stopPolling();
  }

  private setFeedback(message: string | null): void {
    if (!this.feedbackEl) return;
    if (message) {
      this.feedbackEl.textContent = message;
      this.feedbackEl.hidden = false;
    } else {
      this.feedbackEl.textContent = "";
      this.feedbackEl.hidden = true;
    }
  }

  private requireApiKey(): string | null {
    const key = (this.apiKeyInput?.value ?? this.apiKeyValue).trim();
    if (!key) {
      this.setFeedback("Paste your Riot API key into the field above before collecting data.");
      this.apiKeyInput?.focus();
      return null;
    }
    this.setFeedback(null);
    return key;
  }

  private async handleCollectAll(): Promise<void> {
    const apiKey = this.requireApiKey();
    if (!apiKey) return;
    try {
      const status = await startImport({ api_key: apiKey, full: this.fullRescan });
      this.applyStatus(status);
      this.startPolling();
    } catch (error) {
      this.setFeedback(error instanceof Error ? error.message : "Could not start import.");
    }
  }

  private async handleCollectSingle(
    riotId: string,
    region: RoutingRegion,
    onStarted?: () => void,
  ): Promise<void> {
    const apiKey = this.requireApiKey();
    if (!apiKey) return;
    try {
      const status = await startImport({
        api_key: apiKey,
        riot_id: riotId.trim(),
        region,
        full: this.fullRescan,
      });
      onStarted?.();
      this.applyStatus(status);
      this.startPolling();
    } catch (error) {
      this.setFeedback(error instanceof Error ? error.message : "Could not start import.");
    }
  }

  private async handleStop(): Promise<void> {
    try {
      const status = await stopImport();
      this.applyStatus(status);
    } catch (error) {
      this.setFeedback(error instanceof Error ? error.message : "Could not stop import.");
    }
  }

  private async refreshAll(): Promise<void> {
    this.controller?.abort();
    this.controller = new AbortController();
    const signal = this.controller.signal;
    try {
      const [accounts, status] = await Promise.all([getAccounts(signal), getImportStatus(signal)]);
      this.accountsData = accounts;
      this.renderAccounts(accounts);
      this.applyStatus(status);
      if (status.status === "running") {
        this.startPolling();
      }
    } catch (error) {
      if (isAbortError(error)) return;
      if (this.accountsHost && this.accountsBadge) {
        this.accountsBadge.textContent = "ERROR";
        this.accountsBadge.className = "result-state is-error";
        this.accountsHost.replaceChildren(
          buildEmptyState(
            "Could not load accounts",
            error instanceof Error ? error.message : "Backend request failed.",
            true,
          ),
        );
      }
    }
  }

  private startPolling(): void {
    if (this.pollTimer !== null) return;
    this.pollTimer = window.setInterval(() => {
      void this.pollTick();
    }, POLL_INTERVAL_MS);
  }

  private stopPolling(): void {
    if (this.pollTimer !== null) {
      window.clearInterval(this.pollTimer);
      this.pollTimer = null;
    }
  }

  private async pollTick(): Promise<void> {
    try {
      const [status, accounts] = await Promise.all([getImportStatus(), getAccounts()]);
      this.accountsData = accounts;
      this.renderAccounts(accounts);
      this.applyStatus(status);
      if (status.status !== "running") {
        this.stopPolling();
      }
    } catch {
      // Keep polling gently if a single tick hiccups.
    }
  }

  private applyStatus(status: ImportJobStatus): void {
    this.lastStatus = status;
    const running = status.status === "running";
    this.callbacks.onImportStateChange(running);

    if (this.collectAllButton) {
      this.collectAllButton.disabled = running;
      this.collectAllButton.textContent = running
        ? "COLLECTING DATA…"
        : "COLLECT DATA (UPDATE ALL ACCOUNTS)";
    }
    if (this.addButton) this.addButton.disabled = running;
    if (this.stopButton) this.stopButton.hidden = !running;

    // Also update per-account sync buttons when running state flips.
    if (this.accountsData) {
      this.renderAccounts(this.accountsData);
    }

    if (!this.progressHost) return;
    if (status.status === "idle") {
      this.progressHost.replaceChildren();
      return;
    }

    const card = makeElement("div", `import-status-card is-${status.status}`);
    const header = makeElement("div", "import-status-header");
    const badgeLabel = {
      idle: "IDLE",
      running: `SYNCING ACCOUNT ${status.account_index}/${status.accounts_total}`,
      completed: "SYNC COMPLETE",
      stopped: "PAUSED",
      failed: "FAILED",
    }[status.status];
    header.append(
      makeElement("span", `import-status-badge is-${status.status}`, badgeLabel),
      makeElement(
        "span",
        "import-status-counters",
        `+${status.imported_this_run.toLocaleString()} new · ${status.total_stored.toLocaleString()} in DB${status.unavailable_this_run ? ` · ${status.unavailable_this_run} unavailable` : ""}`,
      ),
    );
    card.append(header);

    if (status.message) {
      card.append(makeElement("p", "import-status-message", status.message));
    }

    if (status.recent_events.length > 0) {
      const log = makeElement("ul", "import-log");
      for (const line of [...status.recent_events].reverse().slice(0, 6)) {
        log.append(makeElement("li", "", line));
      }
      card.append(log);
    }

    this.progressHost.replaceChildren(card);
  }

  private renderAccounts(data: AccountsResponse): void {
    if (!this.accountsHost || !this.accountsBadge || !this.accountsHeading) return;
    const running = this.lastStatus?.status === "running";

    this.accountsHeading.textContent =
      data.accounts.length > 0
        ? `${data.accounts.length} tracked ${data.accounts.length === 1 ? "account" : "accounts"}`
        : "No accounts tracked yet";
    this.accountsBadge.textContent = `${data.total_matches.toLocaleString()} MATCHES TOTAL`;
    this.accountsBadge.className =
      data.total_matches > 0 ? "result-state is-live" : "result-state is-idle";

    if (data.accounts.length === 0) {
      this.accountsHost.replaceChildren(
        buildEmptyState(
          "Add your first League account",
          "Paste your temporary Riot API key above, enter your Riot ID + region, and click Add & Collect Data.",
        ),
      );
      return;
    }

    const list = makeElement("div", "account-list");
    for (const acc of data.accounts) {
      const card = makeElement("article", "account-card");

      const info = makeElement("div", "account-info");
      const titleRow = makeElement("div", "account-title-row");
      titleRow.append(
        makeElement("strong", "account-name", acc.riot_id),
        makeElement("span", "account-region", acc.routing_region.toUpperCase()),
        makeElement(
          "span",
          `account-state ${acc.import_complete ? "is-complete" : "is-incomplete"}`,
          acc.import_complete ? "COMPLETE" : "INCOMPLETE",
        ),
      );

      const dateSpan =
        acc.oldest_match && acc.newest_match
          ? `${formatDate(acc.oldest_match)} → ${formatDate(acc.newest_match)}`
          : "No matches stored yet";
      info.append(
        titleRow,
        makeElement(
          "span",
          "account-meta",
          `${acc.match_count.toLocaleString()} matches · ${dateSpan} · Last sync ${formatDateTime(acc.imported_at)}`,
        ),
      );

      const syncBtn = makeButton("pill-button account-sync-btn", "SYNC ACCOUNT", () => {
        void this.handleCollectSingle(acc.riot_id, acc.routing_region);
      });
      syncBtn.disabled = running;

      card.append(info, syncBtn);
      list.append(card);
    }

    this.accountsHost.replaceChildren(list);
  }
}
