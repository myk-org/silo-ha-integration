"""Coordinator polling the Silo server."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    SiloAuthError,
    SiloClient,
    SiloConflictError,
    SiloError,
    SiloNotFoundError,
    SiloPermissionError,
    SiloRateLimitError,
)
from .const import (
    ACTION_MESSAGE,
    ACTION_PAUSE,
    ACTION_RESUME,
    ACTION_STOP,
    ACTION_TERMINATE,
    CONF_ENABLE_SENSORS,
    CONF_EXCLUDE_USERS,
    CONF_INCLUDE_USERS,
    CONF_UPDATE_INTERVAL,
    DEFAULT_ENABLE_SENSORS,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    EVENT_SESSION_PAUSED,
    EVENT_SESSION_RESUMED,
    EVENT_SESSION_STARTED,
    EVENT_SESSION_STOPPED,
    OPERATIONAL_REFRESH_SECONDS,
    STATS_REFRESH_SECONDS,
)
from .models import (
    SiloDeviceInfo,
    SiloLibrary,
    SiloServerInfo,
    SiloSession,
    SiloSnapshot,
)

if TYPE_CHECKING:
    from .ws import SiloWebSocketClient

_LOGGER = logging.getLogger(__name__)

# Capability documents change far less often than the session list.
CAPABILITIES_REFRESH_SECONDS = 600
WS_REFRESH_COOLDOWN_SECONDS = 0.2

_OPERATIONAL_KEYS = (
    "request_counts",
    "server_status",
    "resources",
    "autoscan_status",
)

KNOWN_ACTIONS = frozenset(
    {ACTION_PAUSE, ACTION_RESUME, ACTION_STOP, ACTION_MESSAGE, ACTION_TERMINATE}
)


@dataclass(slots=True)
class SiloRuntimeData:
    """Objects shared by the platforms of one config entry."""

    client: SiloClient
    coordinator: SiloCoordinator
    server: SiloServerInfo
    ws: SiloWebSocketClient | None = None


class SiloCoordinator(DataUpdateCoordinator[SiloSnapshot]):
    """Poll the live administrator session view."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: SiloClient,
        server: SiloServerInfo,
    ) -> None:
        """Initialize the coordinator with the entry interval and filters."""
        interval = entry.options.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {server.url}",
            update_interval=timedelta(seconds=int(interval)),
            request_refresh_debouncer=Debouncer(
                hass,
                _LOGGER,
                cooldown=WS_REFRESH_COOLDOWN_SECONDS,
                immediate=True,
            ),
        )
        self.client = client
        self.server = server
        self.sensors_enabled = entry.options.get(
            CONF_ENABLE_SENSORS, DEFAULT_ENABLE_SENSORS
        )
        self._include_users = _user_set(entry.options.get(CONF_INCLUDE_USERS))
        self._exclude_users = _user_set(entry.options.get(CONF_EXCLUDE_USERS))
        self._command_actions: frozenset[str] = frozenset()
        self._capabilities_at = 0.0
        self._fetched_at: dict[str, float] = {}
        self._stats: Mapping[str, Any] | None = None
        self._devices_by_id: dict[str, SiloDeviceInfo] = {}
        self._libraries: tuple[SiloLibrary, ...] = ()
        self._backups: Mapping[str, Any] | None = None
        self._request_counts: Mapping[str, Any] | None = None
        self._server_status: Mapping[str, Any] | None = None
        self._resources: Mapping[str, Any] | None = None
        self._autoscan_status: Mapping[str, Any] | None = None
        self._ws_connected = False
        self._previous_sessions: dict[str, SiloSession] | None = None
        self._message_drafts: dict[str, str] = {}

    def get_message_draft(self, key: str) -> str:
        """Return the pending message draft for one playback client."""
        return self._message_drafts.get(key, "")

    def set_message_draft(self, key: str, value: str) -> None:
        """Store or clear the pending message draft for one playback client."""
        if value:
            self._message_drafts[key] = value
        else:
            self._message_drafts.pop(key, None)
        self.async_update_listeners()

    def clear_message_draft(self, key: str) -> None:
        """Clear the pending message draft for one playback client."""
        self._message_drafts.pop(key, None)
        self.async_update_listeners()

    @property
    def ws_connected(self) -> bool:
        """Return True while the realtime websocket connection is active."""
        return self._ws_connected

    def set_ws_connected(self, connected: bool) -> None:
        """Update websocket connection state and propagate to listeners."""
        if self._ws_connected == connected:
            return
        self._ws_connected = connected
        if self.data is not None:
            self.async_set_updated_data(replace(self.data, ws_connected=connected))

    def invalidate_operational(self) -> None:
        """Force operational endpoints to refresh on the next poll."""
        for key in _OPERATIONAL_KEYS:
            self._fetched_at.pop(key, None)

    def invalidate_channel(self, channel: str) -> None:
        """React to a realtime event on one websocket channel."""
        if channel == "scans":
            self._fetched_at.pop("autoscan_status", None)
        elif channel == "tasks":
            self._fetched_at.pop("backups", None)
            self._fetched_at.pop("server_status", None)
        elif channel != "sessions":
            return
        self.hass.async_create_task(self.async_request_refresh())

    def async_shutdown_ws(self) -> None:
        """Cancel any pending debounced refresh on shutdown."""
        self._debounced_refresh.async_cancel()

    async def async_load_capabilities(self) -> None:
        """Read the administrator command capabilities once at setup."""
        await self._async_refresh_command_actions(force=True)

    async def _async_refresh_command_actions(self, *, force: bool = False) -> None:
        """Refresh the dispatched action set, never failing the poll."""
        if (
            not force
            and self._command_actions
            and time.monotonic() - self._capabilities_at < CAPABILITIES_REFRESH_SECONDS
        ):
            return
        try:
            capabilities = await self.client.async_command_capabilities()
        except SiloAuthError:
            raise
        except (SiloPermissionError, SiloNotFoundError, SiloError) as err:
            _LOGGER.debug("Silo command capabilities unavailable: %s", err)
            self._command_actions = frozenset()
            self._capabilities_at = time.monotonic()
            return
        actions = capabilities.get("actions")
        if isinstance(actions, list):
            self._command_actions = frozenset(
                action for action in actions if action in KNOWN_ACTIONS
            )
        else:
            self._command_actions = frozenset()
        self._capabilities_at = time.monotonic()

    async def _async_cached[T](
        self,
        key: str,
        ttl: float,
        current: T,
        fetcher: Callable[[], Awaitable[T]],
    ) -> T:
        """Refresh one optional endpoint on its own TTL, tolerating missing scopes."""
        fetched_at = self._fetched_at.get(key)
        if fetched_at is not None and time.monotonic() - fetched_at < ttl:
            return current
        try:
            value = await fetcher()
        except SiloAuthError:
            raise
        except SiloRateLimitError as err:
            _LOGGER.debug("Silo %s rate limited: %s", key, err)
            if current is None:
                backoff = min(max(err.retry_after or 30.0, 5.0), ttl)
                self._fetched_at[key] = time.monotonic() - ttl + backoff
            else:
                self._fetched_at[key] = time.monotonic()
            return current
        except (SiloPermissionError, SiloNotFoundError, SiloError) as err:
            _LOGGER.debug("Silo %s unavailable: %s", key, err)
            self._fetched_at[key] = time.monotonic()
            return current
        self._fetched_at[key] = time.monotonic()
        return value

    async def _async_fetch_devices(self) -> dict[str, SiloDeviceInfo]:
        """Fetch and index registered client devices."""
        rows = await self.client.async_devices()
        devices: dict[str, SiloDeviceInfo] = {}
        for row in rows:
            device = SiloDeviceInfo.from_payload(row)
            if device is not None:
                devices[device.device_id] = device
        return devices

    async def _async_fetch_libraries(self) -> tuple[SiloLibrary, ...]:
        """Fetch and parse configured media libraries."""
        rows = await self.client.async_libraries()
        libraries = [
            lib for row in rows if (lib := SiloLibrary.from_payload(row)) is not None
        ]
        return tuple(libraries)

    def _keep_user(self, username: str | None) -> bool:
        """Apply the configured include/exclude user filters."""
        if not username:
            return not self._include_users
        name = username.casefold()
        if name in self._exclude_users:
            return False
        if self._include_users:
            return name in self._include_users
        return True

    def _session_event_data(self, session: SiloSession) -> dict[str, Any]:
        """Build the bus event payload for one playback session."""
        return {
            "config_entry_id": self.config_entry.entry_id,
            "server_id": self.server.installation_id,
            "session_id": session.session_id,
            "device_id": session.device_id,
            "username": session.username,
            "profile_name": session.profile_name,
            "client_label": session.client_label,
            "client_ip": session.client_ip,
            "stream_location": session.stream_location,
            "media_type": session.media_type,
            "media_title": session.media_title,
            "series_title": session.series_name,
            "season_number": session.season_number,
            "episode_number": session.episode_number,
            "play_method": session.effective_play_method or session.play_method,
            "is_paused": session.is_paused,
        }

    def _fire_session_events(self, current: Mapping[str, SiloSession]) -> None:
        """Fire HA lifecycle events for session changes since the last poll."""
        previous = self._previous_sessions
        self._previous_sessions = dict(current)
        if previous is None:
            return

        for key, prev_session in previous.items():
            curr_session = current.get(key)
            if curr_session is None:
                self.hass.bus.async_fire(
                    EVENT_SESSION_STOPPED, self._session_event_data(prev_session)
                )
            elif curr_session.session_id != prev_session.session_id:
                self.hass.bus.async_fire(
                    EVENT_SESSION_STOPPED, self._session_event_data(prev_session)
                )
                self.hass.bus.async_fire(
                    EVENT_SESSION_STARTED, self._session_event_data(curr_session)
                )
            elif not prev_session.is_paused and curr_session.is_paused:
                self.hass.bus.async_fire(
                    EVENT_SESSION_PAUSED, self._session_event_data(curr_session)
                )
            elif prev_session.is_paused and not curr_session.is_paused:
                self.hass.bus.async_fire(
                    EVENT_SESSION_RESUMED, self._session_event_data(curr_session)
                )

        for key, curr_session in current.items():
            if key not in previous:
                self.hass.bus.async_fire(
                    EVENT_SESSION_STARTED, self._session_event_data(curr_session)
                )

    async def _async_update_data(self) -> SiloSnapshot:
        """Read every live session and rebuild the snapshot."""
        try:
            payloads = await self.client.async_sessions()
            await self._async_refresh_command_actions()
            if self.sensors_enabled:
                self._stats = await self._async_cached(
                    "stats",
                    STATS_REFRESH_SECONDS,
                    self._stats,
                    self.client.async_stats,
                )
            else:
                self._stats = None

            self._request_counts = await self._async_cached(
                "request_counts",
                OPERATIONAL_REFRESH_SECONDS,
                self._request_counts,
                self.client.async_request_counts,
            )
            self._server_status = await self._async_cached(
                "server_status",
                OPERATIONAL_REFRESH_SECONDS,
                self._server_status,
                self.client.async_server_status,
            )
            self._resources = await self._async_cached(
                "resources",
                OPERATIONAL_REFRESH_SECONDS,
                self._resources,
                self.client.async_system_resources,
            )
            self._autoscan_status = await self._async_cached(
                "autoscan_status",
                OPERATIONAL_REFRESH_SECONDS,
                self._autoscan_status,
                self.client.async_autoscan_status,
            )

            self._devices_by_id = await self._async_cached(
                "devices",
                STATS_REFRESH_SECONDS,
                self._devices_by_id,
                self._async_fetch_devices,
            )
            self._libraries = await self._async_cached(
                "libraries",
                STATS_REFRESH_SECONDS,
                self._libraries,
                self._async_fetch_libraries,
            )
            self._backups = await self._async_cached(
                "backups",
                STATS_REFRESH_SECONDS,
                self._backups,
                self.client.async_backups,
            )
        except SiloAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except SiloRateLimitError as err:
            raise UpdateFailed(f"Rate limited by Silo: {err}") from err
        except SiloConflictError as err:
            raise UpdateFailed(f"Silo refused the read: {err}") from err
        except SiloError as err:
            raise UpdateFailed(f"Cannot read Silo: {err}") from err

        sessions: list[SiloSession] = []
        for payload in payloads:
            session = SiloSession.from_payload(payload)
            if session is None or not self._keep_user(session.username):
                continue
            sessions.append(session)

        snapshot = SiloSnapshot.build(
            sessions,
            self._command_actions,
            stats=self._stats,
            devices_by_id=self._devices_by_id,
            libraries=self._libraries,
            request_counts=self._request_counts,
            server_status=self._server_status,
            resources=self._resources,
            autoscan_status=self._autoscan_status,
            backups=self._backups,
            ws_connected=self._ws_connected,
        )
        self._fire_session_events(snapshot.sessions_by_key)
        return snapshot

    async def async_send_command(
        self,
        session_id: str,
        action: str,
        *,
        message: str | None = None,
        title: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Dispatch a command and surface Silo's refusal as a friendly error.

        Errors are returned, not raised: the caller owns the Home Assistant
        exception type (entity command or service call).
        """
        return await self.client.async_command(
            session_id, action, message=message, title=title, reason=reason
        )


def _user_set(value: Any) -> set[str]:
    """Normalize an option holding user names into a lowercase set."""
    if not value:
        return set()
    if isinstance(value, str):
        parts = value.replace(";", ",").split(",")
    elif isinstance(value, list):
        parts = value
    else:
        return set()
    return {str(part).strip().casefold() for part in parts if str(part).strip()}
