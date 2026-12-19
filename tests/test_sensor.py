"""Tests for the Silo server sensors."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from custom_components.silo.models import SiloSession
from custom_components.silo.sensor import SiloStorageSensor
from homeassistant.const import UnitOfInformation
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import async_get_platforms
from pytest_homeassistant_custom_component.common import MockConfigEntry

from . import data
from .const import INSTALLATION_ID


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Poll once, outside the cached TTL and capability windows."""
    coordinator = entry.runtime_data.coordinator
    coordinator._fetched_at.clear()
    coordinator._capabilities_at = 0.0
    await coordinator.async_refresh()
    await hass.async_block_till_done()


def _client_key(payload: dict[str, Any]) -> str:
    """Return the client key a session payload would own."""
    session = SiloSession.from_payload(payload)
    assert session is not None
    return session.client_key


def _sensor_entity_id(hass: HomeAssistant, key: str) -> str:
    """Return the entity id of one server sensor, by its unique id suffix."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", "silo", f"{INSTALLATION_ID}:{key}"
    )
    assert entity_id is not None, f"sensor {key} is missing"
    return entity_id


def _sensor_state(hass: HomeAssistant, key: str) -> Any:
    """Return the state object of one server sensor."""
    state = hass.states.get(_sensor_entity_id(hass, key))
    assert state is not None
    return state


async def test_watching_attributes_break_down_the_streams(
    hass: HomeAssistant, silo, mock_config_entry
):
    """The watching counter explains what the sessions are doing."""
    silo.sessions = [data.movie_session(), data.episode_session()]
    await _setup(hass, mock_config_entry)

    state = _sensor_state(hass, "watching")

    assert state.state == "2"
    assert state.attributes["direct_streams"] == 1
    assert state.attributes["transcode_streams"] == 1
    assert state.attributes["local_streams"] == 1
    assert state.attributes["remote_streams"] == 1
    assert state.attributes["total_bitrate_kbps"] == 22_000
    assert state.attributes["realtime_connected"] is False


async def test_stream_sensors_count_transcodes_and_bandwidth(
    hass: HomeAssistant, silo, mock_config_entry
):
    """Transcoding counts transcode sessions; bandwidth sums the bitrates."""
    silo.sessions = [data.movie_session(), data.episode_session()]
    await _setup(hass, mock_config_entry)

    transcoding = _sensor_state(hass, "transcoding")
    assert transcoding.state == "1"

    bandwidth = _sensor_state(hass, "stream_bandwidth")
    # 22 000 kbit/s is displayed in the suggested Mbit/s.
    assert float(bandwidth.state) == 22.0
    assert bandwidth.attributes["unit_of_measurement"] == "Mbit/s"


def _storage_sensor(hass: HomeAssistant) -> SiloStorageSensor:
    """Return the live storage sensor entity created by the platform."""
    for platform in async_get_platforms(hass, "silo"):
        for entity in platform.entities.values():
            if isinstance(entity, SiloStorageSensor):
                return entity
    raise AssertionError("storage sensor was not created")


@pytest.mark.parametrize(
    ("raw_bytes", "expected_value", "expected_unit"),
    [
        (512, 512.0, UnitOfInformation.BYTES),
        (12_340, 12.34, UnitOfInformation.KILOBYTES),
        (450_000_000, 450.0, UnitOfInformation.MEGABYTES),
        (512_500_000_000, 512.5, UnitOfInformation.GIGABYTES),
        (24_458_386_618_993, 24.46, UnitOfInformation.TERABYTES),
    ],
)
async def test_storage_auto_scales_human_friendly_units(
    hass: HomeAssistant,
    silo,
    mock_config_entry,
    raw_bytes: int,
    expected_value: float,
    expected_unit: UnitOfInformation,
):
    """The sensor auto-scales to B/kB/MB/GB/TB and pins its display unit."""
    silo.stats["total_storage_bytes"] = raw_bytes
    await _setup(hass, mock_config_entry)

    state = _sensor_state(hass, "storage")
    sensor = _storage_sensor(hass)

    assert float(state.state) == expected_value
    assert state.attributes["unit_of_measurement"] == expected_unit
    assert state.attributes["bytes"] == raw_bytes
    # The suggested display unit stays aligned with the scaled unit.
    assert sensor.suggested_unit_of_measurement is expected_unit
    assert sensor.suggested_unit_of_measurement == sensor.native_unit_of_measurement


async def test_storage_suggested_unit_is_none_without_stats(
    hass: HomeAssistant, silo, mock_config_entry
):
    """Without storage bytes there is no suggested unit to pin."""
    del silo.stats["total_storage_bytes"]
    await _setup(hass, mock_config_entry)

    sensor = _storage_sensor(hass)
    assert sensor.suggested_unit_of_measurement is None
    assert sensor.native_unit_of_measurement is UnitOfInformation.BYTES


@pytest.mark.parametrize(
    ("counts_overrides", "expected"),
    [
        ({}, ("2", "1", "0")),
        (
            {"needs_approval": 5, "in_progress": 3, "failed": 2},
            ("5", "3", "2"),
        ),
    ],
)
async def test_request_sensors(
    hass: HomeAssistant, silo, mock_config_entry, counts_overrides, expected
):
    """The media request counters follow the request counts document."""
    silo.request_counts = data.request_counts_payload(**counts_overrides)
    await _setup(hass, mock_config_entry)

    assert _sensor_state(hass, "requests_pending").state == expected[0]
    assert _sensor_state(hass, "requests_in_progress").state == expected[1]
    assert _sensor_state(hass, "requests_failed").state == expected[2]


async def test_request_sensors_are_unavailable_when_disabled(
    hass: HomeAssistant, silo, mock_config_entry
):
    """A server with requests turned off reports no request sensors."""
    silo.request_counts = data.request_counts_payload(requests_enabled=False)
    await _setup(hass, mock_config_entry)

    for key in ("requests_pending", "requests_in_progress", "requests_failed"):
        assert _sensor_state(hass, key).state == "unavailable"


async def test_health_sensors(hass: HomeAssistant, silo, mock_config_entry):
    """Errors are on by default; warnings stay opt-in."""
    silo.server_status = data.server_status_payload(errors_24h=3, warnings_24h=7)
    await _setup(hass, mock_config_entry)

    assert _sensor_state(hass, "errors_24h").state == "3"

    registry = er.async_get(hass)
    warnings_entry = registry.async_get_entity_id(
        "sensor", "silo", f"{INSTALLATION_ID}:warnings_24h"
    )
    assert warnings_entry is not None
    entry = registry.async_get(warnings_entry)
    assert entry is not None
    assert entry.disabled_by is not None


async def test_gpu_sensors(hass: HomeAssistant, silo, mock_config_entry):
    """GPU sessions, busy and VRAM are read from the resource document."""
    silo.resources = data.system_resources_payload(
        gpu=[
            {"sessions": 2, "video_busy_pct": 37.5, "vram_used_mb": 512},
            {"sessions": 1, "video_busy_pct": 10.0, "vram_used_mb": 128},
        ]
    )
    await _setup(hass, mock_config_entry)

    assert _sensor_state(hass, "gpu_sessions").state == "3"
    busy = _sensor_state(hass, "gpu_video_busy")
    assert float(busy.state) == 37.5
    assert busy.attributes["unit_of_measurement"] == "%"
    vram = _sensor_state(hass, "gpu_vram_used")
    assert float(vram.state) == 640
    assert vram.attributes["unit_of_measurement"] == "MiB"


async def test_transcode_scratch_sensor(hass: HomeAssistant, silo, mock_config_entry):
    """The scratch disk usage is reported as a percentage."""
    silo.resources = data.system_resources_payload(
        scratch_used_gb=4.0, scratch_total_gb=5.0
    )
    await _setup(hass, mock_config_entry)

    scratch = _sensor_state(hass, "transcode_scratch_used")
    assert float(scratch.state) == 80.0
    assert scratch.attributes["unit_of_measurement"] == "%"


async def test_gpu_sensors_are_unavailable_without_gpus(
    hass: HomeAssistant, silo, mock_config_entry
):
    """A server without GPUs reports no GPU sensors."""
    silo.resources = data.system_resources_payload(gpu=[])
    await _setup(hass, mock_config_entry)

    for key in ("gpu_sessions", "gpu_video_busy", "gpu_vram_used"):
        assert _sensor_state(hass, key).state == "unavailable"


async def test_last_backup_sensor(hass: HomeAssistant, silo, mock_config_entry):
    """The last backup is a UTC timestamp with run metadata and a count."""
    backups = data.backups_payload(last_success_at="2026-10-26T18:00:00")
    del backups["backup_count"]
    backups["backups"] = [{"id": "1"}, {"id": "2"}]
    silo.backups = backups
    await _setup(hass, mock_config_entry)

    state = _sensor_state(hass, "last_backup")

    # A timestamp without a zone is read as UTC.
    parsed = datetime.fromisoformat(state.state)
    assert parsed == datetime(2026, 10, 26, 18, tzinfo=UTC)
    assert state.attributes["last_run_status"] == "complete"
    # Without backup_count the exported list is counted instead.
    assert state.attributes["backup_count"] == 2
    assert state.attributes["destination_available"] is True
    assert state.attributes["busy"] is False


async def test_watch_provider_sync_errors(hass: HomeAssistant, silo, mock_config_entry):
    """Only registered providers count, with their per-provider details."""
    silo.stats = {
        **data.stats_payload(),
        "watch_providers": [
            data.watch_provider_payload(
                "testmdb", sync_errors_24h=2, failed_exports=1, scrobbles_24h=40
            ),
            data.watch_provider_payload(
                "unregistered", registered=False, sync_errors_24h=5
            ),
        ],
    }
    await _setup(hass, mock_config_entry)

    state = _sensor_state(hass, "watch_provider_sync_errors")

    assert state.state == "3"
    assert state.attributes["scrobbles_24h"] == 40
    providers = state.attributes["providers"]
    assert len(providers) == 1
    assert providers[0]["provider"] == "testmdb"
    assert providers[0]["sync_errors_24h"] == 2


async def test_watch_provider_sensor_is_unavailable_without_providers(
    hass: HomeAssistant, silo, mock_config_entry
):
    """A server without registered providers reports no sync errors."""
    await _setup(hass, mock_config_entry)

    assert _sensor_state(hass, "watch_provider_sync_errors").state == "unavailable"


async def test_player_sensors_split_the_stream_details(
    hass: HomeAssistant, silo, mock_config_entry
):
    """Each playback metric is its own per-player sensor."""
    payload = data.episode_session(
        adaptation_reasons=["bandwidth", "subtitle"],
        subtitle={"language": "fr", "codec": "srt"},
        source_audio_language="fr",
        transcode_audio=True,
    )
    silo.sessions = [payload]
    await _setup(hass, mock_config_entry)
    key = _client_key(payload)

    def _state(sensor_key: str) -> Any:
        return _sensor_state(hass, f"player_{sensor_key}:{key}")

    assert _state("play_method").state == "Transcode (QSV)"
    assert _state("resolution").state == "2160p → 1080p"
    bitrate = _state("bitrate")
    assert float(bitrate.state) == 4.0
    assert bitrate.attributes["unit_of_measurement"] == "Mbit/s"
    assert _state("stream_location").state == "Remote"
    assert _state("video_codec").state == "hevc → h264"
    assert _state("audio").state == "eac3 8ch → aac 2ch (fr)"
    assert _state("subtitles").state == "fr (srt)"
    assert _state("client_ip").state == "10.10.10.51"
    assert _state("transcode_reason").state == "bandwidth, subtitle"

    # When the session ends the play method idles; details are unavailable.
    silo.sessions = []
    await _refresh(hass, mock_config_entry)
    assert _state("play_method").state == "Idle"
    for sensor_key in (
        "resolution",
        "bitrate",
        "stream_location",
        "video_codec",
        "audio",
        "subtitles",
        "client_ip",
        "transcode_reason",
    ):
        assert _state(sensor_key).state == "unavailable"
