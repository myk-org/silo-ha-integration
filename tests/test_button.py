"""Tests for the Silo server buttons."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from . import data
from .const import INSTALLATION_ID


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _press(hass: HomeAssistant, key: str) -> None:
    entity_id = er.async_get(hass).async_get_entity_id(
        "button", "silo", f"{INSTALLATION_ID}:{key}"
    )
    assert entity_id is not None, f"button {key} is missing"
    await hass.services.async_call(
        "button", "press", {"entity_id": entity_id}, blocking=True
    )


def _button_entity_ids(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, Any]:
    """Map the button unique id suffixes of one entry to their entity ids."""
    registry = er.async_get(hass)
    prefix = f"{INSTALLATION_ID}:"
    return {
        reg_entry.unique_id.removeprefix(prefix): reg_entry.entity_id
        for reg_entry in er.async_entries_for_config_entry(registry, entry.entry_id)
        if reg_entry.domain == "button"
    }


async def test_create_backup_button_presses(
    hass: HomeAssistant, silo, mock_config_entry
):
    """The backup button triggers an on-demand backup and a refresh."""
    await _setup(hass, mock_config_entry)

    await _press(hass, "create_backup")

    assert silo.backup_calls == 1


async def test_create_backup_button_reports_failures(
    hass: HomeAssistant, silo, mock_config_entry
):
    """A refused backup becomes a Home Assistant error."""
    await _setup(hass, mock_config_entry)
    silo.backup_status = 500

    with pytest.raises(HomeAssistantError, match="Silo backup failed"):
        await _press(hass, "create_backup")


async def test_scan_library_buttons_follow_enabled_libraries(
    hass: HomeAssistant, silo, mock_config_entry
):
    """One scan button per enabled library; disabled ones are skipped."""
    silo.libraries = [
        data.library_payload(library_id="3", name="Movies"),
        data.library_payload(library_id="4", name="Series", enabled=False),
    ]
    await _setup(hass, mock_config_entry)

    buttons = _button_entity_ids(hass, mock_config_entry)
    assert sorted(key for key in buttons if key.startswith("scan_library")) == [
        "scan_library:3"
    ]

    await _press(hass, "scan_library:3")
    assert silo.scan_calls == [{"library_id": "3"}]


async def test_scan_library_button_reports_failures(
    hass: HomeAssistant, silo, mock_config_entry
):
    """A refused scan becomes a Home Assistant error."""
    silo.libraries = [data.library_payload(library_id="3", name="Movies")]
    await _setup(hass, mock_config_entry)
    silo.scan_status = 404

    with pytest.raises(HomeAssistantError, match="Silo refused the library scan"):
        await _press(hass, "scan_library:3")


async def test_new_libraries_gain_a_button_on_refresh(
    hass: HomeAssistant, silo, mock_config_entry
):
    """A library appearing after setup gets its button on the next poll."""
    silo.libraries = [data.library_payload(library_id="3", name="Movies")]
    await _setup(hass, mock_config_entry)
    assert sorted(
        key
        for key in _button_entity_ids(hass, mock_config_entry)
        if "scan_library" in key
    ) == ["scan_library:3"]

    silo.libraries.append(data.library_payload(library_id="4", name="Series"))
    coordinator = mock_config_entry.runtime_data.coordinator
    coordinator._fetched_at.clear()
    await coordinator.async_request_refresh()
    await hass.async_block_till_done()

    assert sorted(
        key
        for key in _button_entity_ids(hass, mock_config_entry)
        if "scan_library" in key
    ) == [
        "scan_library:3",
        "scan_library:4",
    ]
