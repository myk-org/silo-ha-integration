"""Text inputs for sending messages to Silo playback clients."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.components.media_player import DOMAIN as MEDIA_PLAYER_DOMAIN
from homeassistant.components.text import DOMAIN as TEXT_DOMAIN
from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import ACTION_MESSAGE, DOMAIN
from .coordinator import SiloCoordinator, SiloRuntimeData
from .entity import SiloEntity
from .models import SiloSession


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create one message input per Silo playback client."""
    runtime: SiloRuntimeData = entry.runtime_data
    coordinator = runtime.coordinator
    entities: dict[str, SiloSendMessageText] = {}

    def _remove_entity(key: str) -> None:
        entities.pop(key, None)

    for key in _registered_client_keys(hass, entry, runtime):
        entities[key] = SiloSendMessageText(coordinator, key, _remove_entity)
    if entities:
        async_add_entities(list(entities.values()))

    @callback
    def _async_add_missing_entities() -> None:
        """Add message inputs for clients that started playing since the last poll."""
        data = coordinator.data
        if data is None:
            return
        new_entities: list[SiloSendMessageText] = []
        for key in data.sessions_by_key:
            if key in entities:
                continue
            entity = SiloSendMessageText(coordinator, key, _remove_entity)
            entities[key] = entity
            new_entities.append(entity)
        if new_entities:
            async_add_entities(new_entities)

    _async_add_missing_entities()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_missing_entities))


def _registered_client_keys(
    hass: HomeAssistant, entry: ConfigEntry, runtime: SiloRuntimeData
) -> Iterable[str]:
    """Return client keys already registered as text or media player entities."""
    text_prefix = f"{runtime.server.installation_id}:send_message:"
    media_prefix = f"{runtime.server.installation_id}:"
    registry = er.async_get(hass)
    keys: list[str] = []
    seen: set[str] = set()
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registry_entry.platform != DOMAIN:
            continue
        unique_id = registry_entry.unique_id or ""
        if registry_entry.domain == TEXT_DOMAIN and unique_id.startswith(text_prefix):
            key = unique_id[len(text_prefix) :]
        elif registry_entry.domain == MEDIA_PLAYER_DOMAIN and unique_id.startswith(
            media_prefix
        ):
            key = unique_id[len(media_prefix) :]
        else:
            continue
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


class SiloSendMessageText(SiloEntity, TextEntity):
    """Text box holding a draft toast message for a playing Silo client."""

    _attr_translation_key = "message"
    _attr_icon = "mdi:message-text-outline"
    _attr_native_min = 0
    _attr_native_max = 2048

    def __init__(
        self,
        coordinator: SiloCoordinator,
        key: str,
        on_remove: Callable[[str], None] | None = None,
    ) -> None:
        """Initialize the message input for one playback client key."""
        super().__init__(coordinator)
        self._key = key
        self._remove_callback = on_remove
        self._attr_unique_id = (
            f"{coordinator.server.installation_id}:send_message:{key}"
        )

    async def async_will_remove_from_hass(self) -> None:
        """Drop this entity from the tracked map so a later session can recreate it."""
        await super().async_will_remove_from_hass()
        if self._remove_callback is not None:
            self._remove_callback(self._key)

    @property
    def session(self) -> SiloSession | None:
        """Return the session currently held by this client, if any."""
        data = self.coordinator.data
        if data is None:
            return None
        return data.sessions_by_key.get(self._key)

    @property
    def device_info(self) -> DeviceInfo:
        """Attach to the playback client's existing device."""
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self.server.installation_id}:{self._key}")}
        )

    @property
    def available(self) -> bool:
        """Return True while this client can receive a playback message."""
        if not super().available:
            return False
        data = self.coordinator.data
        session = self.session
        return (
            session is not None
            and session.has_playback_control
            and ACTION_MESSAGE in (data.command_actions if data is not None else ())
        )

    @property
    def native_value(self) -> str:
        """Return the current draft message for this client."""
        return self.coordinator.get_message_draft(self._key)

    async def async_set_value(self, value: str) -> None:
        """Store the draft message without dispatching to Silo yet."""
        self.coordinator.set_message_draft(self._key, value)
