import asyncio
import ctypes
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx


class LCUUnavailableError(Exception):
    pass


@dataclass(frozen=True)
class LCUCredentials:
    port: int
    token: str


_cached_credentials: LCUCredentials | None = None
_shared_client: httpx.AsyncClient | None = None
_shared_client_loop: asyncio.AbstractEventLoop | None = None


def _windows_drive_roots() -> list[Path]:
    if os.name != "nt":
        return []
    drive_mask = ctypes.windll.kernel32.GetLogicalDrives()
    return [
        Path(f"{chr(ord('A') + index)}:\\")
        for index in range(26)
        if drive_mask & (1 << index)
    ]


def parse_lockfile(contents: str) -> LCUCredentials:
    parts = contents.strip().split(":")
    if len(parts) != 5:
        raise LCUUnavailableError("The LCU lockfile has an invalid format.")

    _, _, port_text, token, protocol = parts
    try:
        port = int(port_text)
    except ValueError as error:
        raise LCUUnavailableError("The LCU lockfile contains an invalid port.") from error

    if not 1 <= port <= 65535 or not token or protocol.lower() != "https":
        raise LCUUnavailableError("The LCU lockfile contains invalid connection details.")

    return LCUCredentials(port=port, token=token)


def find_lockfile_path() -> Path:
    configured_path = os.getenv("LCU_LOCKFILE")
    if configured_path:
        path = Path(configured_path)
        if path.is_file():
            return path
        raise LCUUnavailableError("The configured LCU lockfile was not found.")

    candidates: list[Path] = []
    for root in (os.getenv("PROGRAMFILES"), os.getenv("PROGRAMFILES(X86)")):
        if root:
            candidates.append(Path(root) / "Riot Games" / "League of Legends" / "lockfile")
    candidates.extend(
        root / "Riot Games" / "League of Legends" / "lockfile"
        for root in _windows_drive_roots()
    )
    candidates.append(Path("C:\\Riot Games\\League of Legends\\lockfile"))

    for path in dict.fromkeys(candidates):
        if path.is_file():
            return path

    raise LCUUnavailableError(
        "League of Legends is not running or its lockfile was not found. "
        "Set LCU_LOCKFILE if the game is installed in a custom location."
    )


def read_credentials(*, refresh: bool = False) -> LCUCredentials:
    global _cached_credentials
    if _cached_credentials is not None and not refresh:
        return _cached_credentials
    try:
        credentials = parse_lockfile(find_lockfile_path().read_text(encoding="utf-8"))
    except OSError as error:
        _cached_credentials = None
        raise LCUUnavailableError("The LCU lockfile could not be read.") from error
    _cached_credentials = credentials
    return credentials


def reset_cached_credentials() -> None:
    global _cached_credentials
    _cached_credentials = None


def _get_client() -> httpx.AsyncClient:
    global _shared_client, _shared_client_loop
    loop = asyncio.get_running_loop()
    if _shared_client is None or _shared_client.is_closed or _shared_client_loop is not loop:
        # Local LCU and Live Client endpoints on 127.0.0.1 use Riot's self-signed local cert.
        _shared_client = httpx.AsyncClient(timeout=3.0, verify=False)
        _shared_client_loop = loop
    return _shared_client


async def close_client() -> None:
    global _shared_client, _shared_client_loop
    if _shared_client is not None and not _shared_client.is_closed:
        await _shared_client.aclose()
    _shared_client = None
    _shared_client_loop = None


async def _get_json(url: str, auth: tuple[str, str] | None = None) -> Any:
    client = _get_client()
    try:
        response = await client.get(url, auth=auth)
    except httpx.TimeoutException as error:
        raise LCUUnavailableError("The local League API request timed out.") from error
    except httpx.RequestError as error:
        raise LCUUnavailableError("Could not connect to the local League API.") from error

    if response.status_code == 404:
        return None
    if response.is_error:
        raise LCUUnavailableError(
            f"The local League API returned HTTP {response.status_code}."
        )

    try:
        return response.json()
    except ValueError as error:
        raise LCUUnavailableError("The local League API returned invalid JSON.") from error


async def request_lcu(path: str) -> Any:
    used_cache = _cached_credentials is not None
    credentials = read_credentials()
    try:
        return await _get_json(
            f"https://127.0.0.1:{credentials.port}{path}",
            auth=("riot", credentials.token),
        )
    except LCUUnavailableError:
        if not used_cache:
            raise
        # The League client may have restarted on a new port/token; refresh lockfile once.
        credentials = read_credentials(refresh=True)
        return await _get_json(
            f"https://127.0.0.1:{credentials.port}{path}",
            auth=("riot", credentials.token),
        )


async def request_live_client(path: str) -> Any:
    return await _get_json(f"https://127.0.0.1:2999{path}")
