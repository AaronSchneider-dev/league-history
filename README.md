# league-history

See whether you have played with or against anyone in your current League of
Legends loading screen or live match, then inspect every past match and full
scoreboard.

- **Match history import** uses **only Riot's public API** (`Account-V1` +
  `Match-V5`) and saves everything into a local SQLite database. The League
  client does **not** need to be running during import.
- **Loading screen & live lookups** use your local League client (LCU gameflow
  session during loading screen, Live Client Data once in game) against your
  local SQLite database — so **no Riot API key is needed** once your history is
  imported.

## Quick update (sync all saved accounts)

Once your accounts have been imported at least once, you can sync new games for
**all** stored accounts with a single command from `D:\League_history`:

```powershell
cd D:\League_history
.\update
```

It will prompt securely for your temporary Riot API key (input hidden, never
saved to disk or terminal history) and incrementally fetch only newly played
matches across every account in your database.

To add a brand-new account:

```powershell
.\update --riot-id "GameName#TagLine" --region europe
```

## Import your history (Riot API only)

You only need a temporary Riot API key (such as a 24-hour development key or a
personal key) when importing or syncing new matches into SQLite.

In PowerShell, set the key in the current terminal only so it is never saved in
command history or source files:

```powershell
cd D:\League_history\backend
$key = Read-Host "Riot API key" -AsSecureString
$env:RIOT_API_KEY = [System.Net.NetworkCredential]::new("", $key).Password
$riotId = Read-Host "Riot ID (GameName#TagLine)"
$region = Read-Host "Riot routing region (americas, asia, europe, sea)"
try {
    .\.venv\Scripts\python.exe -m app.riot_import --riot-id $riotId --region $region
} finally {
    Remove-Item Env:RIOT_API_KEY -ErrorAction SilentlyContinue
    Remove-Variable key -ErrorAction SilentlyContinue
}
```

Notes on the importer:
- Choose the routing region for your server: `europe` (EUW/EUNE/TR/RU),
  `americas` (NA/BR/LAN/LAS), `asia` (KR/JP), or `sea` (OCE/SEA). `Account-V1`
  automatically routes `sea` lookups through `asia`.
- Riot's `Match-V5` API retains roughly **2 years** of rolling match history
  (not 5), so the first import downloads everything Riot still holds—sliding
  `endTime` windows automatically to get past Riot's ~1,000-match offset cap.
  From that point on, your local SQLite database preserves matches indefinitely.
- Every match is committed as it downloads, so if your key expires or you press
  `Ctrl+C`, rerun the same command later to resume without re-downloading saved
  matches.
- You can import **multiple accounts** into the same database—either run the
  command once per account, or repeat `--riot-id` (for example:
  `--riot-id "Account1#EUW" --riot-id "Account2#EUW"`). Live lookups combine
  history across all your imported accounts and show which account played each
  past match.
- After an initial complete import, rerunning the command later with a fresh
  key runs in **incremental mode** per account (stopping once it hits
  already-saved matches) and handles Riot's per-key encrypted PUUID rotation
  automatically. Pass `--full` to force a full rescan.
- Requests are paced 1.25 seconds apart to stay below development/personal key
  rate limits (`100 req / 2 min`); 2,000 matches take roughly 42 minutes.

Match data is stored in
`%LOCALAPPDATA%\LeagueHistory\riot-match-history.sqlite3` (override with
`LEAGUE_HISTORY_DB`).

## Start the backend

No Riot API key is required once your history is imported:

```powershell
cd D:\League_history\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

The backend only reads roster data during `GameStart` (loading screen via LCU
`/lol-gameflow/v1/session`) and `InProgress` (Live Client Data port `2999`,
falling back to LCU session until port `2999` opens). Champion select is never
read.

The LCU lockfile is discovered automatically; set `LCU_LOCKFILE` if League is
installed in a custom directory.

Available endpoints:

- `GET /api/health`
- `GET /api/current-game`
- `GET /api/accounts`
- `GET /api/history/frequent-players`
- `GET /api/history/players/{riot_id}`
- `GET /api/history/matches/{match_id}`
- `GET /api/import/status`
- `POST /api/import/start`
- `POST /api/import/stop`

## Start the frontend

Keep the backend running in its own terminal, then open a second PowerShell
terminal:

```powershell
cd D:\League_history\frontend
npm.cmd install
npm.cmd run dev
```

`npm.cmd` avoids PowerShell's script execution policy blocking `npm.ps1`. Open
the Vite URL (usually `http://localhost:5173`):

- **Live Match (`#live`):** Turn on **Auto-Watch** or click **Get Current Match** once your loading screen starts.
- **Frequent Players (`#players`):** Sortable, filterable table of everyone you've played 5+ (or any threshold) games with and against, with win-rate bars and click-through match history.
- **Accounts & Sync (`#accounts`):** View tracked accounts, add new accounts, paste a temporary Riot API key (memory-only, never stored), and click **Collect Data** with live progress and a Stop/Pause button.

## Tests

```powershell
cd D:\League_history\backend
.\.venv\Scripts\python.exe -m pytest
```
