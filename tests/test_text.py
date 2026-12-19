"""Message text input tests."""

from __future__ import annotations

from typing import Any

from custom_components.silo.const import DOMAIN
from custom_components.silo.models import SiloSession
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from . import data
from .const import INSTALLATION_ID

WEB_KEY = "v1:7:silo_web:macos"
TV_KEY = "v1:8:silo:appletv"


async def _setup(hass, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _refresh(hass, entry: MockConfigEntry) -> None:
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


def _text_entity_id(hass, key: str) -> str | None:
    """Return the registered entity id of one client's message box."""
    return er.async_get(hass).async_get_entity_id(
        "text", DOMAIN, f"{INSTALLATION_ID}:send_message:{key}"
    )


async def test_message_input_shares_the_player_device(hass, silo, mock_config_entry):
    """The message box is attached to the same client device as the player."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)

    key = _client_key(data.movie_session())
    registry = er.async_get(hass)
    player_id = registry.async_get_entity_id(
        "media_player", DOMAIN, f"{INSTALLATION_ID}:{key}"
    )
    text_id = _text_entity_id(hass, key)
    assert player_id is not None
    assert text_id is not None
    player_entry = registry.async_get(player_id)
    text_entry = registry.async_get(text_id)
    assert player_entry is not None
    assert text_entry is not None
    assert text_entry.device_id == player_entry.device_id


async def test_message_inputs_are_restored_for_registered_clients(
    hass, silo, mock_config_entry
):
    """Registered media_player and text keys come back, unavailable while idle."""
    mock_config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "media_player",
        DOMAIN,
        f"{INSTALLATION_ID}:{WEB_KEY}",
        suggested_object_id="silo_tristan",
        config_entry=mock_config_entry,
    )
    registry.async_get_or_create(
        "text",
        DOMAIN,
        f"{INSTALLATION_ID}:send_message:{TV_KEY}",
        suggested_object_id="silo_pauline_message",
        config_entry=mock_config_entry,
    )
    silo.sessions = []

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    tristan_id = _text_entity_id(hass, WEB_KEY)
    pauline_id = _text_entity_id(hass, TV_KEY)
    assert tristan_id is not None
    assert pauline_id is not None
    assert hass.states.get(tristan_id).state == "unavailable"
    assert hass.states.get(pauline_id).state == "unavailable"

    silo.sessions = [data.movie_session()]
    await _refresh(hass, mock_config_entry)
    assert hass.states.get(tristan_id).state == ""
    assert hass.states.get(pauline_id).state == "unavailable"


async def test_availability_requires_control_and_the_message_action(
    hass, silo, mock_config_entry
):
    """The box is usable only while a controllable session can receive messages."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)
    text_id = _text_entity_id(hass, _client_key(data.movie_session()))
    assert text_id is not None
    assert hass.states.get(text_id).state == ""

    silo.sessions = []
    await _refresh(hass, mock_config_entry)
    assert hass.states.get(text_id).state == "unavailable"

    silo.sessions = [data.movie_session(has_playback_control=False)]
    await _refresh(hass, mock_config_entry)
    assert hass.states.get(text_id).state == "unavailable"

    silo.actions = ["pause", "resume", "stop", "terminate"]
    silo.sessions = [data.movie_session()]
    await _refresh(hass, mock_config_entry)
    assert hass.states.get(text_id).state == "unavailable"

    silo.actions = list(data.DEFAULT_ACTIONS)
    silo.sessions = [data.movie_session()]
    await _refresh(hass, mock_config_entry)
    assert hass.states.get(text_id).state == ""


async def test_set_value_stores_the_draft_without_sending(
    hass, silo, mock_config_entry
):
    """Typing text only stores the draft; the send button dispatches it."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)
    text_id = _text_entity_id(hass, _client_key(data.movie_session()))
    assert text_id is not None

    await hass.services.async_call(
        "text",
        "set_value",
        {"entity_id": text_id, "value": "Le film reprend dans 5 minutes."},
        blocking=True,
    )

    assert silo.command_calls == []
    assert hass.states.get(text_id).state == "Le film reprend dans 5 minutes."

    # Clearing the box clears the draft.
    await hass.services.async_call(
        "text", "set_value", {"entity_id": text_id, "value": ""}, blocking=True
    )
    assert hass.states.get(text_id).state == ""
