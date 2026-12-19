"""Fixtures for the Silo integration tests."""

from __future__ import annotations

import re
from typing import Any

import pytest
from custom_components.silo.const import (
    CONF_API_KEY,
    CONF_REALTIME_API_KEY,
    CONF_URL,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from . import data as data_defaults
from .const import INSTALLATION_ID, MOCK_API_KEY, MOCK_URL

pytest_plugins = ["pytest_homeassistant_custom_component"]

COMMAND_PATTERN = re.compile(
    rf"{re.escape(MOCK_URL)}/api/v2/admin/sessions/[^/]+"
    r"/(pause|resume|stop|message|terminate)"
)

REQUEST_ACTION_PATTERN = re.compile(
    rf"{re.escape(MOCK_URL)}/api/v2/admin/requests/[^/]+/(approve|decline)"
)

TASK_PATTERN = re.compile(rf"{re.escape(MOCK_URL)}/api/v2/admin/tasks/[^/]+/run")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components/silo in every test."""
    yield


class SiloMock:
    """Fake Silo server backed by aiohttp mocks."""

    def __init__(self, aioclient_mock) -> None:
        """Register every endpoint the integration reads."""
        self._mock = aioclient_mock
        self.base = f"{MOCK_URL}/api/v2"
        self.sessions: list[dict[str, Any]] = []
        self.actions: list[str] = list(data_defaults.DEFAULT_ACTIONS)
        self.stats: dict[str, Any] = data_defaults.stats_payload()
        self.command_calls: list[tuple[str, dict[str, Any]]] = []
        self.scan_calls: list[dict[str, Any]] = []
        # Latest sequence the server reports on a stale refusal, once.
        self.stale_latest: int | None = None
        self.command_status: int = 202
        self.scan_status: int = 202
        self.sessions_status: int = 200
        self.sessions_calls = 0
        # v0.4.0 endpoints. Optional documents can be cleared (None) by a
        # test to make the mock answer 404, the way a key without the scope
        # would.
        self.system_identity: dict[str, Any] = data_defaults.system_identity_payload()
        self.events_capabilities: dict[str, Any] = (
            data_defaults.events_capabilities_payload()
        )
        self.devices: list[dict[str, Any]] = []
        self.libraries: list[dict[str, Any]] = []
        self.request_counts: dict[str, Any] | None = (
            data_defaults.request_counts_payload()
        )
        self.server_status: dict[str, Any] | None = (
            data_defaults.server_status_payload()
        )
        self.resources: dict[str, Any] | None = data_defaults.system_resources_payload()
        self.autoscan_status: dict[str, Any] | None = (
            data_defaults.autoscan_status_payload()
        )
        self.backups: dict[str, Any] | None = data_defaults.backups_payload()
        self.ws_ticket: dict[str, Any] = data_defaults.ws_ticket_payload()
        self.backup_calls = 0
        self.backup_status: int = 202
        self.approve_calls: list[tuple[str, dict[str, Any]]] = []
        self.decline_calls: list[tuple[str, dict[str, Any]]] = []
        self.request_status: int = 202
        self.task_runs: list[str] = []
        self.task_status: int = 202
        self._install()

    def _install(self) -> None:
        from . import data

        self._mock.get(f"{self.base}/system/info", json=data.system_info_payload())
        self._mock.get(
            f"{self.base}/system/identity", side_effect=self._identity_response
        )
        self._mock.get(
            f"{self.base}/playback/capabilities",
            json=data.playback_capabilities_payload(),
        )
        self._mock.get(
            f"{self.base}/events/capabilities",
            side_effect=self._events_capabilities_response,
        )
        self._mock.post(
            f"{self.base}/events/ws-ticket", side_effect=self._ws_ticket_response
        )
        self._mock.get(
            f"{self.base}/admin/sessions/capabilities",
            json=data.session_capabilities_payload(),
        )
        self._mock.get(
            f"{self.base}/admin/sessions/command-capabilities",
            side_effect=self._capabilities_response,
        )
        self._mock.get(
            f"{self.base}/admin/sessions", side_effect=self._sessions_response
        )
        self._mock.get(f"{self.base}/admin/stats", side_effect=self._stats_response)
        self._mock.get(
            f"{self.base}/admin/requests/counts",
            side_effect=self._request_counts_response,
        )
        self._mock.get(
            f"{self.base}/admin/server/status",
            side_effect=self._server_status_response,
        )
        self._mock.get(
            f"{self.base}/admin/system/resources",
            side_effect=self._resources_response,
        )
        self._mock.get(
            f"{self.base}/admin/autoscan/status",
            side_effect=self._autoscan_status_response,
        )
        self._mock.get(f"{self.base}/admin/backups", side_effect=self._backups_response)
        self._mock.post(f"{self.base}/admin/backups", side_effect=self._backup_response)
        self._mock.post(REQUEST_ACTION_PATTERN, side_effect=self._request_action)
        self._mock.post(TASK_PATTERN, side_effect=self._task_response)
        self._mock.get(f"{self.base}/admin/devices", side_effect=self._devices_response)
        self._mock.get(f"{self.base}/libraries", side_effect=self._libraries_response)
        self._mock.post(COMMAND_PATTERN, side_effect=self._command_response)
        self._mock.post(f"{self.base}/scan", side_effect=self._scan_response)

    async def _identity_response(self, method, url, payload):
        return AiohttpClientMockResponse(method, url, json=self.system_identity)

    async def _events_capabilities_response(self, method, url, payload):
        return AiohttpClientMockResponse(method, url, json=self.events_capabilities)

    async def _ws_ticket_response(self, method, url, payload):
        if self.ws_ticket_status >= 400:
            return AiohttpClientMockResponse(
                method,
                url,
                status=self.ws_ticket_status,
                json={"type": "permission_denied", "detail": "no scope"},
            )
        return AiohttpClientMockResponse(method, url, json=self.ws_ticket)

    async def _devices_response(self, method, url, payload):
        from . import data as payloads

        return AiohttpClientMockResponse(
            method, url, json=payloads.devices_payload(self.devices)
        )

    async def _libraries_response(self, method, url, payload):
        from . import data as payloads

        return AiohttpClientMockResponse(
            method, url, json=payloads.libraries_payload(self.libraries)
        )

    async def _request_counts_response(self, method, url, payload):
        return self._payload_or_not_found(method, url, self.request_counts)

    async def _server_status_response(self, method, url, payload):
        return self._payload_or_not_found(method, url, self.server_status)

    async def _resources_response(self, method, url, payload):
        return self._payload_or_not_found(method, url, self.resources)

    async def _autoscan_status_response(self, method, url, payload):
        return self._payload_or_not_found(method, url, self.autoscan_status)

    async def _backups_response(self, method, url, payload):
        return self._payload_or_not_found(method, url, self.backups)

    def _payload_or_not_found(self, method, url, payload_doc):
        """Answer the document, or a 404 problem when the test cleared it."""
        if payload_doc is None:
            return AiohttpClientMockResponse(
                method,
                url,
                status=404,
                json={"type": "not_found", "detail": "scope missing"},
            )
        return AiohttpClientMockResponse(method, url, json=payload_doc)

    async def _backup_response(self, method, url, payload):
        self.backup_calls += 1
        if self.backup_status >= 400:
            return AiohttpClientMockResponse(
                method,
                url,
                status=self.backup_status,
                json={"type": "server_error", "detail": "backup failed"},
            )
        return AiohttpClientMockResponse(
            method, url, status=self.backup_status, json={"queued": True}
        )

    async def _request_action(self, method, url, payload):
        match = REQUEST_ACTION_PATTERN.search(str(url))
        action = match.group(1) if match else "unknown"
        calls = self.approve_calls if action == "approve" else self.decline_calls
        request_id = str(url).rpartition(f"/{action}")[0].rpartition("/")[2]
        calls.append((request_id, dict(payload or {})))
        if self.request_status >= 400:
            return AiohttpClientMockResponse(
                method,
                url,
                status=self.request_status,
                json={"type": "not_found", "detail": "unknown request"},
            )
        return AiohttpClientMockResponse(
            method, url, status=self.request_status, json={"queued": True}
        )

    async def _task_response(self, method, url, payload):
        task_key = str(url).rpartition("/run")[0].rpartition("/")[2]
        self.task_runs.append(task_key)
        if self.task_status >= 400:
            return AiohttpClientMockResponse(
                method,
                url,
                status=self.task_status,
                json={"type": "not_found", "detail": "unknown task"},
            )
        return AiohttpClientMockResponse(
            method, url, status=self.task_status, json={"queued": True}
        )

    async def _capabilities_response(self, method, url, payload):
        from . import data as payloads

        return AiohttpClientMockResponse(
            method, url, json=payloads.command_capabilities_payload(self.actions)
        )

    async def _stats_response(self, method, url, payload):
        return AiohttpClientMockResponse(method, url, json=self.stats)

    async def _sessions_response(self, method, url, payload):
        from . import data as payloads

        self.sessions_calls += 1
        if self.sessions_status != 200:
            return AiohttpClientMockResponse(
                method,
                url,
                status=self.sessions_status,
                json={"type": "authentication_required", "detail": "no key"},
            )
        return AiohttpClientMockResponse(
            method, url, json=payloads.sessions_payload(self.sessions)
        )

    async def _command_response(self, method, url, payload):
        from . import data as payloads

        match = COMMAND_PATTERN.search(str(url))
        action = match.group(1) if match else "unknown"
        self.command_calls.append((action, dict(payload)))
        if self.stale_latest is not None:
            latest = self.stale_latest
            self.stale_latest = None
            return AiohttpClientMockResponse(
                method,
                url,
                status=409,
                json={
                    "type": "conflict",
                    "title": "Conflict",
                    "detail": (
                        "The command sequence is behind the session's "
                        "latest applied command."
                    ),
                },
                headers={"X-Silo-Latest-Sequence": str(latest)},
            )
        if self.command_status >= 400:
            return AiohttpClientMockResponse(
                method,
                url,
                status=self.command_status,
                json={"type": "conflict", "detail": "no realtime lane"},
            )
        return AiohttpClientMockResponse(
            method,
            url,
            status=self.command_status,
            json=payloads.receipt_payload(payload["command_id"], payload["sequence"]),
        )

    async def _scan_response(self, method, url, data):
        self.scan_calls.append(dict(data))
        if self.scan_status >= 400:
            return AiohttpClientMockResponse(
                method,
                url,
                status=self.scan_status,
                json={"type": "not_found", "detail": "unknown library"},
            )
        return AiohttpClientMockResponse(method, url, status=202, json={"queued": True})


@pytest.fixture
def silo(aioclient_mock) -> SiloMock:
    """Return the fake Silo server."""
    return SiloMock(aioclient_mock)


def _make_entry(realtime_key: str | None = None, **kwargs) -> MockConfigEntry:
    """Build a config entry pointing at the fake server."""
    kwargs.setdefault("unique_id", INSTALLATION_ID)
    entry_data = {
        CONF_URL: MOCK_URL,
        CONF_API_KEY: MOCK_API_KEY,
        CONF_VERIFY_SSL: False,
    }
    if realtime_key:
        entry_data[CONF_REALTIME_API_KEY] = realtime_key
    return MockConfigEntry(
        domain=DOMAIN,
        title="Silo (silo.test)",
        data=entry_data,
        **kwargs,
    )


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry pointing at the fake server."""
    return _make_entry()


@pytest.fixture
def entry_factory():
    """Return a factory to build entries with options."""
    return _make_entry
