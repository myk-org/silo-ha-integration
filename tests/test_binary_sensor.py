"""Tests for the Silo server binary sensors."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from . import data
from .const import INSTALLATION_ID


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _binary_sensor_state(hass: HomeAssistant, key: str) -> Any:
    entity_id = er.async_get(hass).async_get_entity_id(
        "binary_sensor", "silo", f"{INSTALLATION_ID}:{key}"
    )
    assert entity_id is not None, f"binary sensor {key} is missing"
    state = hass.states.get(entity_id)
    assert state is not None
    return state


@pytest.mark.parametrize(
    ("restart_required", "expected"), [(False, "off"), (True, "on")]
)
async def test_restart_required(
    hass: HomeAssistant, silo, mock_config_entry, restart_required, expected
):
    """The server asks for a restart when its status says so."""
    silo.server_status = data.server_status_payload(restart_required=restart_required)
    await _setup(hass, mock_config_entry)

    assert _binary_sensor_state(hass, "restart_required").state == expected


@pytest.mark.parametrize(
    ("active_scans", "running_scans", "expected"),
    [
        (0, 0, "off"),
        (1, 0, "on"),
        (0, 2, "on"),
        (3, 4, "on"),
    ],
)
async def test_scanning(
    hass: HomeAssistant, silo, mock_config_entry, active_scans, running_scans, expected
):
    """Any active or running autoscan marks the server as scanning."""
    silo.autoscan_status = data.autoscan_status_payload(
        active_scans=active_scans, running_scans=running_scans
    )
    await _setup(hass, mock_config_entry)

    state = _binary_sensor_state(hass, "scanning")
    assert state.state == expected
    assert state.attributes["active_scans"] == active_scans
    assert state.attributes["running_scans"] == running_scans
    assert state.attributes["accepted_scans"] == 12
    assert state.attributes["latest_event_at"] == "2026-10-26T19:00:00.000Z"


async def test_scanning_is_unavailable_without_autoscan(
    hass: HomeAssistant, silo, mock_config_entry
):
    """A server without the autoscan scope reports no scanning state."""
    silo.autoscan_status = None
    await _setup(hass, mock_config_entry)

    assert _binary_sensor_state(hass, "scanning").state == "unavailable"


@pytest.mark.parametrize(
    ("postgres_ok", "redis_ok", "expected"),
    [
        (True, True, "off"),
        (False, True, "on"),
        (True, False, "on"),
        (False, False, "on"),
    ],
)
async def test_dependency_problem(
    hass: HomeAssistant, silo, mock_config_entry, postgres_ok, redis_ok, expected
):
    """A configured postgres or redis reporting ok=False is a problem."""
    silo.server_status = data.server_status_payload(
        postgres_ok=postgres_ok, redis_ok=redis_ok
    )
    await _setup(hass, mock_config_entry)

    state = _binary_sensor_state(hass, "dependency_problem")
    assert state.state == expected
    assert state.attributes["postgres_ok"] is postgres_ok
    assert state.attributes["redis_ok"] is redis_ok


async def test_unconfigured_dependencies_are_not_a_problem(
    hass: HomeAssistant, silo, mock_config_entry
):
    """An optional dependency the server does not use cannot be unhealthy."""
    silo.server_status = {
        "restart_required": False,
        "health": {
            "errors_24h": 0,
            "warnings_24h": 0,
            "postgres": {"configured": True, "ok": True, "latency_ms": 3},
            "redis": {"configured": False, "ok": False, "latency_ms": None},
        },
    }
    await _setup(hass, mock_config_entry)

    state = _binary_sensor_state(hass, "dependency_problem")
    assert state.state == "off"


@pytest.mark.parametrize(
    ("backups_overrides", "expected"),
    [
        ({}, "off"),
        ({"destination_available": False}, "on"),
        ({"last_status": "failed"}, "on"),
        ({"enabled": False, "destination_available": False}, "off"),
    ],
)
async def test_backup_problem(
    hass: HomeAssistant, silo, mock_config_entry, backups_overrides, expected
):
    """A failed destination or last run is a problem, once backups are on."""
    silo.backups = data.backups_payload(**backups_overrides)
    await _setup(hass, mock_config_entry)

    assert _binary_sensor_state(hass, "backup_problem").state == expected


async def test_backup_problem_is_unavailable_without_backups(
    hass: HomeAssistant, silo, mock_config_entry
):
    """A server without the backup scope reports no backup state."""
    silo.backups = None
    await _setup(hass, mock_config_entry)

    assert _binary_sensor_state(hass, "backup_problem").state == "unavailable"
