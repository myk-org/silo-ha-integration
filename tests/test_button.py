"""Tests for the Silo server buttons."""

from __future__ import annotations

from typing import Any

import pytest
from custom_components.silo.models import SiloSession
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


async def _refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Poll once, outside the cached TTL and capability windows."""
    coordinator = entry.runtime_data.coordinator
    coordinator._fetched_at.clear()
    coordinator._capabilities_at = 0.0
    await coordinator.async_refresh()
    await hass.async_block_till_done()


def _client_key(payload: dict[str, Any]) -> str:
    """Return the client key a session payload would own."""
    session = SiloSession.from_payload(payload)
    assert session is not None
    return session.client_key


def _button_entity_id(hass: HomeAssistant, key: str) -> str:
    """Return the registered entity id of one button, by unique id suffix."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "button", "silo", f"{INSTALLATION_ID}:{key}"
    )
    assert entity_id is not None, f"button {key} is missing"
    return entity_id


def _text_entity_id(hass: HomeAssistant, key: str) -> str:
    """Return the registered entity id of one client's message box."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "text", "silo", f"{INSTALLATION_ID}:send_message:{key}"
    )
    assert entity_id is not None, f"text box for {key} is missing"
    return entity_id


def _entity_state(hass: HomeAssistant, entity_id: str) -> str:
    """Return the state string of one entity, which must exist."""
    state = hass.states.get(entity_id)
    assert state is not None
    return str(state.state)


async def _press(hass: HomeAssistant, key: str) -> None:
    await hass.services.async_call(
        "button", "press", {"entity_id": _button_entity_id(hass, key)}, blocking=True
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


async def test_send_message_button_sends_the_draft_and_clears_it(
    hass: HomeAssistant, silo, mock_config_entry
):
    """Pressing send dispatches the drafted message and empties the box."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)
    key = _client_key(data.movie_session())
    text_id = _text_entity_id(hass, key)
    await hass.services.async_call(
        "text",
        "set_value",
        {"entity_id": text_id, "value": "  Le film reprend dans 5 minutes.  "},
        blocking=True,
    )

    await _press(hass, f"send_message_button:{key}")
    await hass.async_block_till_done()

    action, payload = silo.command_calls[0]
    assert action == "message"
    assert payload["message"] == "Le film reprend dans 5 minutes."
    assert _entity_state(hass, text_id) == ""


@pytest.mark.parametrize("draft", ["", "   "])
async def test_send_message_button_refuses_an_empty_draft(
    hass: HomeAssistant, silo, mock_config_entry, draft
):
    """Pressing send without a usable draft is an error, and nothing is sent."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)
    key = _client_key(data.movie_session())
    if draft:
        await hass.services.async_call(
            "text",
            "set_value",
            {"entity_id": _text_entity_id(hass, key), "value": draft},
            blocking=True,
        )

    with pytest.raises(HomeAssistantError, match="enter a message"):
        await _press(hass, f"send_message_button:{key}")
    await hass.async_block_till_done()

    assert silo.command_calls == []


async def test_send_message_button_requires_control_and_the_action(
    hass: HomeAssistant, silo, mock_config_entry
):
    """The send button tracks the message action and playback control."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)
    button_id = _button_entity_id(
        hass, f"send_message_button:{_client_key(data.movie_session())}"
    )
    assert hass.states.get(button_id) is not None
    assert _entity_state(hass, button_id) == "unknown"

    silo.sessions = []
    await _refresh(hass, mock_config_entry)
    assert _entity_state(hass, button_id) == "unavailable"

    silo.sessions = [data.movie_session(has_playback_control=False)]
    await _refresh(hass, mock_config_entry)
    assert _entity_state(hass, button_id) == "unavailable"

    silo.actions = ["pause", "resume", "stop", "terminate"]
    silo.sessions = [data.movie_session()]
    await _refresh(hass, mock_config_entry)
    assert _entity_state(hass, button_id) == "unavailable"

    silo.actions = list(data.DEFAULT_ACTIONS)
    await _refresh(hass, mock_config_entry)
    assert _entity_state(hass, button_id) == "unknown"


async def test_terminate_button_is_bound_to_the_player_device(
    hass: HomeAssistant, silo, mock_config_entry
):
    """The terminate button shares the playback client's device."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)
    key = _client_key(data.movie_session())
    registry = er.async_get(hass)
    player_id = registry.async_get_entity_id(
        "media_player", "silo", f"{INSTALLATION_ID}:{key}"
    )
    assert player_id is not None
    player_entry = registry.async_get(player_id)
    assert player_entry is not None
    button_entry = registry.async_get(
        _button_entity_id(hass, f"terminate_session:{key}")
    )
    assert button_entry is not None
    assert button_entry.device_id == player_entry.device_id


async def test_terminate_button_requires_the_action_and_a_session(
    hass: HomeAssistant, silo, mock_config_entry
):
    """The terminate button tracks the terminate action and the live session."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)
    button_id = _button_entity_id(
        hass, f"terminate_session:{_client_key(data.movie_session())}"
    )
    assert hass.states.get(button_id) is not None
    assert _entity_state(hass, button_id) == "unknown"

    silo.sessions = []
    await _refresh(hass, mock_config_entry)
    assert _entity_state(hass, button_id) == "unavailable"

    silo.actions = ["pause", "resume", "stop", "message"]
    silo.sessions = [data.movie_session()]
    await _refresh(hass, mock_config_entry)
    assert _entity_state(hass, button_id) == "unavailable"

    silo.actions = list(data.DEFAULT_ACTIONS)
    await _refresh(hass, mock_config_entry)
    assert _entity_state(hass, button_id) == "unknown"


async def test_terminate_button_terminates_the_session(
    hass: HomeAssistant, silo, mock_config_entry
):
    """Pressing terminate dispatches the terminate command."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)

    await _press(hass, f"terminate_session:{_client_key(data.movie_session())}")
    await hass.async_block_till_done()

    action, payload = silo.command_calls[0]
    assert action == "terminate"
    assert payload["reason"] == "Home Assistant"
