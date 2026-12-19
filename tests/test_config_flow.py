"""Config and options flow tests."""

from __future__ import annotations

from datetime import timedelta

import pytest
from custom_components.silo.const import (
    CONF_API_KEY,
    CONF_ENABLE_SENSORS,
    CONF_EXCLUDE_USERS,
    CONF_INCLUDE_USERS,
    CONF_REALTIME_API_KEY,
    CONF_UPDATE_INTERVAL,
    CONF_URL,
    CONF_VERIFY_SSL,
    DOMAIN,
)
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntryState,
)
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from . import data
from .const import INSTALLATION_ID, MOCK_API_KEY, MOCK_REALTIME_KEY, MOCK_URL

BASE = f"{MOCK_URL}/api/v2"
MOVED_URL = "http://moved.test"
OTHER_URL = "http://other.test"
OTHER_SERVER_ID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"


def _register_server(
    aioclient_mock,
    *,
    version: int = 2,
    base: str = BASE,
    identity_status: int = 200,
    installation_id: str = INSTALLATION_ID,
    realtime_allowed: bool = False,
    realtime_status: int = 200,
) -> None:
    """Register a full fake Silo server, at an arbitrary base URL."""
    aioclient_mock.get(
        f"{base}/system/info", json=data.system_info_payload(api_major=version)
    )
    aioclient_mock.get(
        f"{base}/system/identity",
        status=identity_status,
        json=data.system_identity_payload(installation_id),
    )
    aioclient_mock.get(
        f"{base}/playback/capabilities",
        json=data.playback_capabilities_payload(installation_id),
    )
    aioclient_mock.get(
        f"{base}/admin/sessions/capabilities",
        json=data.session_capabilities_payload(),
    )
    aioclient_mock.get(
        f"{base}/admin/sessions/command-capabilities",
        json=data.command_capabilities_payload(),
    )
    aioclient_mock.get(f"{base}/admin/sessions", json=data.sessions_payload([]))
    aioclient_mock.get(f"{base}/admin/stats", json=data.stats_payload())
    if realtime_status != 200:
        aioclient_mock.get(
            f"{base}/events/capabilities",
            status=realtime_status,
            json={"type": "authentication_required", "detail": "no key"},
        )
    else:
        aioclient_mock.get(
            f"{base}/events/capabilities",
            json=data.events_capabilities_payload(allowed=realtime_allowed),
        )
    aioclient_mock.get(
        f"{base}/admin/requests/counts", json=data.request_counts_payload()
    )
    aioclient_mock.get(f"{base}/admin/server/status", json=data.server_status_payload())
    aioclient_mock.get(
        f"{base}/admin/system/resources", json=data.system_resources_payload()
    )
    aioclient_mock.get(
        f"{base}/admin/autoscan/status", json=data.autoscan_status_payload()
    )
    aioclient_mock.get(f"{base}/admin/backups", json=data.backups_payload())
    aioclient_mock.get(f"{base}/admin/devices", json=data.devices_payload([]))
    aioclient_mock.get(f"{base}/libraries", json=data.libraries_payload([]))


async def test_user_flow_creates_the_entry(hass, aioclient_mock):
    """A reachable server with an admin key creates the entry."""
    _register_server(aioclient_mock)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MOCK_URL,
            CONF_API_KEY: MOCK_API_KEY,
            CONF_VERIFY_SSL: False,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Silo (silo.test)"
    assert result["data"][CONF_URL] == MOCK_URL
    assert result["data"][CONF_API_KEY] == MOCK_API_KEY
    assert result["result"].unique_id == INSTALLATION_ID


async def test_user_flow_normalizes_the_url(hass, aioclient_mock):
    """A URL without a scheme is completed instead of refused."""
    _register_server(aioclient_mock)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: "silo.test/",
            CONF_API_KEY: MOCK_API_KEY,
            CONF_VERIFY_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_URL] == MOCK_URL


async def test_user_flow_refuses_another_scheme(hass):
    """Only HTTP(S) servers are accepted."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: "ftp://silo.test", CONF_API_KEY: MOCK_API_KEY},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_URL: "invalid_url"}


async def test_user_flow_reports_a_refused_key(hass, aioclient_mock):
    """A 401 on the administrator view is an authentication failure."""
    aioclient_mock.get(f"{BASE}/system/info", json=data.system_info_payload())
    aioclient_mock.get(
        f"{BASE}/admin/sessions/capabilities",
        status=401,
        json={"type": "authentication_required", "detail": "no key"},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MOCK_URL,
            CONF_API_KEY: "bad",  # pragma: allowlist secret
            CONF_VERIFY_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_user_flow_reports_a_non_admin_key(hass, aioclient_mock):
    """A regular account cannot read the administrator session view."""
    aioclient_mock.get(f"{BASE}/system/info", json=data.system_info_payload())
    aioclient_mock.get(
        f"{BASE}/admin/sessions/capabilities",
        status=403,
        json={"type": "permission_denied", "detail": "admin only"},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: MOCK_URL, CONF_API_KEY: MOCK_API_KEY, CONF_VERIFY_SSL: False},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "not_admin"}


async def test_user_flow_reports_an_older_api(hass, aioclient_mock):
    """A server that does not serve API v2 is refused."""
    _register_server(aioclient_mock, version=1)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: MOCK_URL, CONF_API_KEY: MOCK_API_KEY, CONF_VERIFY_SSL: False},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unsupported_api"}


async def test_user_flow_reports_an_unreachable_server(hass, aioclient_mock):
    """A network failure is reported as a connection error."""
    aioclient_mock.get(f"{BASE}/system/info", exc=OSError("boom"))

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: MOCK_URL, CONF_API_KEY: MOCK_API_KEY, CONF_VERIFY_SSL: False},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reauth_updates_the_key(hass, silo, mock_config_entry):
    """Reauthentication replaces the stored key."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_REAUTH, "entry_id": mock_config_entry.entry_id},
        data=mock_config_entry.data,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_API_KEY: "sa_renewed"},  # pragma: allowlist secret
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert (
        mock_config_entry.data[CONF_API_KEY] == "sa_renewed"  # pragma: allowlist secret
    )
    assert mock_config_entry.state is not None


async def test_options_flow_stores_the_settings(hass, silo, mock_config_entry):
    """The options flow persists the polling interval and filters."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_UPDATE_INTERVAL: 30,
            CONF_ENABLE_SENSORS: False,
            CONF_INCLUDE_USERS: "tristan",
            CONF_EXCLUDE_USERS: "",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options[CONF_UPDATE_INTERVAL] == 30
    assert mock_config_entry.options[CONF_INCLUDE_USERS] == "tristan"


@pytest.mark.parametrize("value", ["tristan, pauline", "tristan;pauline"])
async def test_user_option_lists_accept_separators(hass, silo, entry_factory, value):
    """Comma and semicolon separated user lists both work."""
    silo.sessions = [data.movie_session(), data.episode_session()]
    mock_config_entry = entry_factory(options={CONF_INCLUDE_USERS: value})

    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert len(hass.states.async_entity_ids("media_player")) == 2


async def test_excluded_user_is_ignored(hass, silo, entry_factory):
    """An excluded account produces no entity."""
    silo.sessions = [data.movie_session(), data.episode_session()]
    mock_config_entry = entry_factory(options={CONF_EXCLUDE_USERS: "pauline"})

    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    states = [
        hass.states.get(entity_id)
        for entity_id in hass.states.async_entity_ids("media_player")
    ]
    assert len(states) == 1
    assert states[0].attributes["username"] == "tristan"


async def test_duplicate_server_is_aborted(hass, aioclient_mock, mock_config_entry):
    """Two entries cannot point at the same installation."""
    _register_server(aioclient_mock)
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: MOCK_URL, CONF_API_KEY: MOCK_API_KEY, CONF_VERIFY_SSL: False},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_uses_the_persisted_server_id(hass, aioclient_mock):
    """The entry unique id is the /system/identity server id."""
    _register_server(aioclient_mock, installation_id="server-1")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: MOCK_URL, CONF_API_KEY: MOCK_API_KEY, CONF_VERIFY_SSL: False},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "server-1"


async def test_user_flow_falls_back_to_the_installation_id(hass, aioclient_mock):
    """Without /system/identity the playback capabilities carry the id."""
    _register_server(aioclient_mock, identity_status=404)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: MOCK_URL, CONF_API_KEY: MOCK_API_KEY, CONF_VERIFY_SSL: False},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == INSTALLATION_ID


async def _reconfigure(hass, entry, updates: dict) -> dict:
    """Run the reconfigure flow on a set-up entry and return its result."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], updates)
    await hass.async_block_till_done()
    return result


async def test_reconfigure_updates_url_and_tls_keeping_the_key(
    hass, aioclient_mock, silo, mock_config_entry
):
    """A blank API key keeps the stored one; the server moved hosts."""
    _register_server(aioclient_mock, base=f"{MOVED_URL}/api/v2")
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await _reconfigure(
        hass,
        mock_config_entry,
        {CONF_URL: MOVED_URL, CONF_API_KEY: "", CONF_VERIFY_SSL: True},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_URL] == MOVED_URL
    assert mock_config_entry.data[CONF_API_KEY] == MOCK_API_KEY
    assert mock_config_entry.data[CONF_VERIFY_SSL] is True
    assert mock_config_entry.title == "Silo (moved.test)"
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_reconfigure_updates_the_api_key(hass, silo, mock_config_entry):
    """A filled API key replaces the stored one."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await _reconfigure(
        hass,
        mock_config_entry,
        {
            CONF_URL: MOCK_URL,
            CONF_API_KEY: "sa_renewed_key",  # pragma: allowlist secret
            CONF_VERIFY_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert (
        mock_config_entry.data[CONF_API_KEY]
        == "sa_renewed_key"  # pragma: allowlist secret
    )


async def test_reconfigure_reports_an_invalid_url(hass, silo, mock_config_entry):
    """A non-HTTP(S) URL is refused on reconfigure too."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_RECONFIGURE, "entry_id": mock_config_entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_URL: "ftp://silo.test", CONF_API_KEY: "", CONF_VERIFY_SSL: False},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_URL: "invalid_url"}


async def test_reconfigure_rejects_a_different_server(
    hass, aioclient_mock, silo, mock_config_entry
):
    """Reconfiguring onto another installation aborts with wrong_server."""
    _register_server(
        aioclient_mock, base=f"{OTHER_URL}/api/v2", installation_id=OTHER_SERVER_ID
    )
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await _reconfigure(
        hass,
        mock_config_entry,
        {CONF_URL: OTHER_URL, CONF_API_KEY: "", CONF_VERIFY_SSL: False},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_server"
    assert mock_config_entry.data[CONF_URL] == MOCK_URL


async def test_reconfigure_upgrades_a_legacy_url_unique_id(hass, silo, entry_factory):
    """A pre-0.4.0 entry named after its URL adopts the persisted server id."""
    entry = entry_factory(unique_id=MOCK_URL)
    entry.add_to_hass(hass)

    # A legacy URL unique id is not mistaken for another server, and the
    # reload after the reconfigure migrates it to the persisted server id.
    result = await _reconfigure(
        hass,
        entry,
        {
            CONF_URL: MOCK_URL,
            CONF_API_KEY: "sa_renewed_key",  # pragma: allowlist secret
            CONF_VERIFY_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == INSTALLATION_ID
    assert entry.data[CONF_API_KEY] == "sa_renewed_key"  # pragma: allowlist secret


__all__ = ["MockConfigEntry"]


async def test_user_flow_stores_the_realtime_key(hass, aioclient_mock):
    """A realtime key with the WebSocket scope is stored on the entry."""
    _register_server(aioclient_mock, realtime_allowed=True)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MOCK_URL,
            CONF_API_KEY: MOCK_API_KEY,
            CONF_REALTIME_API_KEY: MOCK_REALTIME_KEY,
            CONF_VERIFY_SSL: False,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_REALTIME_API_KEY] == MOCK_REALTIME_KEY
    assert result["data"][CONF_API_KEY] == MOCK_API_KEY


async def test_user_flow_omits_an_empty_realtime_key(hass, aioclient_mock):
    """An empty realtime field leaves the key out of the stored data."""
    _register_server(aioclient_mock)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MOCK_URL,
            CONF_API_KEY: MOCK_API_KEY,
            CONF_REALTIME_API_KEY: "",
            CONF_VERIFY_SSL: False,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_REALTIME_API_KEY not in result["data"]


async def test_user_flow_rejects_a_realtime_key_without_scope(hass, aioclient_mock):
    """A realtime key refused the WebSocket scope is a field error."""
    _register_server(aioclient_mock)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MOCK_URL,
            CONF_API_KEY: MOCK_API_KEY,
            CONF_REALTIME_API_KEY: MOCK_REALTIME_KEY,
            CONF_VERIFY_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {
        CONF_REALTIME_API_KEY: "invalid_realtime_scope"  # pragma: allowlist secret
    }


async def test_user_flow_reports_an_invalid_realtime_key(hass, aioclient_mock):
    """A realtime key the server refuses with 401 is an auth failure."""
    _register_server(aioclient_mock, realtime_status=401)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_URL: MOCK_URL,
            CONF_API_KEY: MOCK_API_KEY,
            CONF_REALTIME_API_KEY: MOCK_REALTIME_KEY,
            CONF_VERIFY_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {
        CONF_REALTIME_API_KEY: "invalid_auth"  # pragma: allowlist secret
    }


async def test_reconfigure_adds_a_realtime_key(hass, silo, mock_config_entry):
    """Reconfigure stores a realtime key that has the WebSocket scope."""
    silo.events_capabilities = data.events_capabilities_payload(allowed=True)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await _reconfigure(
        hass,
        mock_config_entry,
        {
            CONF_URL: MOCK_URL,
            CONF_API_KEY: "",
            CONF_REALTIME_API_KEY: MOCK_REALTIME_KEY,
            CONF_VERIFY_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data[CONF_REALTIME_API_KEY] == MOCK_REALTIME_KEY


async def test_reconfigure_keeps_the_realtime_key_when_blank(hass, silo, entry_factory):
    """Leaving the realtime field blank preserves the stored key."""
    silo.events_capabilities = data.events_capabilities_payload(allowed=True)
    entry = entry_factory(realtime_key=MOCK_REALTIME_KEY)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await _reconfigure(
        hass,
        entry,
        {
            CONF_URL: MOCK_URL,
            CONF_API_KEY: "",
            CONF_REALTIME_API_KEY: "",
            CONF_VERIFY_SSL: False,
        },
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_REALTIME_API_KEY] == MOCK_REALTIME_KEY


async def test_options_accept_a_two_second_interval(hass, silo, mock_config_entry):
    """The polling floor is 2 s for near-instant play/stop reactions."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_UPDATE_INTERVAL: 2,
            CONF_ENABLE_SENSORS: True,
            CONF_INCLUDE_USERS: "",
            CONF_EXCLUDE_USERS: "",
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options[CONF_UPDATE_INTERVAL] == 2
    assert mock_config_entry.runtime_data.coordinator.update_interval == timedelta(
        seconds=2
    )
