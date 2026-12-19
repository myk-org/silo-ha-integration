"""Sensors describing the Silo server."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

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
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import SiloRuntimeData
from .entity import SiloServerEntity
from .models import SiloSnapshot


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


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create stream counters and, optionally, stats and diagnostic sensors."""
    runtime: SiloRuntimeData = entry.runtime_data
    entities: list[SensorEntity] = [
        SiloWatchingSensor(runtime),
        *(SiloSnapshotSensor(runtime, description) for description in STREAM_SENSORS),
    ]
    if runtime.coordinator.sensors_enabled:
        entities.extend(
            SiloStatsSensor(runtime, description) for description in STATS_SENSORS
        )
        entities.append(SiloStorageSensor(runtime))
        entities.extend(
            SiloSnapshotSensor(runtime, description)
            for description in (*REQUEST_SENSORS, *DIAGNOSTIC_SENSORS)
        )
    async_add_entities(entities)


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
