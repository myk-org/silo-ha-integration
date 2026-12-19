"""Realtime event websocket client for Silo v2."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable

import aiohttp
from homeassistant.core import HomeAssistant

from .api import SiloAuthError, SiloClient, SiloError, SiloPermissionError
from .const import API_PREFIX, WS_CHANNELS, WS_PROTOCOL

_LOGGER = logging.getLogger(__name__)

_CLOSE_RATE_LIMITED = 4002
_CLOSE_AUTH_EXPIRED = 4004
_MAX_BACKOFF_SECONDS = 30
_HEARTBEAT_SECONDS = 30


class SiloWebSocketClient:
    """Maintain a background websocket subscription to Silo server events."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: SiloClient,
        on_event: Callable[[str], None],
        on_state_change: Callable[[bool], None] | None = None,
    ) -> None:
        """Initialize the realtime client."""
        self._hass = hass
        self._client = client
        self._on_event = on_event
        self._on_state_change = on_state_change
        self._connected = False
        self._stopped = False
        self._task: asyncio.Task[None] | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None

    @property
    def connected(self) -> bool:
        """Return True while the websocket connection is active."""
        return self._connected

    def async_start(self) -> None:
        """Start the background websocket task."""
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        self._task = self._hass.async_create_background_task(
            self._run(), name=f"silo-ws-{self._client.url}"
        )

    async def async_stop(self) -> None:
        """Stop the background task and close any active socket."""
        self._stopped = True
        ws = self._ws
        self._ws = None
        if ws is not None and not ws.closed:
            with contextlib.suppress(aiohttp.ClientError, OSError):
                await ws.close()
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._set_connected(False)

    def _set_connected(self, connected: bool) -> None:
        """Update connection state and notify the listener on transitions."""
        if self._connected == connected:
            return
        self._connected = connected
        if self._on_state_change is not None:
            self._on_state_change(connected)

    def _ws_url(self) -> str:
        """Build the websocket URL from the HTTP(S) server URL."""
        url = self._client.url
        if url.startswith("https://"):
            base = f"wss://{url.removeprefix('https://')}"
        else:
            base = f"ws://{url.removeprefix('http://')}"
        return f"{base}{API_PREFIX}/events/ws"

    async def _run(self) -> None:
        """Discover capabilities, then connect and reconnect until stopped."""
        try:
            capabilities = await self._client.async_events_capabilities()
        except SiloError:
            _LOGGER.debug(
                "Silo realtime socket unavailable or not permitted for this "
                "API key; using polling"
            )
            return

        if (
            capabilities.get("state") != "available"
            or capabilities.get("allowed") is not True
        ):
            _LOGGER.debug(
                "Silo realtime socket unavailable or not permitted for this "
                "API key; using polling"
            )
            return

        raw_channels = capabilities.get("channels")
        server_channels = raw_channels if isinstance(raw_channels, list) else []
        wanted_channels = [ch for ch in WS_CHANNELS if ch in server_channels]
        if not wanted_channels:
            return

        ws_url = self._ws_url()
        attempt = 0

        while not self._stopped:
            try:
                ticket_doc = await self._client.async_ws_ticket()
            except SiloPermissionError:
                _LOGGER.debug(
                    "Silo realtime socket unavailable or not permitted for this "
                    "API key; using polling"
                )
                return
            except SiloAuthError:
                return
            except SiloError as err:
                _LOGGER.debug("Silo ws-ticket request failed: %s", err)
                await asyncio.sleep(min(2**attempt, _MAX_BACKOFF_SECONDS))
                attempt += 1
                continue

            ticket = ticket_doc.get("ticket")
            if not isinstance(ticket, str) or not ticket:
                await asyncio.sleep(min(2**attempt, _MAX_BACKOFF_SECONDS))
                attempt += 1
                continue
            protocol = ticket_doc.get("protocol")
            if not isinstance(protocol, str) or not protocol:
                protocol = WS_PROTOCOL

            close_code: int | None = None
            try:
                async with self._client.session.ws_connect(
                    ws_url,
                    protocols=[protocol, f"silo.ticket.{ticket}"],
                    heartbeat=_HEARTBEAT_SECONDS,
                ) as ws:
                    self._ws = ws
                    attempt = 0
                    self._set_connected(True)
                    try:
                        async for msg in ws:
                            if self._stopped:
                                break
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                try:
                                    payload = json.loads(msg.data)
                                except ValueError:
                                    continue
                                if not isinstance(payload, dict):
                                    continue
                                msg_type = payload.get("type")
                                if msg_type == "hello":
                                    avail = payload.get("available_channels")
                                    channels = (
                                        [ch for ch in wanted_channels if ch in avail]
                                        if isinstance(avail, list)
                                        else wanted_channels
                                    )
                                    if channels:
                                        await ws.send_json(
                                            {
                                                "type": "subscribe",
                                                "request_id": "req-1",
                                                "channels": channels,
                                            }
                                        )
                                elif msg_type in ("snapshot", "event"):
                                    channel = payload.get("channel")
                                    if (
                                        isinstance(channel, str)
                                        and channel in WS_CHANNELS
                                    ):
                                        self._on_event(channel)
                                elif msg_type == "access_changed":
                                    break
                            elif msg.type in (
                                aiohttp.WSMsgType.CLOSE,
                                aiohttp.WSMsgType.CLOSED,
                                aiohttp.WSMsgType.ERROR,
                            ):
                                if msg.type == aiohttp.WSMsgType.CLOSE and isinstance(
                                    msg.data, int
                                ):
                                    close_code = msg.data
                                else:
                                    close_code = ws.close_code
                                break
                    finally:
                        if close_code is None:
                            close_code = ws.close_code
                        self._ws = None
                        self._set_connected(False)
            except (aiohttp.ClientError, OSError, TimeoutError) as err:
                self._ws = None
                self._set_connected(False)
                _LOGGER.debug("Silo websocket disconnected: %s", err)

            if self._stopped:
                break

            if close_code == _CLOSE_RATE_LIMITED:
                delay = 30
            elif close_code == _CLOSE_AUTH_EXPIRED:
                delay = 5
            else:
                delay = min(2**attempt, _MAX_BACKOFF_SECONDS)
                attempt += 1
            await asyncio.sleep(delay)
