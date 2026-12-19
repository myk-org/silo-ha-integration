"""Diagnostics tests."""

from __future__ import annotations

import json

from custom_components.silo.const import CONF_API_KEY, CONF_REALTIME_API_KEY
from custom_components.silo.diagnostics import async_get_config_entry_diagnostics
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import data
from .const import INSTALLATION_ID, MOCK_API_KEY, MOCK_REALTIME_KEY


def _json(diagnostics: dict) -> str:
    """Render the diagnostics as the support package would export them."""
    return json.dumps(diagnostics, default=str)


async def test_diagnostics_redacts_the_key(
    hass: HomeAssistant, silo, mock_config_entry
):
    """Diagnostics expose the state but never the credential or PII."""
    silo.devices = [data.device_payload()]
    silo.libraries = [data.library_payload()]
    silo.sessions = [data.movie_session(device_id="front-room")]
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    mock_config_entry.runtime_data.coordinator.set_ws_connected(True)
    await hass.async_block_till_done()

    diagnostics = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert diagnostics["entry"]["data"][CONF_API_KEY] == "**REDACTED**"
    assert diagnostics["server"]["installation_id"] == INSTALLATION_ID
    exported_session = diagnostics["sessions"][0]
    for key in (
        "client_ip",
        "username",
        "profile_name",
        "poster_url",
        "session_id",
        "device_id",
    ):
        assert exported_session[key] == "**REDACTED**", key
    # Redaction stays targeted: the playback details travel as they are.
    assert exported_session["media_title"] == "Dune: Deuxième partie"
    assert diagnostics["coordinator"]["command_actions"] == [
        "message",
        "pause",
        "resume",
        "stop",
        "terminate",
    ]
    assert diagnostics["coordinator"]["ws_connected"] is True
    assert diagnostics["stats"]["total_movies"] == 800

    # The v0.4.0 operational documents and counts are exported.
    assert diagnostics["request_counts"] == data.request_counts_payload()
    assert diagnostics["server_status"] == data.server_status_payload()
    assert diagnostics["autoscan_status"] == data.autoscan_status_payload()
    assert diagnostics["libraries_count"] == 1
    assert diagnostics["devices_count"] == 1
    assert len(diagnostics["sessions"]) == 1

    # The backup document is exported with its sensitive fields redacted.
    backups = diagnostics["backups"]
    assert backups is not None
    assert backups["location"] == "**REDACTED**"
    assert backups["backup_count"] == 5

    # No credential leaks anywhere in the export.
    assert MOCK_API_KEY not in _json(diagnostics)


async def test_diagnostics_redacts_the_realtime_key(hass, silo, entry_factory):
    """The optional realtime key is redacted like the primary key."""
    entry = entry_factory(realtime_key=MOCK_REALTIME_KEY)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["entry"]["data"][CONF_REALTIME_API_KEY] == "**REDACTED**"
    assert MOCK_REALTIME_KEY not in _json(diagnostics)
    assert MOCK_API_KEY not in _json(diagnostics)


def test_redaction_helper_covers_the_key():
    """Guard: the key name used for redaction matches the entry data."""
    redacted = async_redact_data(
        {CONF_API_KEY: "sa_x"},  # pragma: allowlist secret
        {CONF_API_KEY},
    )
    assert CONF_API_KEY in redacted
