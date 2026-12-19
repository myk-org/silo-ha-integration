"""Action buttons for the Silo server."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import SiloError
from .coordinator import SiloRuntimeData
from .entity import SiloServerEntity
from .models import SiloLibrary


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create server action buttons and per-library scan buttons."""
    runtime: SiloRuntimeData = entry.runtime_data
    coordinator = runtime.coordinator
    known_library_ids: set[str] = set()

    @callback
    def _async_sync_libraries() -> None:
        data = coordinator.data
        if data is None:
            return
        new_buttons: list[ButtonEntity] = []
        for library in data.libraries:
            if not library.enabled or library.id in known_library_ids:
                continue
            known_library_ids.add(library.id)
            new_buttons.append(SiloLibraryScanButton(runtime, library))
        if new_buttons:
            async_add_entities(new_buttons)

    entities: list[ButtonEntity] = [SiloCreateBackupButton(runtime)]
    data = coordinator.data
    if data is not None:
        for library in data.libraries:
            if library.enabled:
                known_library_ids.add(library.id)
                entities.append(SiloLibraryScanButton(runtime, library))

    async_add_entities(entities)
    entry.async_on_unload(coordinator.async_add_listener(_async_sync_libraries))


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
