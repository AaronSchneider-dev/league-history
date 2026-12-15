import argparse
import asyncio
import getpass
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

from app.history import (
    HistoryDatabaseError,
    connect_database,
    finish_import,
    get_account,
    get_accounts,
    get_existing_match_ids,
    get_match_creation_seconds,
    get_skipped_match_ids,
    initialize_database,
    record_skipped_match,
    save_account,
    save_match,
)
from app.lcu import LCUUnavailableError, request_lcu

ROUTING_REGIONS = ("americas", "asia", "europe", "sea")
MATCH_ID_PAGE_SIZE = 100
MAX_OFFSET_BEFORE_WINDOW_SHIFT = 900
REQUEST_INTERVAL_SECONDS = 1.25
MAX_RATE_LIMIT_RETRIES = 5
MAX_TRANSIENT_RETRIES = 4
TRANSIENT_STATUS_CODES = {500, 502, 503, 504}

logger = logging.getLogger(__name__)


class RiotApiError(Exception):
    pass


class ImportCancelledError(Exception):
    pass


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ImportCancelledError("Import stopped by user.")


def _interruptible_sleep(seconds: float, cancel_event: threading.Event | None) -> None:
    if seconds <= 0:
        return
    if cancel_event is None:
        time.sleep(seconds)
    elif cancel_event.wait(seconds):
        raise ImportCancelledError("Import stopped by user.")


class RequestPacer:
    def __init__(self, interval_seconds: float = REQUEST_INTERVAL_SECONDS) -> None:
        self._interval = interval_seconds
        self._last_request: float | None = None

    def wait(self, cancel_event: threading.Event | None = None) -> None:
        _check_cancelled(cancel_event)
        if self._last_request is not None:
            elapsed = time.monotonic() - self._last_request
            delay = self._interval - elapsed
            if delay > 0:
                _interruptible_sleep(delay, cancel_event)
        self._last_request = time.monotonic()


def parse_riot_id(riot_id: str) -> tuple[str, str]:
    cleaned = riot_id.strip()
    if "#" not in cleaned:
        raise RiotApiError("Riot ID must be in 'GameName#TagLine' format (for example: Faker#KR1).")
    game_name, tag_line = cleaned.rsplit("#", 1)
    game_name = game_name.strip()
    tag_line = tag_line.strip()
    if not game_name or not tag_line:
        raise RiotApiError("Riot ID must include both a game name and tag line (GameName#TagLine).")
    return game_name, tag_line


def _account_routing_region(region: str) -> str:
    # Riot Account-V1 only supports americas, asia, and europe (SEA accounts route via asia).
    return "asia" if region == "sea" else region


def _lcu_riot_id(account: dict[str, Any]) -> str | None:
    direct_id = account.get("riotId")
    if isinstance(direct_id, str) and "#" in direct_id:
        return direct_id.strip()
    game_name = account.get("gameName") or account.get("riotIdGameName")
    tag_line = account.get("tagLine") or account.get("riotIdTagLine") or account.get("riotIdTagline")
    if isinstance(game_name, str) and isinstance(tag_line, str):
        clean_name = game_name.strip()
        clean_tag = tag_line.strip()
        if clean_name and clean_tag:
            return f"{clean_name}#{clean_tag}"
    return None


def _cutoff_seconds(years: int) -> int:
    now = datetime.now(timezone.utc)
    try:
        cutoff = now.replace(year=now.year - years)
    except ValueError:
        cutoff = now.replace(year=now.year - years, day=28)
    return int(cutoff.timestamp())


def _creation_seconds_from_payload(payload: dict[str, Any]) -> int | None:
    info = payload.get("info")
    if not isinstance(info, dict):
        return None
    raw_creation = info.get("gameCreation")
    if not isinstance(raw_creation, (int, float)):
        return None
    creation = int(raw_creation)
    return creation // 1000 if creation > 10_000_000_000 else creation


def _get_json(
    client: httpx.Client,
    pacer: RequestPacer,
    url: str,
    params: dict[str, int] | None = None,
    cancel_event: threading.Event | None = None,
) -> Any:
    rate_limit_retries = 0
    transient_retries = 0

    while True:
        _check_cancelled(cancel_event)
        if cancel_event is None:
            pacer.wait()
        else:
            pacer.wait(cancel_event)
        try:
            response = client.get(url, params=params)
        except httpx.RequestError as error:
            if transient_retries >= MAX_TRANSIENT_RETRIES:
                raise RiotApiError("Could not connect to Riot's API after multiple retries.") from error
            transient_retries += 1
            delay = float(2**transient_retries)
            logger.warning("Network error calling Riot API (%s); retrying in %.0fs.", error, delay)
            _interruptible_sleep(delay, cancel_event)
            continue

        if response.status_code == 429:
            if rate_limit_retries >= MAX_RATE_LIMIT_RETRIES:
                raise RiotApiError("Riot rate-limited the import too many times; try again later.")
            rate_limit_retries += 1
            retry_after = response.headers.get("Retry-After", "2")
            try:
                delay = max(float(retry_after), 1.0)
            except ValueError:
                delay = 2.0
            logger.warning("Rate limited by Riot API (HTTP 429); sleeping %.1fs.", delay)
            _interruptible_sleep(delay, cancel_event)
            continue

        if response.status_code in TRANSIENT_STATUS_CODES:
            if transient_retries >= MAX_TRANSIENT_RETRIES:
                raise RiotApiError(f"Riot API returned HTTP {response.status_code} repeatedly.")
            transient_retries += 1
            delay = float(2**transient_retries)
            logger.warning(
                "Transient Riot API error HTTP %s; retrying in %.0fs.",
                response.status_code,
                delay,
            )
            _interruptible_sleep(delay, cancel_event)
            continue

        if response.status_code in {401, 403}:
            raise RiotApiError(
                "Riot rejected the API key. Check that RIOT_API_KEY is set and still valid."
            )
        if response.status_code == 404:
            return None
        if response.is_error:
            raise RiotApiError(f"Riot API returned HTTP {response.status_code}.")
        try:
            return response.json()
        except ValueError as error:
            raise RiotApiError("Riot returned an invalid JSON response.") from error


def resolve_riot_account(
    client: httpx.Client,
    pacer: RequestPacer,
    riot_id: str,
    region: str,
    cancel_event: threading.Event | None = None,
) -> tuple[str, str]:
    game_name, tag_line = parse_riot_id(riot_id)
    account_region = _account_routing_region(region)
    url = (
        f"https://{account_region}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/"
        f"{quote(game_name, safe='')}/{quote(tag_line, safe='')}"
    )
    payload = _get_json(client, pacer, url, cancel_event=cancel_event)
    if payload is None:
        raise RiotApiError(
            f"Riot account '{game_name}#{tag_line}' was not found. Check the spelling and tagline."
        )
    if not isinstance(payload, dict):
        raise RiotApiError("Riot Account-V1 returned an unexpected response.")
    puuid = payload.get("puuid")
    if not isinstance(puuid, str) or not puuid:
        raise RiotApiError("Riot Account-V1 did not return a valid PUUID.")
    canonical_name = str(payload.get("gameName") or game_name).strip()
    canonical_tag = str(payload.get("tagLine") or tag_line).strip()
    return puuid, f"{canonical_name}#{canonical_tag}"


def import_history(
    riot_id: str,
    region: str,
    years: int = 5,
    *,
    full: bool = False,
    lcu_puuid: str | None = None,
    api_key: str | None = None,
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[int, int]:
    resolved_key = (api_key if api_key is not None else os.getenv("RIOT_API_KEY") or "").strip()
    if not resolved_key:
        raise RiotApiError("RIOT_API_KEY is not set.")
    if region not in ROUTING_REGIONS:
        raise RiotApiError(f"Unsupported Riot routing region: {region}")
    if years < 1:
        raise RiotApiError("The lookback must be at least one year.")
    parse_riot_id(riot_id)

    def emit(event: str, **data: Any) -> None:
        if on_progress is not None:
            on_progress({"event": event, **data})

    if years > 2:
        logger.info(
            "Note: Riot Match-V5 typically retains ~2 years of history. "
            "All available matches will be imported and preserved locally going forward."
        )

    pacer = RequestPacer()
    cutoff = _cutoff_seconds(years)
    imported = 0
    unavailable = 0

    with httpx.Client(
        headers={"X-Riot-Token": resolved_key},
        timeout=httpx.Timeout(30.0),
    ) as client:
        puuid, canonical_riot_id = resolve_riot_account(
            client, pacer, riot_id, region, cancel_event=cancel_event
        )

        connection = connect_database()
        try:
            initialize_database(connection)
            existing_account = get_account(
                connection,
                puuid=puuid,
                riot_id=canonical_riot_id,
                lcu_puuid=lcu_puuid,
            )
            incremental = bool(
                not full
                and existing_account is not None
                and existing_account.get("import_complete")
            )
            account_id = save_account(
                connection,
                puuid,
                canonical_riot_id,
                region,
                lcu_puuid=lcu_puuid,
                reset_complete=full,
            )

            existing_ids = get_existing_match_ids(connection)
            skipped_ids = get_skipped_match_ids(connection)
            mode_label = "incremental sync" if incremental else f"full backfill (up to {years}y)"
            logger.info(
                "Starting %s for %s (%s). %d matches already stored.",
                mode_label,
                canonical_riot_id,
                region,
                len(existing_ids),
            )
            emit(
                "account_started",
                riot_id=canonical_riot_id,
                region=region,
                mode=mode_label,
                imported=0,
                unavailable=0,
                total_stored=len(existing_ids),
            )

            base_url = f"https://{region}.api.riotgames.com"
            ids_url = (
                f"{base_url}/lol/match/v5/matches/by-puuid/"
                f"{quote(puuid, safe='')}/ids"
            )
            match_base_url = f"{base_url}/lol/match/v5/matches"

            start = 0
            end_time: int | None = None
            seen_in_run: set[str] = set()

            while True:
                _check_cancelled(cancel_event)
                params: dict[str, int] = {
                    "start": start,
                    "count": MATCH_ID_PAGE_SIZE,
                    "startTime": cutoff,
                }
                if end_time is not None:
                    params["endTime"] = end_time

                page = _get_json(client, pacer, ids_url, params, cancel_event=cancel_event)
                if not isinstance(page, list):
                    raise RiotApiError("Riot returned an invalid match-ID page.")
                if not page:
                    break

                page_ids = [str(value) for value in page]
                if all(match_id in seen_in_run for match_id in page_ids):
                    break
                seen_in_run.update(page_ids)

                all_known_in_page = True
                page_oldest_sec: int | None = None

                for match_id in page_ids:
                    _check_cancelled(cancel_event)
                    if match_id in existing_ids:
                        known_creation = get_match_creation_seconds(connection, match_id)
                        if known_creation is not None and (
                            page_oldest_sec is None or known_creation < page_oldest_sec
                        ):
                            page_oldest_sec = known_creation
                        continue
                    if match_id in skipped_ids:
                        continue

                    all_known_in_page = False
                    payload = _get_json(
                        client,
                        pacer,
                        f"{match_base_url}/{quote(match_id, safe='')}",
                        cancel_event=cancel_event,
                    )
                    if payload is None:
                        unavailable += 1
                        record_skipped_match(connection, match_id, "not_found")
                        skipped_ids.add(match_id)
                        logger.warning("Match details unavailable (404); recorded and skipped %s.", match_id)
                        emit(
                            "match_skipped",
                            riot_id=canonical_riot_id,
                            match_id=match_id,
                            imported=imported,
                            unavailable=unavailable,
                            total_stored=len(existing_ids),
                        )
                        continue
                    if not isinstance(payload, dict):
                        raise RiotApiError(f"Riot returned invalid data for match {match_id}.")

                    save_match(
                        connection,
                        match_id,
                        payload,
                        owner_puuid=puuid,
                        owner_account_id=account_id,
                    )
                    existing_ids.add(match_id)
                    imported += 1

                    creation_sec = _creation_seconds_from_payload(payload)
                    if creation_sec is not None and (
                        page_oldest_sec is None or creation_sec < page_oldest_sec
                    ):
                        page_oldest_sec = creation_sec

                    emit(
                        "match_imported",
                        riot_id=canonical_riot_id,
                        match_id=match_id,
                        imported=imported,
                        unavailable=unavailable,
                        total_stored=len(existing_ids),
                    )
                    if imported % 25 == 0:
                        logger.info(
                            "Imported %d new matches (%d total stored, %d unavailable).",
                            imported,
                            len(existing_ids),
                            unavailable,
                        )

                if incremental and all_known_in_page:
                    logger.info("Reached already-imported matches; stopping incremental sync.")
                    break

                # Always paginate backward via endTime (with start=0) rather than high `start`
                # offsets, because Riot Match-V5 caps `start` pagination and can return <100 IDs
                # on a page when custom/practice-tool matches are filtered out.
                if page_oldest_sec is not None:
                    next_end_time = (
                        page_oldest_sec - 1
                        if end_time is None
                        else min(page_oldest_sec, end_time) - 1
                    )
                    if next_end_time <= cutoff:
                        break
                    end_time = next_end_time
                    start = 0
                else:
                    if len(page) < MATCH_ID_PAGE_SIZE:
                        break
                    start += len(page)
                    if start >= MAX_OFFSET_BEFORE_WINDOW_SHIFT:
                        break

            finish_import(
                connection,
                complete=True,
                unavailable=unavailable,
                account_id=account_id,
            )
            total = len(existing_ids)
            logger.info(
                "Import finished: %d matches stored; %d added this run; %d unavailable this run.",
                total,
                imported,
                unavailable,
            )
            emit(
                "account_finished",
                riot_id=canonical_riot_id,
                imported=imported,
                unavailable=unavailable,
                total_stored=total,
            )
            return imported, unavailable
        finally:
            connection.close()


def update_all_accounts(
    *,
    years: int = 5,
    full: bool = False,
    api_key: str | None = None,
) -> list[tuple[str, int, int]]:
    connection = connect_database()
    try:
        initialize_database(connection)
        accounts = get_accounts(connection)
    finally:
        connection.close()

    if not accounts:
        raise RiotApiError(
            "No accounts are stored in the database yet. "
            'Import an account first with --riot-id "GameName#TagLine" --region <region>.'
        )

    results: list[tuple[str, int, int]] = []
    for account in accounts:
        riot_id = str(account["riot_id"])
        region = str(account["routing_region"])
        lcu_puuid = account.get("lcu_puuid")
        imported, unavailable = import_history(
            riot_id,
            region,
            years=years,
            full=full,
            lcu_puuid=lcu_puuid if isinstance(lcu_puuid, str) and lcu_puuid else None,
            api_key=api_key,
        )
        results.append((riot_id, imported, unavailable))
    return results


def _resolve_api_key() -> str:
    env_key = (os.getenv("RIOT_API_KEY") or "").strip()
    if env_key:
        return env_key
    if sys.stdin.isatty():
        entered = getpass.getpass("Riot API key (hidden, paste and press Enter): ").strip()
        if entered:
            return entered
    raise RiotApiError("RIOT_API_KEY is not set.")


def _detect_lcu_account() -> tuple[str, str | None]:
    account = asyncio.run(request_lcu("/lol-summoner/v1/current-summoner"))
    if not isinstance(account, dict):
        raise LCUUnavailableError("The League client did not return the current account.")
    riot_id = _lcu_riot_id(account)
    if not riot_id:
        raise LCUUnavailableError("The League client did not return a Riot ID (GameName#TagLine).")
    lcu_puuid = account.get("puuid")
    return riot_id, lcu_puuid if isinstance(lcu_puuid, str) and lcu_puuid else None


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(
        description=(
            "Import or update your League of Legends match history in the local SQLite database "
            "using Riot's public Account-V1 and Match-V5 APIs."
        )
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Incrementally sync every account already saved in your local database.",
    )
    parser.add_argument(
        "--riot-id",
        action="append",
        help="Your Riot ID in GameName#TagLine format (no League client needed). "
        "Repeat --riot-id to import or sync multiple accounts in one run. "
        "If omitted without --all, attempts to read the signed-in account from a running League client.",
    )
    parser.add_argument(
        "--region",
        choices=ROUTING_REGIONS,
        help="Riot regional routing value: americas, asia, europe, or sea "
        "(required unless --all is used).",
    )
    parser.add_argument("--years", type=int, default=5, help="Lookback window (default: 5 years).")
    parser.add_argument(
        "--full",
        action="store_true",
        help="Scan the entire lookback window instead of stopping at already-imported matches.",
    )
    args = parser.parse_args()

    try:
        if args.all:
            connection = connect_database()
            try:
                initialize_database(connection)
                stored = get_accounts(connection)
            finally:
                connection.close()
            if not stored:
                raise RiotApiError(
                    "No accounts are stored in the database yet. "
                    'Run with --riot-id "GameName#TagLine" --region <region> first.'
                )
            names = ", ".join(str(acc["riot_id"]) for acc in stored)
            logger.info("Updating %d stored accounts: %s", len(stored), names)
            api_key = _resolve_api_key()
            results = update_all_accounts(years=args.years, full=args.full, api_key=api_key)
            total_added = sum(imported for _, imported, _ in results)
            logger.info("All accounts updated (%d new matches added total).", total_added)
            return

        if not args.region:
            parser.error("--region is required unless --all is specified.")

        targets: list[tuple[str, str | None]] = []
        if args.riot_id:
            targets = [(riot_id, None) for riot_id in args.riot_id]
        else:
            try:
                detected_id, detected_lcu_puuid = _detect_lcu_account()
                logger.info("Detected signed-in Riot ID from League client: %s", detected_id)
                targets = [(detected_id, detected_lcu_puuid)]
            except LCUUnavailableError as error:
                parser.exit(
                    1,
                    f"Could not detect Riot ID automatically ({error}). "
                    'Pass --riot-id "GameName#TagLine" to import purely via the Riot API.\n',
                )
        api_key = _resolve_api_key()
        for riot_id, lcu_puuid in targets:
            import_history(
                riot_id,
                args.region,
                args.years,
                full=args.full,
                lcu_puuid=lcu_puuid,
                api_key=api_key,
            )
    except KeyboardInterrupt:
        parser.exit(130, "\nImport paused by user. Already-downloaded matches are saved; rerun to resume.\n")
    except (LCUUnavailableError, RiotApiError, HistoryDatabaseError) as error:
        parser.exit(1, f"Import failed: {error}\n")


if __name__ == "__main__":
    main()
