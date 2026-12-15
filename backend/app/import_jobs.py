import threading
from datetime import datetime, timezone
from typing import Any

from app.history import HistoryDatabaseError, database_connection, get_accounts
from app.riot_import import (
    ROUTING_REGIONS,
    ImportCancelledError,
    RiotApiError,
    import_history,
    parse_riot_id,
)

MAX_RECENT_EVENTS = 15


class ImportConflictError(Exception):
    pass


class ImportJobManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel_event: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = self._idle_state()

    @staticmethod
    def _idle_state() -> dict[str, Any]:
        return {
            "status": "idle",
            "mode": None,
            "current_account": None,
            "account_index": 0,
            "accounts_total": 0,
            "imported_this_run": 0,
            "unavailable_this_run": 0,
            "total_stored": 0,
            "message": None,
            "error": None,
            "started_at": None,
            "finished_at": None,
            "recent_events": [],
        }

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                **self._state,
                "recent_events": list(self._state["recent_events"]),
            }

    def _append_event_locked(self, text: str) -> None:
        events: list[str] = self._state["recent_events"]
        events.append(text)
        if len(events) > MAX_RECENT_EVENTS:
            del events[:-MAX_RECENT_EVENTS]

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if self._state["status"] == "running" and self._cancel_event is not None:
                self._cancel_event.set()
                self._state["message"] = "Stopping after current request..."
                self._append_event_locked("Stop requested; already-downloaded matches remain saved.")
            return {
                **self._state,
                "recent_events": list(self._state["recent_events"]),
            }

    def start_job(
        self,
        *,
        api_key: str,
        riot_id: str | None = None,
        region: str | None = None,
        full: bool = False,
        years: int = 5,
    ) -> dict[str, Any]:
        clean_key = api_key.strip()
        if not clean_key:
            raise RiotApiError("Enter a valid Riot API key to collect data.")

        targets: list[tuple[str, str, str | None]] = []
        if riot_id:
            parse_riot_id(riot_id)
            if not region or region not in ROUTING_REGIONS:
                raise RiotApiError(
                    f"Select a valid Riot routing region ({', '.join(ROUTING_REGIONS)})."
                )
            targets.append((riot_id.strip(), region, None))
            mode = "single_account"
        else:
            with database_connection() as connection:
                stored = get_accounts(connection)
            if not stored:
                raise RiotApiError("No accounts are stored yet. Add an account first.")
            for acc in stored:
                lcu_puuid = acc.get("lcu_puuid")
                targets.append(
                    (
                        str(acc["riot_id"]),
                        str(acc["routing_region"]),
                        lcu_puuid if isinstance(lcu_puuid, str) and lcu_puuid else None,
                    )
                )
            mode = "all_accounts"

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise ImportConflictError("A match import is already running.")

            cancel_event = threading.Event()
            self._cancel_event = cancel_event
            self._state = {
                "status": "running",
                "mode": mode,
                "current_account": targets[0][0],
                "account_index": 1,
                "accounts_total": len(targets),
                "imported_this_run": 0,
                "unavailable_this_run": 0,
                "total_stored": 0,
                "message": f"Starting import for {targets[0][0]}...",
                "error": None,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "finished_at": None,
                "recent_events": [f"Queued {len(targets)} account(s) for {'full rescan' if full else 'sync'}."],
            }

            thread = threading.Thread(
                target=self._run_worker,
                args=(targets, clean_key, full, years, cancel_event),
                daemon=True,
                name="riot-history-importer",
            )
            self._thread = thread
            thread.start()
            return {
                **self._state,
                "recent_events": list(self._state["recent_events"]),
            }

    def _run_worker(
        self,
        targets: list[tuple[str, str, str | None]],
        api_key: str,
        full: bool,
        years: int,
        cancel_event: threading.Event,
    ) -> None:
        cumulative_imported = 0
        cumulative_unavailable = 0

        try:
            for index, (target_riot_id, target_region, lcu_puuid) in enumerate(targets, start=1):
                with self._lock:
                    self._state["account_index"] = index
                    self._state["current_account"] = target_riot_id
                    self._state["message"] = f"Resolving {target_riot_id} ({target_region})..."

                def handle_progress(event: dict[str, Any]) -> None:
                    kind = event.get("event")
                    acc_imported = int(event.get("imported") or 0)
                    acc_unavail = int(event.get("unavailable") or 0)
                    total_stored = int(event.get("total_stored") or 0)
                    acc_name = str(event.get("riot_id") or target_riot_id)
                    with self._lock:
                        self._state["current_account"] = acc_name
                        self._state["imported_this_run"] = cumulative_imported + acc_imported
                        self._state["unavailable_this_run"] = cumulative_unavailable + acc_unavail
                        self._state["total_stored"] = total_stored
                        if kind == "account_started":
                            mode_text = str(event.get("mode") or "sync")
                            msg = f"Started {mode_text} for {acc_name} ({total_stored:,} matches already stored)."
                            self._state["message"] = msg
                            self._append_event_locked(msg)
                        elif kind == "match_imported":
                            self._state["message"] = (
                                f"Importing {acc_name}: +{acc_imported} new "
                                f"({total_stored:,} total in DB)"
                            )
                            if acc_imported == 1 or acc_imported % 25 == 0:
                                self._append_event_locked(
                                    f"{acc_name}: saved {acc_imported} new match(es) ({total_stored:,} total)."
                                )
                        elif kind == "match_skipped":
                            self._append_event_locked(
                                f"{acc_name}: skipped unavailable match {event.get('match_id')}."
                            )
                        elif kind == "account_finished":
                            msg = f"Finished {acc_name}: +{acc_imported} new match(es)."
                            self._state["message"] = msg
                            self._append_event_locked(msg)

                imported, unavailable = import_history(
                    target_riot_id,
                    target_region,
                    years=years,
                    full=full,
                    lcu_puuid=lcu_puuid,
                    api_key=api_key,
                    cancel_event=cancel_event,
                    on_progress=handle_progress,
                )
                cumulative_imported += imported
                cumulative_unavailable += unavailable

            with self._lock:
                self._state["status"] = "completed"
                self._state["current_account"] = None
                self._state["imported_this_run"] = cumulative_imported
                self._state["unavailable_this_run"] = cumulative_unavailable
                self._state["message"] = (
                    f"Sync complete: added {cumulative_imported} new match(es) across {len(targets)} account(s)."
                )
                self._state["finished_at"] = datetime.now(timezone.utc).isoformat()
                self._append_event_locked(self._state["message"])
        except ImportCancelledError:
            with self._lock:
                self._state["status"] = "stopped"
                self._state["message"] = (
                    f"Import paused ({self._state['imported_this_run']} new match(es) saved). "
                    "You can resume anytime."
                )
                self._state["finished_at"] = datetime.now(timezone.utc).isoformat()
                self._append_event_locked(self._state["message"])
        except (RiotApiError, HistoryDatabaseError) as error:
            with self._lock:
                self._state["status"] = "failed"
                self._state["error"] = str(error)
                self._state["message"] = f"Import failed: {error}"
                self._state["finished_at"] = datetime.now(timezone.utc).isoformat()
                self._append_event_locked(self._state["message"])
        except Exception:
            with self._lock:
                self._state["status"] = "failed"
                self._state["error"] = "An unexpected error occurred during import."
                self._state["message"] = "Import failed unexpectedly."
                self._state["finished_at"] = datetime.now(timezone.utc).isoformat()
                self._append_event_locked(self._state["message"])
        finally:
            # Drop any reference to the key on this stack frame once done.
            api_key = ""


import_job_manager = ImportJobManager()
