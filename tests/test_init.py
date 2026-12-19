"""Setup, entity creation and polling tests."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest
from custom_components.silo.api import SiloRateLimitError
from custom_components.silo.const import (
    CONF_UPDATE_INTERVAL,
    DOMAIN,
    EVENT_SESSION_PAUSED,
    EVENT_SESSION_RESUMED,
    EVENT_SESSION_STARTED,
    EVENT_SESSION_STOPPED,
)
from custom_components.silo.models import SiloSession
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from . import data
from .const import INSTALLATION_ID, MOCK_API_KEY, MOCK_REALTIME_KEY, MOCK_URL

LEGACY_KEY = "v1:7:silo_web:macos"


async def _setup(hass, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _refresh(hass, entry: MockConfigEntry) -> None:
    """Poll the server once, outside the cached TTL windows."""
    entry.runtime_data.coordinator._fetched_at.clear()
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


def _players(hass) -> list:
    return [
        hass.states.get(entity_id)
        for entity_id in hass.states.async_entity_ids("media_player")
    ]


def _player_for(hass, username: str):
    for state in _players(hass):
        if state and state.attributes.get("username") == username:
            return state
    raise AssertionError(f"no player for {username}")


async def test_setup_creates_one_player_per_client(hass, silo, mock_config_entry):
    """Two live clients produce two media players."""
    silo.sessions = [data.movie_session(), data.episode_session()]

    await _setup(hass, mock_config_entry)

    assert len(_players(hass)) == 2
    # Adding the text platform gave every player a message box.
    assert len(hass.states.async_entity_ids("text")) == 2

    tristan = _player_for(hass, "tristan")
    assert tristan.state == "playing"
    assert tristan.attributes["media_content_id"] == "9001"
    assert tristan.attributes["media_content_type"] == "movie"
    assert tristan.attributes["media_title"] == "Dune: Deuxième partie"
    assert tristan.attributes["media_duration"] == 9300
    assert tristan.attributes["media_position"] == 2110.5
    assert tristan.attributes["media_position_updated_at"] is not None
    assert tristan.attributes["session_id"] == "10"
    assert tristan.attributes["client_label"] == "Silo Web 1.4.2"
    assert tristan.attributes["play_method"] == "direct"
    assert tristan.attributes["stream_location"] == "local"
    assert tristan.attributes["node_display_name"] == "silo-worker-0"
    assert tristan.attributes["platform"] == "macOS"
    assert "media_series_title" not in tristan.attributes

    pauline = _player_for(hass, "pauline")
    assert pauline.state == "paused"
    assert pauline.attributes["media_title"] == "Qui est vivant ?"
    assert pauline.attributes["media_series_title"] == "Severance"
    assert pauline.attributes["media_season"] == 2
    assert pauline.attributes["media_episode"] == 3
    assert pauline.attributes["effective_play_method"] == "transcode"
    assert pauline.attributes["transcode_hw_accel"] == "qsv"
    assert pauline.attributes["target_resolution"] == "1080p"
    assert pauline.attributes["stream_location"] == "remote"


async def test_player_falls_back_to_idle(hass, silo, mock_config_entry):
    """A client that stops playing becomes idle, never unavailable."""
    silo.sessions = [data.movie_session()]
    await _setup(hass, mock_config_entry)
    entity_id = _player_for(hass, "tristan").entity_id
    assert hass.states.get(entity_id).state == "playing"

    silo.sessions = []
    await mock_config_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "idle"
    assert state.attributes.get("session_id") is None


async def test_polling_picks_up_a_new_session(hass, silo, mock_config_entry):
    """The coordinator interval is what discovers playback."""
    silo.sessions = []
    await _setup(hass, mock_config_entry)
    assert _players(hass) == []

    silo.sessions = [data.movie_session()]
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=11), fire_all=True
    )
    await hass.async_block_till_done()

    assert _player_for(hass, "tristan").state == "playing"


async def test_known_client_comes_back_idle(hass, silo, mock_config_entry):
    """A registered client keeps its entity across a restart."""
    mock_config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "media_player",
        "silo",
        f"{INSTALLATION_ID}:v1:7:silo_web:macos",
        suggested_object_id="silo_tristan",
        config_entry=mock_config_entry,
    )
    silo.sessions = []

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("media_player.silo_tristan")
    assert state is not None
    assert state.state == "idle"


async def test_watching_sensor_and_statistics(hass, silo, mock_config_entry):
    """The Plex-style counters are exposed on the server device."""
    silo.sessions = [data.movie_session(), data.episode_session()]

    await _setup(hass, mock_config_entry)

    sensors = {
        entity_id: hass.states.get(entity_id)
        for entity_id in hass.states.async_entity_ids("sensor")
    }
    values = {entity_id: state.state for entity_id, state in sensors.items()}
    assert any(state == "2" for state in values.values())
    assert "800" in values.values()  # total_movies
    assert "120" in values.values()  # total_shows
    assert "4" in values.values()  # total_users


async def test_sensors_can_be_disabled(hass, silo, entry_factory):
    """Disabling the option keeps only the always-on stream sensors."""
    silo.sessions = []
    entry = entry_factory(options={"enable_sensors": False})

    await _setup(hass, entry)

    registry = er.async_get(hass)
    keys = sorted(
        entry.unique_id
        for entry in er.async_entries_for_config_entry(registry, entry.entry_id)
        if entry.domain == "sensor"
    )
    # The stream counters stay on; stats, requests and diagnostics go.
    assert [key.rpartition(":")[2] for key in keys] == [
        "stream_bandwidth",
        "transcoding",
        "watching",
    ]


async def test_refused_key_starts_reauth(hass, silo, mock_config_entry):
    """A 401 on the session view triggers the reauthentication flow."""
    silo.sessions_status = 401
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == "reauth" for flow in flows)


async def test_update_interval_option_is_applied(hass, silo, entry_factory):
    """The polling interval comes from the options."""
    entry = entry_factory(options={CONF_UPDATE_INTERVAL: 30})

    await _setup(hass, entry)

    coordinator = entry.runtime_data.coordinator
    assert coordinator.update_interval == timedelta(seconds=30)


async def test_versioned_entity_is_renamed(hass, silo, mock_config_entry):
    """A 0.1.0 entity named after the app build is renamed on setup."""
    payload = data.iphone_session()
    session = SiloSession.from_payload(payload)
    assert session is not None
    key = session.client_key
    unique_id = f"{INSTALLATION_ID}:{key}"

    mock_config_entry.add_to_hass(hass)
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    device = devices.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{INSTALLATION_ID}:{key}")},
        name="Tristan · Silo iPhone 1.1.0 (build 68) (iOS)",
    )
    entities.async_get_or_create(
        "media_player",
        DOMAIN,
        unique_id,
        suggested_object_id="tristan_silo_iphone_1_1_0_build_68_ios",
        config_entry=mock_config_entry,
        device_id=device.id,
    )
    silo.sessions = [payload]

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        entities.async_get_entity_id("media_player", DOMAIN, unique_id)
        == "media_player.tristan_silo_iphone_ios"
    )
    renamed = devices.async_get(device.id)
    assert renamed is not None
    assert renamed.name == "Tristan · Silo iPhone (iOS)"
    assert hass.states.get("media_player.tristan_silo_iphone_ios") is not None


async def test_legacy_url_unique_id_is_migrated(hass, silo, entry_factory):
    """A pre-0.4.0 entry keyed by URL adopts the server id everywhere."""
    entry = entry_factory(unique_id=MOCK_URL)
    entry.add_to_hass(hass)
    entities = er.async_get(hass)
    devices = dr.async_get(hass)

    server_device = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, MOCK_URL)},
        name="Silo",
    )
    client_device = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{MOCK_URL}:{LEGACY_KEY}")},
        name="tristan · Silo Web (macOS)",
    )
    entities.async_get_or_create(
        "media_player",
        DOMAIN,
        f"{MOCK_URL}:{LEGACY_KEY}",
        suggested_object_id="legacy_tristan",
        config_entry=entry,
        device_id=client_device.id,
    )
    silo.sessions = [data.movie_session()]

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # The entry, the entity and both devices carry the new id prefix.
    assert entry.unique_id == INSTALLATION_ID
    assert (
        entities.async_get_entity_id(
            "media_player", DOMAIN, f"{INSTALLATION_ID}:{LEGACY_KEY}"
        )
        == "media_player.legacy_tristan"
    )
    assert (
        entities.async_get_entity_id("media_player", DOMAIN, f"{MOCK_URL}:{LEGACY_KEY}")
        is None
    )
    # The migration rewrote the existing entity instead of adding a new one.
    migrated_media_players = [
        reg_entry
        for reg_entry in er.async_entries_for_config_entry(entities, entry.entry_id)
        if reg_entry.domain == "media_player"
    ]
    assert len(migrated_media_players) == 1
    migrated_server = devices.async_get(server_device.id)
    assert migrated_server is not None
    assert (DOMAIN, INSTALLATION_ID) in migrated_server.identifiers
    migrated_client = devices.async_get(client_device.id)
    assert migrated_client is not None
    assert (DOMAIN, f"{INSTALLATION_ID}:{LEGACY_KEY}") in migrated_client.identifiers
    assert hass.states.get("media_player.legacy_tristan").state == "playing"


async def test_migration_is_skipped_when_another_entry_owns_the_id(
    hass, silo, entry_factory
):
    """A server id already owned by another entry is not taken over."""
    current = entry_factory()
    current.add_to_hass(hass)
    legacy = entry_factory(unique_id=MOCK_URL)
    legacy.add_to_hass(hass)
    silo.sessions = []

    assert await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done()

    assert legacy.unique_id == MOCK_URL
    assert current.unique_id == INSTALLATION_ID


@pytest.mark.parametrize(
    ("realtime_key", "shares_client"),
    [(MOCK_REALTIME_KEY, False), (None, True)],
)
async def test_realtime_key_gets_its_own_ws_client(
    hass, silo, entry_factory, realtime_key, shares_client
):
    """A stored realtime key drives a dedicated websocket client."""
    entry = entry_factory(realtime_key=realtime_key)
    await _setup(hass, entry)

    runtime = entry.runtime_data
    assert (runtime.ws._client is runtime.client) is shares_client
    if realtime_key:
        assert runtime.ws._client._api_key == MOCK_REALTIME_KEY
        assert runtime.client._api_key == MOCK_API_KEY


async def test_session_lifecycle_bus_events(hass, silo, mock_config_entry):
    """Play/stop/pause/resume transitions fire bus events, the first load none."""
    started = async_capture_events(hass, EVENT_SESSION_STARTED)
    stopped = async_capture_events(hass, EVENT_SESSION_STOPPED)
    paused = async_capture_events(hass, EVENT_SESSION_PAUSED)
    resumed = async_capture_events(hass, EVENT_SESSION_RESUMED)

    silo.sessions = []
    await _setup(hass, mock_config_entry)
    # The first poll is a baseline, not a transition.
    assert started == []

    silo.sessions = [data.movie_session()]
    await _refresh(hass, mock_config_entry)
    assert len(started) == 1
    assert started[0].data["username"] == "tristan"
    assert started[0].data["session_id"] == "10"
    assert started[0].data["media_title"] == "Dune: Deuxième partie"
    assert started[0].data["is_paused"] is False
    assert stopped == []

    silo.sessions = [data.movie_session(is_paused=True)]
    await _refresh(hass, mock_config_entry)
    assert len(paused) == 1
    assert paused[0].data["session_id"] == "10"

    silo.sessions = [data.movie_session()]
    await _refresh(hass, mock_config_entry)
    assert len(resumed) == 1
    assert resumed[0].data["session_id"] == "10"

    silo.sessions = []
    await _refresh(hass, mock_config_entry)
    assert len(stopped) == 1
    assert stopped[0].data["username"] == "tristan"
    assert len(started) == 1


@pytest.mark.parametrize(
    ("retry_after", "backoff"),
    [(45.0, 45.0), (None, 30.0)],
)
async def test_rate_limited_first_fetch_retries_after_the_backoff(
    hass, silo, mock_config_entry, retry_after, backoff
):
    """A 429 on a first fetch retries after the short delay, not the full TTL."""
    await _setup(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data.coordinator

    calls = 0

    async def fetcher() -> None:
        nonlocal calls
        calls += 1
        raise SiloRateLimitError("Rate limited by Silo", retry_after=retry_after)

    assert await coordinator._async_cached("probe", 300.0, None, fetcher) is None
    assert calls == 1

    # The stamp places the next fetch `backoff` seconds out, not 300.
    stored = coordinator._fetched_at["probe"]
    assert time.monotonic() - stored == pytest.approx(300.0 - backoff, abs=1.0)

    # Inside the backoff window the endpoint is not retried.
    assert await coordinator._async_cached("probe", 300.0, None, fetcher) is None
    assert calls == 1

    # Once the backoff has elapsed the fetch runs again.
    coordinator._fetched_at["probe"] = time.monotonic() - 301.0
    assert await coordinator._async_cached("probe", 300.0, None, fetcher) is None
    assert calls == 2
