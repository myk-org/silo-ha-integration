"""Services exposed by the Silo integration."""

from __future__ import annotations

import logging
from typing import Any, NoReturn

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .api import (
    SiloAuthError,
    SiloConflictError,
    SiloError,
    SiloNotFoundError,
    SiloPermissionError,
    SiloRateLimitError,
)
from .const import ACTION_TERMINATE, COMMAND_REASON, DOMAIN
from .coordinator import SiloCoordinator, SiloRuntimeData
from .models import SiloLibrary

_LOGGER = logging.getLogger(__name__)

SERVICE_SEND_MESSAGE = "send_message"
SERVICE_TERMINATE_SESSION = "terminate_session"
SERVICE_SCAN_LIBRARY = "scan_library"
SERVICE_APPROVE_REQUEST = "approve_request"
SERVICE_DECLINE_REQUEST = "decline_request"
SERVICE_RUN_TASK = "run_task"
SERVICE_CREATE_BACKUP = "create_backup"

ATTR_MESSAGE = "message"
ATTR_TITLE = "title"
ATTR_REASON = "reason"
ATTR_LIBRARY_ID = "library_id"
ATTR_PATH = "path"
ATTR_REQUEST_ID = "request_id"
ATTR_TASK_KEY = "task_key"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"

# Entity services take a plain dict: Home Assistant wraps it in its own entity
# service schema and refuses a pre-built vol.Schema.
SEND_MESSAGE_SCHEMA = {
    vol.Required(ATTR_MESSAGE): cv.string,
    vol.Optional(ATTR_TITLE): cv.string,
    vol.Optional(ATTR_REASON): cv.string,
}

TERMINATE_SESSION_SCHEMA = {vol.Optional(ATTR_REASON): cv.string}

SCAN_LIBRARY_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_LIBRARY_ID): cv.string,
        vol.Optional(ATTR_PATH): cv.string,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)

APPROVE_REQUEST_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_REQUEST_ID): cv.string,
        vol.Optional(ATTR_REASON): cv.string,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)

DECLINE_REQUEST_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_REQUEST_ID): cv.string,
        vol.Optional(ATTR_REASON): cv.string,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)

RUN_TASK_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_TASK_KEY): cv.string,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)

CREATE_BACKUP_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


def _raise_service_error(action: str, err: SiloError) -> NoReturn:
    """Translate a Silo API exception into an HA service exception."""
    if isinstance(err, SiloNotFoundError):
        raise ServiceValidationError(f"Silo {action} failed: {err}") from err
    if isinstance(err, SiloAuthError):
        raise HomeAssistantError("Silo: the API key was refused") from err
    if isinstance(err, SiloPermissionError):
        raise HomeAssistantError(
            "Silo: the API key lacks permission for this action"
        ) from err
    if isinstance(err, SiloRateLimitError):
        raise HomeAssistantError(
            f"Silo rate limited the request (retry in {err.retry_after}s)"
        ) from err
    raise HomeAssistantError(f"Silo {action} failed: {err}") from err


async def async_dispatch_command(
    coordinator: SiloCoordinator,
    session_id: str,
    action: str,
    *,
    message: str | None = None,
    title: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Send an administrator command and translate refusals into HA errors."""
    try:
        receipt = await coordinator.async_send_command(
            session_id,
            action,
            message=message,
            title=title,
            reason=reason or COMMAND_REASON,
        )
    except SiloNotFoundError as err:
        await coordinator.async_request_refresh()
        raise HomeAssistantError("Silo: this playback session has ended") from err
    except SiloConflictError as err:
        raise HomeAssistantError(f"Silo refused the command: {err}") from err
    except SiloPermissionError as err:
        raise HomeAssistantError(
            "Silo: the API key is not owned by an administrator account"
        ) from err
    except SiloAuthError as err:
        raise HomeAssistantError("Silo: the API key was refused") from err
    except SiloRateLimitError as err:
        raise HomeAssistantError(
            f"Silo rate limited the command (retry in {err.retry_after}s)"
        ) from err
    except SiloError as err:
        raise HomeAssistantError(f"Silo command failed: {err}") from err

    _LOGGER.debug(
        "Silo %s on session %s: outcome=%s delivery=%s sequence=%s",
        action,
        session_id,
        receipt.get("outcome"),
        receipt.get("delivery"),
        receipt.get("sequence"),
    )
    await coordinator.async_request_refresh()
    return receipt


async def async_terminate_session(
    coordinator: SiloCoordinator,
    session_id: str,
    reason: str | None = None,
) -> None:
    """Revoke a session's playback authority, distinct from a graceful stop."""
    await async_dispatch_command(
        coordinator, session_id, ACTION_TERMINATE, reason=reason
    )


async def _async_resolve_library_id(runtime: SiloRuntimeData, raw: str) -> str:
    """Resolve a library ID or case-insensitive library name to its ID."""
    target = raw.strip()
    folded = target.casefold()
    data = runtime.coordinator.data
    libraries: tuple[SiloLibrary, ...] = data.libraries if data is not None else ()
    if not libraries:
        try:
            rows = await runtime.client.async_libraries()
        except SiloError:
            rows = []
        libraries = tuple(
            lib for row in rows if (lib := SiloLibrary.from_payload(row)) is not None
        )
    for library in libraries:
        if library.id == target:
            return library.id
    for library in libraries:
        if library.name.casefold() == folded:
            return library.id
    return target


async def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration-wide services once."""

    async def _async_scan_library(call: ServiceCall) -> None:
        runtime = _runtime_for_call(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
        raw_library = str(call.data[ATTR_LIBRARY_ID])
        library_id = await _async_resolve_library_id(runtime, raw_library)
        try:
            await runtime.client.async_scan(library_id, call.data.get(ATTR_PATH))
        except SiloError as err:
            _raise_service_error("library scan", err)
        _LOGGER.info(
            "Silo scan requested for library %s on %s",
            library_id,
            runtime.server.url,
        )

    async def _async_approve_request(call: ServiceCall) -> None:
        runtime = _runtime_for_call(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
        request_id = str(call.data[ATTR_REQUEST_ID]).strip()
        if not request_id:
            raise ServiceValidationError("request_id must not be empty")
        try:
            await runtime.client.async_approve_request(
                request_id, reason=call.data.get(ATTR_REASON)
            )
        except SiloError as err:
            _raise_service_error("request approval", err)
        runtime.coordinator.invalidate_operational()
        await runtime.coordinator.async_request_refresh()

    async def _async_decline_request(call: ServiceCall) -> None:
        runtime = _runtime_for_call(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
        request_id = str(call.data[ATTR_REQUEST_ID]).strip()
        if not request_id:
            raise ServiceValidationError("request_id must not be empty")
        try:
            await runtime.client.async_decline_request(
                request_id, reason=call.data.get(ATTR_REASON)
            )
        except SiloError as err:
            _raise_service_error("request decline", err)
        runtime.coordinator.invalidate_operational()
        await runtime.coordinator.async_request_refresh()

    async def _async_run_task(call: ServiceCall) -> None:
        runtime = _runtime_for_call(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
        task_key = str(call.data[ATTR_TASK_KEY]).strip()
        if not task_key:
            raise ServiceValidationError("task_key must not be empty")
        try:
            await runtime.client.async_run_task(task_key)
        except SiloError as err:
            _raise_service_error("task run", err)
        _LOGGER.info("Silo task %s triggered on %s", task_key, runtime.server.url)

    async def _async_create_backup(call: ServiceCall) -> None:
        runtime = _runtime_for_call(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
        try:
            await runtime.client.async_create_backup()
        except SiloError as err:
            _raise_service_error("backup creation", err)
        _LOGGER.info("Silo backup requested on %s", runtime.server.url)

    registrations = (
        (SERVICE_SCAN_LIBRARY, _async_scan_library, SCAN_LIBRARY_SCHEMA),
        (SERVICE_APPROVE_REQUEST, _async_approve_request, APPROVE_REQUEST_SCHEMA),
        (SERVICE_DECLINE_REQUEST, _async_decline_request, DECLINE_REQUEST_SCHEMA),
        (SERVICE_RUN_TASK, _async_run_task, RUN_TASK_SCHEMA),
        (SERVICE_CREATE_BACKUP, _async_create_backup, CREATE_BACKUP_SCHEMA),
    )
    for service_name, handler, schema in registrations:
        if not hass.services.has_service(DOMAIN, service_name):
            hass.services.async_register(DOMAIN, service_name, handler, schema=schema)


def _runtime_for_call(hass: HomeAssistant, entry_id: str | None) -> SiloRuntimeData:
    """Resolve the config entry a service call targets."""
    if entry_id:
        entry: ConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            raise ServiceValidationError(f"Unknown config entry {entry_id}")
    else:
        entries = [
            candidate
            for candidate in hass.config_entries.async_entries(DOMAIN)
            if getattr(candidate, "runtime_data", None) is not None
        ]
        if not entries:
            raise ServiceValidationError("No Silo server is configured")
        if len(entries) > 1:
            raise ServiceValidationError(
                "Several Silo servers are configured; pass config_entry_id"
            )
        entry = entries[0]

    runtime: SiloRuntimeData | None = getattr(entry, "runtime_data", None)
    if runtime is None:
        raise ServiceValidationError("This Silo config entry is not loaded")
    return runtime
