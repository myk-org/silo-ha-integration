"""Command and service tests."""

from __future__ import annotations

import pytest
from custom_components.silo.const import DOMAIN
from custom_components.silo.models import SiloSession
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify
from pytest_homeassistant_custom_component.common import MockConfigEntry

from . import data
from .const import INSTALLATION_ID


async def _setup(hass, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _entity_id(hass, username: str = "tristan") -> str:
    for entity_id in hass.states.async_entity_ids("media_player"):
        state = hass.states.get(entity_id)
        if state and state.attributes.get("username") == username:
            return entity_id
    raise AssertionError(f"no player for {username}")


@pytest.mark.parametrize(
    ("service", "action"),
    [
        ("media_pause", "pause"),
        ("media_play", "resume"),
        ("media_stop", "stop"),
    ],
)
async def test_transport_services_send_admin_commands(
    hass, silo, mock_config_entry, service, action
):
    """The transport services map onto sequenced administrator commands."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        "media_player", service, {"entity_id": _entity_id(hass)}, blocking=True
    )

    assert len(silo.command_calls) == 1
    sent_action, payload = silo.command_calls[0]
    assert sent_action == action
    assert payload["reason"] == "Home Assistant"
    assert payload["deadline_ms"] == 3000
    assert len(payload["command_id"]) == 36


async def test_features_follow_the_server_actions(hass, silo, mock_config_entry):
    """Only the actions the server dispatches are advertised."""
    silo.actions = ["pause", "resume"]
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)

    state = hass.states.get(_entity_id(hass))
    assert state is not None
    features = MediaPlayerEntityFeature(state.attributes["supported_features"])
    assert features == MediaPlayerEntityFeature.PAUSE | MediaPlayerEntityFeature.PLAY


async def test_no_command_without_a_session(hass, silo, mock_config_entry):
    """A player restored as idle has nothing to control."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)
    entity_id = _entity_id(hass)

    silo.sessions = []
    await mock_config_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "media_player", "media_pause", {"entity_id": entity_id}, blocking=True
        )
    assert silo.command_calls == []


async def test_refused_command_raises(hass, silo, mock_config_entry):
    """A server refusal becomes a Home Assistant error, not a silent no-op."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)
    silo.command_status = 409

    with pytest.raises(HomeAssistantError, match="Silo refused"):
        await hass.services.async_call(
            "media_player",
            "media_pause",
            {"entity_id": _entity_id(hass)},
            blocking=True,
        )


async def test_send_message_service(hass, silo, mock_config_entry):
    """The message service displays text on the player."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        "silo",
        "send_message",
        {
            "entity_id": _entity_id(hass),
            "message": "Le film reprend dans 5 minutes.",
            "title": "Maison",
        },
        blocking=True,
    )

    action, payload = silo.command_calls[0]
    assert action == "message"
    assert payload["message"] == "Le film reprend dans 5 minutes."
    assert payload["title"] == "Maison"


async def test_terminate_service(hass, silo, mock_config_entry):
    """Terminating revokes the session authority, distinct from stop."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        "silo",
        "terminate_session",
        {"entity_id": _entity_id(hass), "reason": "Test"},
        blocking=True,
    )

    action, payload = silo.command_calls[0]
    assert action == "terminate"
    assert payload["reason"] == "Test"


async def test_scan_library_service(hass, silo, mock_config_entry):
    """The scan service forwards to the library scan endpoint."""
    silo.sessions = []
    await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        "silo",
        "scan_library",
        {"library_id": "3", "path": "/media/films"},
        blocking=True,
    )

    assert silo.scan_calls == [{"library_id": "3", "path": "/media/films"}]


async def test_scan_library_refusal_is_reported(hass, silo, mock_config_entry):
    """A refused scan surfaces as a validation error."""
    silo.sessions = []
    await _setup(hass, mock_config_entry)
    silo.scan_status = 404

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "silo", "scan_library", {"library_id": "404"}, blocking=True
        )


async def test_device_id_is_exposed(hass, silo, mock_config_entry):
    """The hardware client id travels with the player state."""
    silo.sessions = [data.movie_session(device_id="front-room")]
    await _setup(hass, mock_config_entry)

    state = hass.states.get(_entity_id(hass))
    assert state is not None
    assert state.attributes["device_id"] == "front-room"


async def test_migration_preserves_user_renames(hass, silo, mock_config_entry):
    """Names the user chose survive while stamped names still migrate."""
    tristan = data.iphone_session()  # the player was renamed through the UI
    pauline = data.iphone_session(  # the device was renamed through the UI
        session_id="13",
        user_id="8",
        username="Pauline",
        profile_id="2",
        profile_name="Pauline",
    )
    amber = data.iphone_session(  # untouched 0.1.0 leftovers
        session_id="14",
        user_id="9",
        username="Amber",
        profile_id="3",
        profile_name="Amber",
    )

    mock_config_entry.add_to_hass(hass)
    entities = er.async_get(hass)
    devices = dr.async_get(hass)

    def _register(login: str, payload: dict) -> tuple[str, str]:
        """Register the 0.1.0-era entity and device this session would own."""
        parsed = SiloSession.from_payload(payload)
        assert parsed is not None
        unique_id = f"{INSTALLATION_ID}:{parsed.client_key}"
        device = devices.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, unique_id)},
            name=f"{login} · Silo iPhone 1.1.0 (build 68) (iOS)",
        )
        entities.async_get_or_create(
            "media_player",
            DOMAIN,
            unique_id,
            suggested_object_id=slugify(
                f"{login} · Silo iPhone 1.1.0 (build 68) (iOS)"
            ),
            config_entry=mock_config_entry,
            device_id=device.id,
        )
        return unique_id, device.id

    tristan_id, tristan_device = _register("Tristan", tristan)
    pauline_id, pauline_device = _register("Pauline", pauline)
    amber_id, amber_device = _register("Amber", amber)

    # The user renamed one player and one device after the 0.1.0 setup.
    entities.async_update_entity(
        entities.async_get_entity_id("media_player", DOMAIN, tristan_id),
        name="Mon iPhone",
    )
    devices.async_update_device(pauline_device, name_by_user="Le salon")

    silo.sessions = [tristan, pauline, amber]
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # The user names win over the migration.
    assert (
        entities.async_get_entity_id("media_player", DOMAIN, tristan_id)
        == "media_player.tristan_silo_iphone_1_1_0_build_68_ios"
    )
    assert (
        devices.async_get(tristan_device).name
        == "Tristan · Silo iPhone 1.1.0 (build 68) (iOS)"
    )
    assert (
        entities.async_get_entity_id("media_player", DOMAIN, pauline_id)
        == "media_player.pauline_silo_iphone_1_1_0_build_68_ios"
    )
    assert devices.async_get(pauline_device).name_by_user == "Le salon"

    # A client nobody renamed is still migrated.
    assert (
        entities.async_get_entity_id("media_player", DOMAIN, amber_id)
        == "media_player.amber_silo_iphone_ios"
    )
    assert devices.async_get(amber_device).name == "Amber · Silo iPhone (iOS)"
    assert hass.states.get("media_player.amber_silo_iphone_ios") is not None
