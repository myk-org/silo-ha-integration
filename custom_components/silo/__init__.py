"""The Silo integration."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    SiloAuthError,
    SiloClient,
    SiloConnectionError,
    SiloError,
    SiloPermissionError,
    SiloUnsupportedApiError,
    async_resolve_server_id,
)
from .const import (
    CONF_API_KEY,
    CONF_REALTIME_API_KEY,
    CONF_URL,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from .coordinator import SiloCoordinator, SiloRuntimeData
from .models import SiloServerInfo
from .services import async_setup_services
from .ws import SiloWebSocketClient

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.MEDIA_PLAYER,
    Platform.SENSOR,
    Platform.TEXT,
]

type SiloConfigEntry = ConfigEntry[SiloRuntimeData]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register the integration-wide services."""
    await async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SiloConfigEntry) -> bool:
    """Set up one Silo server from a config entry."""
    session = async_get_clientsession(
        hass, verify_ssl=bool(entry.data.get(CONF_VERIFY_SSL, True))
    )
    client = SiloClient(session, entry.data[CONF_URL], entry.data[CONF_API_KEY])

    try:
        info = await client.async_check_api()
    except SiloUnsupportedApiError as err:
        raise ConfigEntryNotReady(str(err)) from err
    except SiloConnectionError as err:
        raise ConfigEntryNotReady(str(err)) from err
    except SiloError as err:
        raise ConfigEntryNotReady(str(err)) from err

    resolved_id = await async_resolve_server_id(client)
    if resolved_id is not None:
        if _async_migrate_installation_id(hass, entry, resolved_id):
            installation_id = resolved_id
        else:
            installation_id = entry.unique_id or resolved_id
    else:
        # Without the persisted installation id the server cannot be
        # distinguished from another one behind the same URL.
        installation_id = entry.unique_id or entry.entry_id

    try:
        capabilities = await client.async_session_capabilities()
    except SiloAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except SiloPermissionError as err:
        raise ConfigEntryAuthFailed(
            "The API key is not owned by an administrator account"
        ) from err
    except SiloError as err:
        raise ConfigEntryNotReady(str(err)) from err

    if capabilities.get("available") is False:
        _LOGGER.warning(
            "Silo at %s reports its playback session view as %s; "
            "the integration keeps polling but will stay idle",
            client.url,
            capabilities.get("state"),
        )

    server = SiloServerInfo(
        installation_id=str(installation_id),
        version=info.get("server_version"),
        url=client.url,
    )
    _LOGGER.debug(
        "Silo %s at %s (installation %s, API %s, contract %s)",
        server.version,
        server.url,
        server.installation_id,
        info.get("api_major"),
        info.get("contract_digest"),
    )

    coordinator = SiloCoordinator(hass, entry, client, server)
    await coordinator.async_load_capabilities()
    await coordinator.async_config_entry_first_refresh()

    realtime_key = entry.data.get(CONF_REALTIME_API_KEY)
    ws_client = (
        SiloClient(session, entry.data[CONF_URL], realtime_key)
        if isinstance(realtime_key, str) and realtime_key
        else client
    )
    ws = SiloWebSocketClient(
        hass,
        ws_client,
        on_event=coordinator.invalidate_channel,
        on_state_change=coordinator.set_ws_connected,
    )
    entry.runtime_data = SiloRuntimeData(
        client=client, coordinator=coordinator, server=server, ws=ws
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    ws.async_start()
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SiloConfigEntry) -> bool:
    """Unload a config entry."""
    runtime = entry.runtime_data
    if runtime.ws is not None:
        await runtime.ws.async_stop()
    runtime.coordinator.async_shutdown_ws()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: SiloConfigEntry,
    device_entry: dr.DeviceEntry,
) -> bool:
    """Allow removing idle client devices from the UI."""
    runtime = config_entry.runtime_data
    server_id = runtime.server.installation_id
    prefix = f"{server_id}:"
    data = runtime.coordinator.data
    active_sessions = data.sessions_by_key if data is not None else ()

    for domain, identifier in device_entry.identifiers:
        if domain != DOMAIN:
            continue
        if identifier == server_id:
            return False
        if (
            identifier.startswith(prefix)
            and identifier.removeprefix(prefix) in active_sessions
        ):
            return False
    return True


async def _async_update_listener(hass: HomeAssistant, entry: SiloConfigEntry) -> None:
    """Reload the entry when its options change."""
    await hass.config_entries.async_reload(entry.entry_id)


def _async_migrate_installation_id(
    hass: HomeAssistant, entry: SiloConfigEntry, new_id: str
) -> bool:
    """Migrate entry, entity, and device identifiers when server_id changes."""
    old_id = entry.unique_id
    if not old_id or old_id == new_id:
        return True
    for other in hass.config_entries.async_entries(DOMAIN):
        if other.entry_id != entry.entry_id and other.unique_id == new_id:
            _LOGGER.warning(
                "Skipping Silo server_id migration to %s: already owned by entry %s",
                new_id,
                other.entry_id,
            )
            return False

    hass.config_entries.async_update_entry(entry, unique_id=new_id)

    old_prefix = f"{old_id}:"
    new_prefix = f"{new_id}:"

    entity_registry = er.async_get(hass)
    for entity_entry in er.async_entries_for_config_entry(
        entity_registry, entry.entry_id
    ):
        if entity_entry.unique_id.startswith(old_prefix):
            updated_uid = (
                f"{new_prefix}{entity_entry.unique_id.removeprefix(old_prefix)}"
            )
            entity_registry.async_update_entity(
                entity_entry.entity_id, new_unique_id=updated_uid
            )

    device_registry = dr.async_get(hass)
    for device_entry in dr.async_entries_for_config_entry(
        device_registry, entry.entry_id
    ):
        new_identifiers: set[tuple[str, str]] = set()
        changed = False
        for domain, identifier in device_entry.identifiers:
            if domain == DOMAIN and identifier == old_id:
                new_identifiers.add((domain, new_id))
                changed = True
            elif domain == DOMAIN and identifier.startswith(old_prefix):
                rest = identifier.removeprefix(old_prefix)
                new_identifiers.add((domain, f"{new_prefix}{rest}"))
                changed = True
            else:
                new_identifiers.add((domain, identifier))
        if changed:
            device_registry.async_update_device(
                device_entry.id, new_identifiers=new_identifiers
            )

    _LOGGER.info(
        "Migrated Silo config entry %s server_id from %s to %s",
        entry.entry_id,
        old_id,
        new_id,
    )
    return True
