"""Unit tests for the realtime websocket client."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import aiohttp
import pytest
from custom_components.silo.api import SiloClient
from custom_components.silo.const import WS_PROTOCOL
from custom_components.silo.ws import SiloWebSocketClient
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import data
from .const import MOCK_API_KEY, MOCK_URL

BASE = f"{MOCK_URL}/api/v2"
WS_URL = "ws://silo.test/api/v2/events/ws"
HEARTBEAT_SECONDS = 30


def _text(payload: dict[str, Any]) -> aiohttp.WSMessage:
    """Build a TEXT websocket frame carrying one JSON document."""
    return aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, json.dumps(payload), None)


class FakeWebSocket:
    """Scripted aiohttp websocket stand-in."""

    def __init__(self, messages: list[Any] | None = None) -> None:
        """Serve the scripted frames, then park until closed."""
        self._messages = list(messages or [])
        self.sent: list[dict[str, Any]] = []
        self.close_code: int | None = None
        self.closed = False
        self._drained = asyncio.Event()

    async def __aenter__(self) -> FakeWebSocket:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return

    def __aiter__(self) -> FakeWebSocket:
        return self

    async def __anext__(self) -> aiohttp.WSMessage:
        if self._messages:
            message = self._messages.pop(0)
            if isinstance(message, BaseException):
                raise message
            return message
        await self._drained.wait()
        raise StopAsyncIteration

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def close(self) -> None:
        self.closed = True
        self._drained.set()


async def _wait_until(predicate, seconds: float = 2.0) -> None:
    """Poll until the predicate holds, so a broken test fails fast."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while not predicate():
        assert loop.time() < deadline, "timed out waiting for the websocket"
        await asyncio.sleep(0.01)


def _make_silo_client(hass: HomeAssistant) -> SiloClient:
    """Return a client whose HTTP requests go through the aiohttp mock."""
    return SiloClient(
        async_get_clientsession(hass, verify_ssl=False), MOCK_URL, MOCK_API_KEY
    )


@pytest.mark.parametrize(
    "capabilities",
    [
        data.events_capabilities_payload(allowed=False),
        {**data.events_capabilities_payload(allowed=True), "state": "starting"},
        data.events_capabilities_payload(allowed=True, channels=[]),
    ],
)
async def test_unusable_capabilities_exit_without_connecting(
    hass, aioclient_mock, monkeypatch, capabilities
):
    """A server without a usable realtime lane falls back to polling."""
    aioclient_mock.get(f"{BASE}/events/capabilities", json=capabilities)

    client = _make_silo_client(hass)

    async def _no_connect(*args: Any, **kwargs: Any):
        raise AssertionError("ws_connect must not be called")

    monkeypatch.setattr(client.session, "ws_connect", _no_connect)
    events: list[str] = []
    ws = SiloWebSocketClient(hass, client, events.append)

    await ws._run()

    assert events == []
    assert ws.connected is False


@pytest.mark.parametrize("status", [403, 404, 500])
async def test_capability_errors_exit_without_connecting(
    hass, aioclient_mock, monkeypatch, status
):
    """A refused or missing capability document falls back to polling."""
    aioclient_mock.get(
        f"{BASE}/events/capabilities",
        status=status,
        json={"type": "problem", "detail": "refused"},
    )

    client = _make_silo_client(hass)

    async def _no_connect(*args: Any, **kwargs: Any):
        raise AssertionError("ws_connect must not be called")

    monkeypatch.setattr(client.session, "ws_connect", _no_connect)
    ws = SiloWebSocketClient(hass, client, lambda channel: None)

    await ws._run()

    assert ws.connected is False


async def test_ws_ticket_refusal_exits_cleanly(hass, aioclient_mock, monkeypatch):
    """A 403 on the ticket request falls back to polling, without raising."""
    aioclient_mock.get(
        f"{BASE}/events/capabilities",
        json=data.events_capabilities_payload(allowed=True, channels=["sessions"]),
    )
    aioclient_mock.post(
        f"{BASE}/events/ws-ticket",
        status=403,
        json={"type": "permission_denied", "detail": "no scope"},
    )

    client = _make_silo_client(hass)

    async def _no_connect(*args: Any, **kwargs: Any):
        raise AssertionError("ws_connect must not be called")

    monkeypatch.setattr(client.session, "ws_connect", _no_connect)
    ws = SiloWebSocketClient(hass, client, lambda channel: None)

    await ws._run()

    assert ws.connected is False


def _register_live_server(aioclient_mock, *, channels: list[str]) -> None:
    """Register a server whose realtime lane is open."""
    aioclient_mock.get(
        f"{BASE}/events/capabilities",
        json=data.events_capabilities_payload(allowed=True, channels=channels),
    )
    aioclient_mock.post(
        f"{BASE}/events/ws-ticket", json=data.ws_ticket_payload("ticket-1")
    )


def _patch_ws_connect(
    monkeypatch, client: SiloClient, fakes: list[FakeWebSocket]
) -> list[tuple[str, dict[str, Any]]]:
    """Serve scripted websockets from the client session, recording calls."""
    calls: list[tuple[str, dict[str, Any]]] = []

    def ws_connect(url, **kwargs: Any) -> FakeWebSocket:
        calls.append((str(url), kwargs))
        return fakes.pop(0)

    monkeypatch.setattr(client.session, "ws_connect", ws_connect)
    return calls


@pytest.mark.parametrize(
    ("hello_payload", "expected_channels"),
    [
        ({"type": "hello"}, ["sessions", "scans"]),
        # Channels the server rejected in hello are not subscribed.
        ({"type": "hello", "available_channels": ["sessions"]}, ["sessions"]),
    ],
)
async def test_hello_subscribes_to_the_filtered_channels(
    hass, aioclient_mock, monkeypatch, hello_payload, expected_channels
):
    """The hello handshake subscribes to the wanted channels on offer."""
    _register_live_server(aioclient_mock, channels=["sessions", "scans", "maintenance"])
    client = _make_silo_client(hass)
    fake = FakeWebSocket([_text(hello_payload)])
    calls = _patch_ws_connect(monkeypatch, client, [fake])

    ws = SiloWebSocketClient(hass, client, lambda channel: None)
    ws.async_start()
    await _wait_until(lambda: bool(fake.sent))

    assert calls[0][0] == WS_URL
    assert calls[0][1]["protocols"] == [WS_PROTOCOL, "silo.ticket.ticket-1"]
    assert calls[0][1]["heartbeat"] == HEARTBEAT_SECONDS
    assert fake.sent == [
        {
            "type": "subscribe",
            "request_id": "req-1",
            "channels": expected_channels,
        }
    ]

    await ws.async_stop()


async def test_snapshots_and_events_invoke_the_callback(
    hass, aioclient_mock, monkeypatch
):
    """Snapshot and event frames on a subscribed channel refresh the poller."""
    _register_live_server(aioclient_mock, channels=["sessions", "scans"])
    client = _make_silo_client(hass)
    fake = FakeWebSocket(
        [
            _text({"type": "hello"}),
            _text({"type": "snapshot", "channel": "sessions"}),
            _text({"type": "event", "channel": "scans"}),
            _text({"type": "event", "channel": "maintenance"}),
        ]
    )
    _patch_ws_connect(monkeypatch, client, [fake])
    events: list[str] = []

    ws = SiloWebSocketClient(hass, client, events.append)
    ws.async_start()
    await _wait_until(lambda: len(events) == 2)

    # Only the subscribed channels come through, in order.
    assert events == ["sessions", "scans"]

    await ws.async_stop()


async def test_access_changed_triggers_a_reconnect(hass, aioclient_mock, monkeypatch):
    """An access change drops the socket and reconnects with a fresh ticket."""
    _register_live_server(aioclient_mock, channels=["sessions"])
    client = _make_silo_client(hass)
    first = FakeWebSocket([_text({"type": "hello"}), _text({"type": "access_changed"})])
    second = FakeWebSocket([_text({"type": "hello"})])
    calls = _patch_ws_connect(monkeypatch, client, [first, second])
    states: list[bool] = []
    real_sleep = asyncio.sleep
    sleeps: list[float] = []

    async def _fast_sleep(delay: float) -> None:
        sleeps.append(delay)
        await real_sleep(0)

    monkeypatch.setattr("custom_components.silo.ws.asyncio.sleep", _fast_sleep)

    ws = SiloWebSocketClient(
        hass, client, lambda channel: None, on_state_change=states.append
    )
    ws.async_start()
    await _wait_until(lambda: len(calls) == 2 and states == [True, False, True])

    # The second connection re-subscribed on a fresh ticket.
    assert second.sent, "the reconnected socket did not subscribe"
    assert 1 in sleeps  # the backoff before the reconnect

    await ws.async_stop()
    assert states[-1] is False


async def test_async_stop_cancels_cleanly(hass, aioclient_mock, monkeypatch):
    """Stopping closes the socket and settles the connection state."""
    _register_live_server(aioclient_mock, channels=["sessions"])
    client = _make_silo_client(hass)
    fake = FakeWebSocket([_text({"type": "hello"})])
    _patch_ws_connect(monkeypatch, client, [fake])
    states: list[bool] = []

    ws = SiloWebSocketClient(
        hass, client, lambda channel: None, on_state_change=states.append
    )
    ws.async_start()
    await _wait_until(lambda: states == [True])
    assert fake.sent  # subscribed and parked

    await ws.async_stop()

    assert ws.connected is False
    assert states[-1] is False
    assert fake.closed is True


async def test_ws_events_refresh_the_coordinator_instantly(
    hass, silo, mock_config_entry
):
    """Realtime events refresh on the leading edge, not HA's 10 s cooldown."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator
    debouncer = coordinator._debounced_refresh
    assert debouncer.cooldown == 0.2
    assert debouncer.immediate is True

    # A requested refresh runs immediately, without waiting for a cooldown.
    calls_before = silo.sessions_calls
    await coordinator.async_request_refresh()
    assert silo.sessions_calls == calls_before + 1
