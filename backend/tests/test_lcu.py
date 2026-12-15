import asyncio

import pytest

from app import lcu
from app.lcu import LCUUnavailableError, parse_lockfile


def test_parse_lockfile_reads_port_and_token():
    credentials = parse_lockfile("LeagueClient:1234:54321:secret-token:https")

    assert credentials.port == 54321
    assert credentials.token == "secret-token"


@pytest.mark.parametrize(
    "contents",
    [
        "invalid",
        "LeagueClient:1234:not-a-port:token:https",
        "LeagueClient:1234:54321::https",
        "LeagueClient:1234:54321:token:http",
    ],
)
def test_parse_lockfile_rejects_invalid_connection_details(contents):
    with pytest.raises(LCUUnavailableError):
        parse_lockfile(contents)


def test_find_lockfile_path_checks_non_system_drive_roots(monkeypatch, tmp_path):
    monkeypatch.delenv("LCU_LOCKFILE", raising=False)
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "Program Files"))
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "Program Files (x86)"))
    lockfile = tmp_path / "Riot Games" / "League of Legends" / "lockfile"
    lockfile.parent.mkdir(parents=True)
    lockfile.write_text("lockfile")
    monkeypatch.setattr(lcu, "_windows_drive_roots", lambda: [tmp_path])

    assert lcu.find_lockfile_path() == lockfile


def test_request_lcu_refreshes_cached_credentials_after_client_restart(monkeypatch, tmp_path):
    lockfile = tmp_path / "lockfile"
    lockfile.write_text("LeagueClient:1234:11111:old-token:https", encoding="utf-8")
    monkeypatch.setenv("LCU_LOCKFILE", str(lockfile))
    lcu.reset_cached_credentials()

    # Prime cache with old port/token.
    assert lcu.read_credentials().port == 11111

    # Simulate client restart on a new port.
    lockfile.write_text("LeagueClient:5678:22222:new-token:https", encoding="utf-8")
    seen_urls: list[str] = []

    async def fake_get_json(url: str, auth=None):
        seen_urls.append(url)
        if ":11111" in url:
            raise LCUUnavailableError("Connection refused")
        assert auth == ("riot", "new-token")
        return "InProgress"

    monkeypatch.setattr(lcu, "_get_json", fake_get_json)

    result = asyncio.run(lcu.request_lcu("/lol-gameflow/v1/gameflow-phase"))

    assert result == "InProgress"
    assert len(seen_urls) == 2
    assert ":11111" in seen_urls[0]
    assert ":22222" in seen_urls[1]
    lcu.reset_cached_credentials()
