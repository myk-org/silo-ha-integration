"""Diagnostics support for the Silo integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_API_KEY, CONF_REALTIME_API_KEY, CONF_URL, CONF_VERIFY_SSL

TO_REDACT = {CONF_API_KEY, CONF_REALTIME_API_KEY}
TO_REDACT_BACKUP = {"key_check", "location", "path", "secret", "password", "token"}
TO_REDACT_SESSION = {
    "client_ip",
    "username",
    "profile_name",
    "poster_url",
    "session_id",
    "device_id",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry, with the API key redacted."""
    runtime = entry.runtime_data
    coordinator = runtime.coordinator
    data = coordinator.data
    return {
        "entry": {
            CONF_URL: entry.data.get(CONF_URL),
            CONF_VERIFY_SSL: entry.data.get(CONF_VERIFY_SSL),
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "server": asdict(runtime.server),
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "update_interval": str(coordinator.update_interval),
            "command_actions": sorted(data.command_actions) if data else [],
            "sensors_enabled": coordinator.sensors_enabled,
            "ws_connected": data.ws_connected if data else coordinator.ws_connected,
        },
        "stats": dict(data.stats) if data and data.stats else None,
        "request_counts": (
            dict(data.request_counts) if data and data.request_counts else None
        ),
        "server_status": (
            dict(data.server_status) if data and data.server_status else None
        ),
        "autoscan_status": (
            dict(data.autoscan_status) if data and data.autoscan_status else None
        ),
        "backups": (
            async_redact_data(dict(data.backups), TO_REDACT_BACKUP)
            if data and data.backups
            else None
        ),
        "libraries_count": len(data.libraries) if data else 0,
        "devices_count": len(data.devices_by_id) if data else 0,
        "sessions": [
            async_redact_data(dict(session.raw), TO_REDACT_SESSION)
            for session in data.sessions
        ]
        if data
        else [],
    }
