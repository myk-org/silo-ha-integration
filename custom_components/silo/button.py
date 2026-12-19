"""Action buttons for the Silo server and playback clients."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button import ButtonEntity
from homeassistant.components.media_player import DOMAIN as MEDIA_PLAYER_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import SiloError
from .const import ACTION_MESSAGE, ACTION_TERMINATE, DOMAIN
from .coordinator import SiloCoordinator, SiloRuntimeData
from .entity import SiloEntity, SiloServerEntity
from .models import SiloLibrary, SiloSession
from .services import async_dispatch_command, async_terminate_session


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create server action buttons, library scan buttons and session buttons."""
    runtime: SiloRuntimeData = entry.runtime_data
    coordinator = runtime.coordinator
    known_library_ids: set[str] = set()
    send_buttons: dict[str, SiloSendMessageButton] = {}
    terminate_buttons: dict[str, SiloTerminateSessionButton] = {}

    def _remove_send_button(key: str) -> None:
        send_buttons.pop(key, None)

    def _remove_terminate_button(key: str) -> None:
        terminate_buttons.pop(key, None)

    def _build_player_buttons(key: str) -> list[ButtonEntity]:
        created: list[ButtonEntity] = []
        if key not in send_buttons:
            send_btn = SiloSendMessageButton(coordinator, key, _remove_send_button)
            send_buttons[key] = send_btn
            created.append(send_btn)
        if key not in terminate_buttons:
            term_btn = SiloTerminateSessionButton(
                coordinator, key, _remove_terminate_button
            )
            terminate_buttons[key] = term_btn
            created.append(term_btn)
        return created

    entities: list[ButtonEntity] = [SiloCreateBackupButton(runtime)]
    for key in _registered_client_keys(hass, entry, runtime):
        entities.extend(_build_player_buttons(key))

    @callback
    def _async_sync_dynamic_buttons() -> None:
        data = coordinator.data
        if data is None:
            return
        new_buttons: list[ButtonEntity] = []
        for library in data.libraries:
            if not library.enabled or library.id in known_library_ids:
                continue
            known_library_ids.add(library.id)
            new_buttons.append(SiloLibraryScanButton(runtime, library))
        for key in data.sessions_by_key:
            new_buttons.extend(_build_player_buttons(key))
        if new_buttons:
            async_add_entities(new_buttons)

    data = coordinator.data
    if data is not None:
        for library in data.libraries:
            if library.enabled:
                known_library_ids.add(library.id)
                entities.append(SiloLibraryScanButton(runtime, library))
        for key in data.sessions_by_key:
            entities.extend(_build_player_buttons(key))

    async_add_entities(entities)
    entry.async_on_unload(coordinator.async_add_listener(_async_sync_dynamic_buttons))


def _registered_client_keys(
    hass: HomeAssistant, entry: ConfigEntry, runtime: SiloRuntimeData
) -> Iterable[str]:
    """Return client keys already registered as button or media player entities."""
    terminate_prefix = f"{runtime.server.installation_id}:terminate_session:"
    send_prefix = f"{runtime.server.installation_id}:send_message_button:"
    media_prefix = f"{runtime.server.installation_id}:"
    registry = er.async_get(hass)
    keys: list[str] = []
    seen: set[str] = set()
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registry_entry.platform != DOMAIN:
            continue
        unique_id = registry_entry.unique_id or ""
        if registry_entry.domain == BUTTON_DOMAIN and unique_id.startswith(
            terminate_prefix
        ):
            key = unique_id[len(terminate_prefix) :]
        elif registry_entry.domain == BUTTON_DOMAIN and unique_id.startswith(
            send_prefix
        ):
            key = unique_id[len(send_prefix) :]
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


class SiloCreateBackupButton(SiloServerEntity, ButtonEntity):
    """Button triggering an on-demand Silo database backup."""

    _attr_translation_key = "create_backup"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:backup-restore"

    def __init__(self, runtime: SiloRuntimeData) -> None:
        """Initialize the backup button for one server."""
        super().__init__(runtime.coordinator)
        self._attr_unique_id = f"{runtime.server.installation_id}:create_backup"

    async def async_press(self) -> None:
        """Trigger a backup and refresh operational and backup state."""
        try:
            await self.coordinator.client.async_create_backup()
        except SiloError as err:
            raise HomeAssistantError(f"Silo backup failed: {err}") from err
        self.coordinator.invalidate_operational()
        self.coordinator.invalidate_channel("tasks")
        self.coordinator.async_shutdown_ws()
        await self.coordinator.async_request_refresh()


class SiloLibraryScanButton(SiloServerEntity, ButtonEntity):
    """Button triggering a scan of one configured Silo library."""

    _attr_translation_key = "scan_library"
    _attr_icon = "mdi:folder-refresh"

    def __init__(self, runtime: SiloRuntimeData, library: SiloLibrary) -> None:
        """Initialize the scan button for one library."""
        super().__init__(runtime.coordinator)
        self._library_id = library.id
        self._attr_unique_id = (
            f"{runtime.server.installation_id}:scan_library:{library.id}"
        )
        self._attr_translation_placeholders = {"library_name": library.name}

    @property
    def available(self) -> bool:
        """Return True while the library remains configured and enabled."""
        if not super().available or self.coordinator.data is None:
            return False
        return any(
            library.id == self._library_id and library.enabled
            for library in self.coordinator.data.libraries
        )

    async def async_press(self) -> None:
        """Request a scan of this library on the Silo server."""
        try:
            await self.coordinator.client.async_scan(self._library_id)
        except SiloError as err:
            raise HomeAssistantError(f"Silo refused the library scan: {err}") from err


class _SiloPlayerButton(SiloEntity, ButtonEntity):
    """Shared base for buttons attached to one Silo playback client device."""

    def __init__(
        self,
        coordinator: SiloCoordinator,
        key: str,
        suffix: str,
        on_remove: Callable[[str], None] | None = None,
    ) -> None:
        """Initialize a player-scoped button for one playback client key."""
        super().__init__(coordinator)
        self._key = key
        self._remove_callback = on_remove
        self._attr_unique_id = f"{coordinator.server.installation_id}:{suffix}:{key}"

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


class SiloSendMessageButton(_SiloPlayerButton):
    """Button sending the drafted message to one playing Silo client."""

    _attr_translation_key = "send_message"
    _attr_icon = "mdi:send"

    def __init__(
        self,
        coordinator: SiloCoordinator,
        key: str,
        on_remove: Callable[[str], None] | None = None,
    ) -> None:
        """Initialize the send-message button for one playback client key."""
        super().__init__(coordinator, key, "send_message_button", on_remove)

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

    async def async_press(self) -> None:
        """Send the drafted message to the active playback session and clear it."""
        session = self.session
        if session is None:
            raise HomeAssistantError(
                "Silo: this client has no playback session to control"
            )
        text = self.coordinator.get_message_draft(self._key).strip()
        if not text:
            raise HomeAssistantError("Silo: enter a message before sending")
        await async_dispatch_command(
            self.coordinator, session.session_id, ACTION_MESSAGE, message=text
        )
        self.coordinator.clear_message_draft(self._key)


class SiloTerminateSessionButton(_SiloPlayerButton):
    """Button terminating the active playback session on one Silo client."""

    _attr_translation_key = "terminate_session"
    _attr_icon = "mdi:close-octagon-outline"

    def __init__(
        self,
        coordinator: SiloCoordinator,
        key: str,
        on_remove: Callable[[str], None] | None = None,
    ) -> None:
        """Initialize the terminate button for one playback client key."""
        super().__init__(coordinator, key, "terminate_session", on_remove)

    @property
    def available(self) -> bool:
        """Return True while this client has a session the server can terminate."""
        if not super().available:
            return False
        data = self.coordinator.data
        return self.session is not None and ACTION_TERMINATE in (
            data.command_actions if data is not None else ()
        )

    async def async_press(self) -> None:
        """Terminate the active playback session on this client."""
        session = self.session
        if session is None:
            raise HomeAssistantError(
                "Silo: this client has no playback session to terminate"
            )
        await async_terminate_session(self.coordinator, session.session_id)
