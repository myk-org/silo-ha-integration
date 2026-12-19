"""Sensors describing the Silo server and playback clients."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from homeassistant.components.media_player import DOMAIN as MEDIA_PLAYER_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfDataRate,
    UnitOfInformation,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .const import DOMAIN
from .coordinator import SiloCoordinator, SiloRuntimeData
from .entity import SiloEntity, SiloServerEntity
from .models import SiloSession, SiloSnapshot


def _int_or_zero(value: Any) -> int:
    """Return an integer value, or 0 when missing or non-numeric."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return 0


def _num_or_zero(value: Any) -> int | float:
    """Return a numeric value, or 0 when missing or non-numeric."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int | float):
        return value
    return 0


def _parse_utc_datetime(value: Any) -> datetime | None:
    """Parse an ISO 8601 timestamp string into an aware UTC datetime."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _requests_available(data: SiloSnapshot) -> bool:
    """Return True when media request counts are available and enabled."""
    return (
        data.request_counts is not None
        and data.request_counts.get("requests_enabled") is not False
    )


def _request_count(data: SiloSnapshot, key: str) -> int | None:
    """Return one media request counter from the snapshot."""
    if not _requests_available(data) or data.request_counts is None:
        return None
    value = data.request_counts.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _health_metric(data: SiloSnapshot, key: str) -> int | None:
    """Return an integer server health metric from server_status."""
    if data.server_status is None:
        return None
    health = data.server_status.get("health")
    if not isinstance(health, Mapping):
        return None
    value = health.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _gpus(data: SiloSnapshot) -> list[Mapping[str, Any]]:
    """Return the reported GPU entries from system resources."""
    if data.resources is None:
        return []
    raw = data.resources.get("gpu")
    if not isinstance(raw, list):
        return []
    return [gpu for gpu in raw if isinstance(gpu, Mapping)]


def _scratch_disk_used_pct(data: SiloSnapshot) -> float | None:
    """Return the transcode scratch disk usage percentage, if present."""
    if data.resources is None:
        return None
    system = data.resources.get("system")
    if not isinstance(system, Mapping):
        return None
    disks = system.get("disks")
    if not isinstance(disks, list):
        return None
    for disk in disks:
        if not isinstance(disk, Mapping):
            continue
        if disk.get("scratch") is True or disk.get("role") == "scratch":
            used = disk.get("used_gb")
            total = disk.get("total_gb")
            if (
                isinstance(used, int | float)
                and not isinstance(used, bool)
                and isinstance(total, int | float)
                and not isinstance(total, bool)
                and total > 0
            ):
                return round(used / total * 100, 1)
    return None


def _last_backup_timestamp(data: SiloSnapshot) -> datetime | None:
    """Return the timestamp of the last successful backup."""
    if data.backups is None:
        return None
    return _parse_utc_datetime(data.backups.get("last_success_at"))


def _last_backup_attrs(data: SiloSnapshot) -> dict[str, Any] | None:
    """Return diagnostic metadata for the last backup sensor."""
    backups = data.backups
    if backups is None:
        return None
    last_run = backups.get("last_run")
    last_run_status = (
        last_run.get("status")
        if isinstance(last_run, Mapping)
        else backups.get("last_run_status")
    )
    raw_count = backups.get("backup_count")
    if isinstance(raw_count, int) and not isinstance(raw_count, bool):
        backup_count: int | None = raw_count
    elif isinstance(backups.get("backups"), list):
        backup_count = len(backups["backups"])
    elif isinstance(backups.get("items"), list):
        backup_count = len(backups["items"])
    else:
        backup_count = None
    return {
        "last_run_status": last_run_status,
        "backup_count": backup_count,
        "destination_available": backups.get("destination_available"),
        "busy": backups.get("busy"),
    }


def _registered_watch_providers(data: SiloSnapshot) -> list[Mapping[str, Any]]:
    """Return registered watch provider rows from dashboard stats."""
    if data.stats is None:
        return []
    raw = data.stats.get("watch_providers")
    if not isinstance(raw, list):
        return []
    return [
        provider
        for provider in raw
        if isinstance(provider, Mapping) and provider.get("registered") is True
    ]


def _watch_provider_sync_errors(data: SiloSnapshot) -> int:
    """Sum sync errors and failed exports across registered watch providers."""
    return sum(
        _int_or_zero(p.get("sync_errors_24h")) + _int_or_zero(p.get("failed_exports"))
        for p in _registered_watch_providers(data)
    )


def _watch_provider_attrs(data: SiloSnapshot) -> dict[str, Any]:
    """Return per-provider sync details for watch_provider_sync_errors."""
    providers = _registered_watch_providers(data)
    return {
        "scrobbles_24h": sum(_int_or_zero(p.get("scrobbles_24h")) for p in providers),
        "providers": [
            {
                "provider": p.get("provider"),
                "display_name": p.get("display_name"),
                "sync_errors_24h": p.get("sync_errors_24h"),
                "failed_exports": p.get("failed_exports"),
                "scrobbles_24h": p.get("scrobbles_24h"),
                "last_sync_completed_at": p.get("last_sync_completed_at"),
            }
            for p in providers
        ],
    }


_STORAGE_UNITS: tuple[tuple[int, UnitOfInformation], ...] = (
    (1_000_000_000_000, UnitOfInformation.TERABYTES),
    (1_000_000_000, UnitOfInformation.GIGABYTES),
    (1_000_000, UnitOfInformation.MEGABYTES),
    (1_000, UnitOfInformation.KILOBYTES),
)


def _scale_storage(raw_bytes: int | float) -> tuple[float | int, UnitOfInformation]:
    """Scale raw byte count into a human-friendly SI unit."""
    for threshold, unit in _STORAGE_UNITS:
        if raw_bytes >= threshold:
            return round(raw_bytes / threshold, 2), unit
    return int(raw_bytes), UnitOfInformation.BYTES


_PLAY_METHOD_LABELS: dict[str, str] = {
    "direct": "Direct",
    "direct_stream": "Direct stream",
    "remux": "Remux",
    "transcode": "Transcode",
}


def _player_play_method(session: SiloSession | None) -> str:
    """Return the active play method label, or Idle when nothing is playing."""
    if session is None:
        return "Idle"
    method = (session.effective_play_method or session.play_method or "").strip()
    if not method:
        return "Playing"
    folded = method.casefold()
    if folded == "transcode":
        if session.transcode_hw_accel:
            return f"Transcode ({session.transcode_hw_accel.upper()})"
        return "Transcode"
    return _PLAY_METHOD_LABELS.get(folded, method.replace("_", " ").capitalize())


def _player_resolution(session: SiloSession | None) -> str | None:
    """Return the stream resolution, showing source -> target when transcoded."""
    if session is None:
        return None
    src = session.source_video_resolution
    target = session.target_resolution
    if session.is_transcoding and src and target and target != src:
        return f"{src} → {target}"
    return src or target


def _player_video_codec(session: SiloSession | None) -> str | None:
    """Return the video codec, showing source -> target when transcoded."""
    if session is None:
        return None
    src = session.source_video_codec
    target = session.target_video_codec
    video_transcoding = (
        session.video_decision.casefold() == "transcode"
        if session.video_decision
        else session.is_transcoding
    )
    if video_transcoding and src and target and src.casefold() != target.casefold():
        return f"{src} → {target}"
    return src or target


def _format_audio_track(codec: str | None, channels: int | None) -> str:
    """Format one audio codec and channel count compactly."""
    parts: list[str] = []
    if codec:
        parts.append(codec)
    if channels is not None and channels > 0:
        parts.append(f"{channels}ch")
    return " ".join(parts)


def _player_audio(session: SiloSession | None) -> str | None:
    """Return a compact audio summary for the active session."""
    if session is None:
        return None
    src = _format_audio_track(session.source_audio_codec, session.source_audio_channels)
    target = _format_audio_track(
        session.target_audio_codec, session.target_audio_channels
    )
    if (
        session.transcode_audio
        and src
        and target
        and src.casefold() != target.casefold()
    ):
        text = f"{src} → {target}"
    else:
        text = src or target
    if not text:
        return None
    if session.source_audio_language:
        return f"{text} ({session.source_audio_language})"
    return text


def _player_subtitles(session: SiloSession | None) -> str | None:
    """Return the active subtitle track description, or Off when none."""
    if session is None:
        return None
    if isinstance(session.subtitle, Mapping):
        raw_lang = session.subtitle.get("language")
        lang = raw_lang.strip() if isinstance(raw_lang, str) else ""
        if lang:
            raw_codec = session.subtitle.get("codec")
            codec = raw_codec.strip() if isinstance(raw_codec, str) else ""
            return f"{lang} ({codec})" if codec else lang
    return "Off"


def _player_transcode_reason(session: SiloSession | None) -> str | None:
    """Return transcode adaptation reasons, capped to HA's 255-char state limit."""
    if session is None or not session.adaptation_reasons:
        return None
    reason = ", ".join(session.adaptation_reasons)
    return f"{reason[:254]}…" if len(reason) > 255 else reason


@dataclass(frozen=True, kw_only=True)
class SiloStatsDescription(SensorEntityDescription):
    """Describe a dashboard statistic exposed as a sensor."""

    value_key: str


@dataclass(frozen=True, kw_only=True)
class SiloSnapshotSensorDescription(SensorEntityDescription):
    """Describe a sensor derived directly from a SiloSnapshot."""

    value_fn: Callable[[SiloSnapshot], StateType | datetime]
    available_fn: Callable[[SiloSnapshot], bool] = lambda _data: True
    attrs_fn: Callable[[SiloSnapshot], dict[str, Any] | None] | None = None


@dataclass(frozen=True, kw_only=True)
class SiloPlayerSensorDescription(SensorEntityDescription):
    """Describe one per-player playback sensor."""

    value_fn: Callable[[SiloSession | None], StateType]
    available_fn: Callable[[SiloSession | None], bool] = lambda session: (
        session is not None
    )


STATS_SENSORS: tuple[SiloStatsDescription, ...] = (
    SiloStatsDescription(
        key="movies",
        translation_key="movies",
        value_key="total_movies",
        icon="mdi:movie",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SiloStatsDescription(
        key="shows",
        translation_key="shows",
        value_key="total_shows",
        icon="mdi:television-classic",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SiloStatsDescription(
        key="files",
        translation_key="files",
        value_key="total_files",
        icon="mdi:file-multiple",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SiloStatsDescription(
        key="users",
        translation_key="users",
        value_key="total_users",
        icon="mdi:account-multiple",
        state_class=SensorStateClass.MEASUREMENT,
    ),
)

STREAM_SENSORS: tuple[SiloSnapshotSensorDescription, ...] = (
    SiloSnapshotSensorDescription(
        key="transcoding",
        translation_key="transcoding",
        icon="mdi:filmstrip",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: sum(1 for s in data.sessions if s.is_transcoding),
    ),
    SiloSnapshotSensorDescription(
        key="stream_bandwidth",
        translation_key="stream_bandwidth",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: sum(s.stream_bitrate_kbps or 0 for s in data.sessions),
    ),
)

REQUEST_SENSORS: tuple[SiloSnapshotSensorDescription, ...] = (
    SiloSnapshotSensorDescription(
        key="requests_pending",
        translation_key="requests_pending",
        icon="mdi:movie-open-plus",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: _request_count(data, "needs_approval"),
        available_fn=_requests_available,
    ),
    SiloSnapshotSensorDescription(
        key="requests_in_progress",
        translation_key="requests_in_progress",
        icon="mdi:download-circle-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: _request_count(data, "in_progress"),
        available_fn=_requests_available,
    ),
    SiloSnapshotSensorDescription(
        key="requests_failed",
        translation_key="requests_failed",
        icon="mdi:alert-circle-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: _request_count(data, "failed"),
        available_fn=_requests_available,
    ),
)

DIAGNOSTIC_SENSORS: tuple[SiloSnapshotSensorDescription, ...] = (
    SiloSnapshotSensorDescription(
        key="errors_24h",
        translation_key="errors_24h",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:alert-octagon-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: _health_metric(data, "errors_24h"),
        available_fn=lambda data: _health_metric(data, "errors_24h") is not None,
    ),
    SiloSnapshotSensorDescription(
        key="warnings_24h",
        translation_key="warnings_24h",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:alert-outline",
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        value_fn=lambda data: _health_metric(data, "warnings_24h"),
        available_fn=lambda data: _health_metric(data, "warnings_24h") is not None,
    ),
    SiloSnapshotSensorDescription(
        key="gpu_sessions",
        translation_key="gpu_sessions",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:expansion-card",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: sum(
            _int_or_zero(gpu.get("sessions")) for gpu in _gpus(data)
        ),
        available_fn=lambda data: bool(_gpus(data)),
    ),
    SiloSnapshotSensorDescription(
        key="gpu_video_busy",
        translation_key="gpu_video_busy",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:gauge",
        value_fn=lambda data: max(
            (_num_or_zero(gpu.get("video_busy_pct")) for gpu in _gpus(data)),
            default=0,
        ),
        available_fn=lambda data: bool(_gpus(data)),
    ),
    SiloSnapshotSensorDescription(
        key="gpu_vram_used",
        translation_key="gpu_vram_used",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.MEBIBYTES,
        suggested_display_precision=0,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: sum(
            _num_or_zero(gpu.get("vram_used_mb")) for gpu in _gpus(data)
        ),
        available_fn=lambda data: bool(_gpus(data)),
    ),
    SiloSnapshotSensorDescription(
        key="transcode_scratch_used",
        translation_key="transcode_scratch_used",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:harddisk",
        value_fn=_scratch_disk_used_pct,
        available_fn=lambda data: _scratch_disk_used_pct(data) is not None,
    ),
    SiloSnapshotSensorDescription(
        key="last_backup",
        translation_key="last_backup",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_last_backup_timestamp,
        available_fn=lambda data: data.backups is not None,
        attrs_fn=_last_backup_attrs,
    ),
    SiloSnapshotSensorDescription(
        key="watch_provider_sync_errors",
        translation_key="watch_provider_sync_errors",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:sync-alert",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_watch_provider_sync_errors,
        available_fn=lambda data: bool(_registered_watch_providers(data)),
        attrs_fn=_watch_provider_attrs,
    ),
)

PLAYER_SENSORS: tuple[SiloPlayerSensorDescription, ...] = (
    SiloPlayerSensorDescription(
        key="player_play_method",
        translation_key="player_play_method",
        icon="mdi:play-speed",
        value_fn=_player_play_method,
        available_fn=lambda _session: True,
    ),
    SiloPlayerSensorDescription(
        key="player_resolution",
        translation_key="player_resolution",
        icon="mdi:monitor-screenshot",
        value_fn=_player_resolution,
        available_fn=lambda session: _player_resolution(session) is not None,
    ),
    SiloPlayerSensorDescription(
        key="player_bitrate",
        translation_key="player_bitrate",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda session: (
            session.stream_bitrate_kbps if session is not None else None
        ),
        available_fn=lambda session: (
            session is not None and session.stream_bitrate_kbps is not None
        ),
    ),
    SiloPlayerSensorDescription(
        key="player_stream_location",
        translation_key="player_stream_location",
        icon="mdi:lan-connect",
        value_fn=lambda session: (
            session.stream_location.capitalize()
            if session is not None and session.stream_location
            else None
        ),
        available_fn=lambda session: (
            session is not None and bool(session.stream_location)
        ),
    ),
    SiloPlayerSensorDescription(
        key="player_video_codec",
        translation_key="player_video_codec",
        icon="mdi:video-outline",
        value_fn=_player_video_codec,
        available_fn=lambda session: _player_video_codec(session) is not None,
    ),
    SiloPlayerSensorDescription(
        key="player_audio",
        translation_key="player_audio",
        icon="mdi:volume-high",
        value_fn=_player_audio,
        available_fn=lambda session: _player_audio(session) is not None,
    ),
    SiloPlayerSensorDescription(
        key="player_subtitles",
        translation_key="player_subtitles",
        icon="mdi:subtitles-outline",
        value_fn=_player_subtitles,
    ),
    SiloPlayerSensorDescription(
        key="player_client_ip",
        translation_key="player_client_ip",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:ip-network-outline",
        value_fn=lambda session: session.client_ip if session is not None else None,
        available_fn=lambda session: session is not None and bool(session.client_ip),
    ),
    SiloPlayerSensorDescription(
        key="player_transcode_reason",
        translation_key="player_transcode_reason",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:information-outline",
        value_fn=_player_transcode_reason,
        available_fn=lambda session: (
            session is not None and bool(session.adaptation_reasons)
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create stream counters, per-player sensors and optional server sensors."""
    runtime: SiloRuntimeData = entry.runtime_data
    coordinator = runtime.coordinator
    player_sensors: dict[tuple[str, str], SiloPlayerSensor] = {}

    def _remove_player_sensor(sensor_key: str, client_key: str) -> None:
        player_sensors.pop((sensor_key, client_key), None)

    def _build_player_sensors(client_key: str) -> list[SiloPlayerSensor]:
        created: list[SiloPlayerSensor] = []
        for description in PLAYER_SENSORS:
            entity_key = (description.key, client_key)
            if entity_key in player_sensors:
                continue
            sensor = SiloPlayerSensor(
                coordinator, client_key, description, _remove_player_sensor
            )
            player_sensors[entity_key] = sensor
            created.append(sensor)
        return created

    entities: list[SensorEntity] = [
        SiloWatchingSensor(runtime),
        *(SiloSnapshotSensor(runtime, description) for description in STREAM_SENSORS),
    ]
    if coordinator.sensors_enabled:
        entities.extend(
            SiloStatsSensor(runtime, description) for description in STATS_SENSORS
        )
        entities.append(SiloStorageSensor(runtime))
        entities.extend(
            SiloSnapshotSensor(runtime, description)
            for description in (*REQUEST_SENSORS, *DIAGNOSTIC_SENSORS)
        )

    for key in _registered_client_keys(hass, entry, runtime):
        entities.extend(_build_player_sensors(key))

    data = coordinator.data
    if data is not None:
        for key in data.sessions_by_key:
            entities.extend(_build_player_sensors(key))

    async_add_entities(entities)

    @callback
    def _async_add_missing_player_sensors() -> None:
        """Add playback sensors for clients that started playing since the last poll."""
        snapshot = coordinator.data
        if snapshot is None:
            return
        new_entities: list[SiloPlayerSensor] = []
        for key in snapshot.sessions_by_key:
            new_entities.extend(_build_player_sensors(key))
        if new_entities:
            async_add_entities(new_entities)

    entry.async_on_unload(
        coordinator.async_add_listener(_async_add_missing_player_sensors)
    )


def _registered_client_keys(
    hass: HomeAssistant, entry: ConfigEntry, runtime: SiloRuntimeData
) -> Iterable[str]:
    """Return client keys already registered as player sensor or player entities."""
    base_prefix = f"{runtime.server.installation_id}:"
    player_prefix = f"{base_prefix}player_"
    legacy_prefix = f"{base_prefix}stream:"
    registry = er.async_get(hass)
    keys: list[str] = []
    seen: set[str] = set()
    for registry_entry in er.async_entries_for_config_entry(registry, entry.entry_id):
        if registry_entry.platform != DOMAIN:
            continue
        unique_id = registry_entry.unique_id or ""
        if registry_entry.domain == SENSOR_DOMAIN:
            if unique_id.startswith(legacy_prefix):
                key = unique_id[len(legacy_prefix) :]
            elif unique_id.startswith(player_prefix):
                _, sep, key = unique_id[len(base_prefix) :].partition(":")
                if not sep:
                    continue
            else:
                continue
        elif registry_entry.domain == MEDIA_PLAYER_DOMAIN and unique_id.startswith(
            base_prefix
        ):
            key = unique_id[len(base_prefix) :]
        else:
            continue
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


class SiloWatchingSensor(SiloServerEntity, SensorEntity):
    """Number of live playback sessions Silo reports."""

    _attr_translation_key = "watching"
    _attr_icon = "mdi:play-circle-outline"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, runtime: SiloRuntimeData) -> None:
        """Initialize the counter for one server."""
        super().__init__(runtime.coordinator)
        self._attr_unique_id = f"{runtime.server.installation_id}:watching"

    @property
    def native_value(self) -> int:
        """Return the number of live sessions."""
        data = self.coordinator.data
        return len(data.sessions) if data is not None else 0

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return stream breakdown and realtime connection status."""
        data = self.coordinator.data
        if data is None:
            return {}
        sessions = data.sessions
        transcoding = sum(1 for s in sessions if s.is_transcoding)
        return {
            "direct_streams": len(sessions) - transcoding,
            "transcode_streams": transcoding,
            "local_streams": sum(1 for s in sessions if s.is_local),
            "remote_streams": sum(1 for s in sessions if s.is_remote),
            "total_bitrate_kbps": sum(s.stream_bitrate_kbps or 0 for s in sessions),
            "realtime_connected": bool(data.ws_connected),
        }


class SiloStatsSensor(SiloServerEntity, SensorEntity):
    """One dashboard statistic of the Silo server."""

    entity_description: SiloStatsDescription

    def __init__(
        self, runtime: SiloRuntimeData, description: SiloStatsDescription
    ) -> None:
        """Initialize the statistic sensor."""
        super().__init__(runtime.coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{runtime.server.installation_id}:{description.key}"

    @property
    def available(self) -> bool:
        """Only expose a value once the statistics were read."""
        data = self.coordinator.data
        return super().available and data is not None and data.stats is not None

    @property
    def native_value(self) -> float | int | None:
        """Return the statistic Silo reported."""
        data = self.coordinator.data
        if data is None or data.stats is None:
            return None
        value = data.stats.get(self.entity_description.value_key)
        if isinstance(value, int | float) and not isinstance(value, bool):
            return value
        return None


class SiloStorageSensor(SiloServerEntity, SensorEntity):
    """Total storage used by the Silo server, auto-scaled to SI units."""

    _attr_translation_key = "storage"
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_suggested_display_precision = 1

    def __init__(self, runtime: SiloRuntimeData) -> None:
        """Initialize the storage sensor."""
        super().__init__(runtime.coordinator)
        self._attr_unique_id = f"{runtime.server.installation_id}:storage"

    def _raw_bytes(self) -> int | float | None:
        """Return raw total storage bytes from dashboard stats, if available."""
        data = self.coordinator.data
        if data is None or data.stats is None:
            return None
        value = data.stats.get("total_storage_bytes")
        if isinstance(value, int | float) and not isinstance(value, bool):
            return value
        return None

    @property
    def available(self) -> bool:
        """Only expose a value once storage bytes were read."""
        return super().available and self._raw_bytes() is not None

    @property
    def native_value(self) -> float | int | None:
        """Return the scaled storage size."""
        raw_bytes = self._raw_bytes()
        if raw_bytes is None:
            return None
        value, _ = _scale_storage(raw_bytes)
        return value

    @property
    def native_unit_of_measurement(self) -> UnitOfInformation:
        """Return the SI unit matching the current storage magnitude."""
        raw_bytes = self._raw_bytes()
        if raw_bytes is None:
            return UnitOfInformation.BYTES
        _, unit = _scale_storage(raw_bytes)
        return unit

    @property
    def suggested_unit_of_measurement(self) -> UnitOfInformation | None:
        """Keep the display unit aligned with the current scaled unit."""
        if self._raw_bytes() is None:
            return None
        return self.native_unit_of_measurement

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Expose exact raw byte count alongside the scaled state."""
        raw_bytes = self._raw_bytes()
        if raw_bytes is None:
            return None
        return {"bytes": int(raw_bytes)}


class SiloSnapshotSensor(SiloServerEntity, SensorEntity):
    """Sensor backed by a SiloSnapshot description."""

    entity_description: SiloSnapshotSensorDescription

    def __init__(
        self, runtime: SiloRuntimeData, description: SiloSnapshotSensorDescription
    ) -> None:
        """Initialize the snapshot-backed sensor."""
        super().__init__(runtime.coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{runtime.server.installation_id}:{description.key}"

    @property
    def available(self) -> bool:
        """Return True when the underlying snapshot data is present."""
        data = self.coordinator.data
        return (
            super().available
            and data is not None
            and self.entity_description.available_fn(data)
        )

    @property
    def native_value(self) -> StateType | datetime:
        """Return the derived sensor value."""
        data = self.coordinator.data
        if data is None or not self.entity_description.available_fn(data):
            return None
        return self.entity_description.value_fn(data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return optional extra state attributes for the sensor."""
        attrs_fn = self.entity_description.attrs_fn
        data = self.coordinator.data
        if (
            attrs_fn is None
            or data is None
            or not self.entity_description.available_fn(data)
        ):
            return None
        return attrs_fn(data)


class SiloPlayerSensor(SiloEntity, SensorEntity):
    """Per-player playback sensor backed by a SiloPlayerSensorDescription."""

    entity_description: SiloPlayerSensorDescription

    def __init__(
        self,
        coordinator: SiloCoordinator,
        key: str,
        description: SiloPlayerSensorDescription,
        on_remove: Callable[[str, str], None] | None = None,
    ) -> None:
        """Initialize one playback sensor for a client key."""
        super().__init__(coordinator)
        self._key = key
        self.entity_description = description
        self._remove_callback = on_remove
        self._attr_unique_id = (
            f"{coordinator.server.installation_id}:{description.key}:{key}"
        )

    async def async_will_remove_from_hass(self) -> None:
        """Drop this entity from the tracked map so a later session can recreate it."""
        await super().async_will_remove_from_hass()
        if self._remove_callback is not None:
            self._remove_callback(self.entity_description.key, self._key)

    @property
    def session(self) -> SiloSession | None:
        """Return the session currently held by this client, if any."""
        data = self.coordinator.data
        if data is None:
            return None
        return data.sessions_by_key.get(self._key)

    @property
    def device_info(self) -> DeviceInfo:
        """Attach to the playback client's existing device."""
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self.server.installation_id}:{self._key}")}
        )

    @property
    def available(self) -> bool:
        """Return True while the coordinator and underlying metric are available."""
        return super().available and self.entity_description.available_fn(self.session)

    @property
    def native_value(self) -> StateType:
        """Return the current sensor value for this playback client."""
        session = self.session
        if not self.entity_description.available_fn(session):
            return None
        return self.entity_description.value_fn(session)
