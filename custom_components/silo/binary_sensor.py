"""Binary sensors describing the Silo server."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SiloRuntimeData
from .entity import SiloServerEntity
from .models import SiloSnapshot


def _positive_int(value: Any) -> bool:
    """Return True when value is a strictly positive integer."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_scanning(data: SiloSnapshot) -> bool:
    """Return True when autoscan reports active or running scans."""
    status = data.autoscan_status
    if status is None:
        return False
    return _positive_int(status.get("active_scans")) or _positive_int(
        status.get("running_scans")
    )


def _scanning_attrs(data: SiloSnapshot) -> dict[str, Any] | None:
    """Return autoscan activity attributes."""
    status = data.autoscan_status
    if status is None:
        return None
    return {
        "active_scans": status.get("active_scans"),
        "running_scans": status.get("running_scans"),
        "accepted_scans": status.get("accepted_scans"),
        "latest_event_at": status.get("latest_event_at"),
    }


def _health_mapping(data: SiloSnapshot) -> Mapping[str, Any] | None:
    """Return the health mapping from server_status, if present."""
    if data.server_status is None:
        return None
    health = data.server_status.get("health")
    return health if isinstance(health, Mapping) else None


def _dep_unhealthy(dependency: Any) -> bool:
    """Return True when a configured dependency reports ok=False."""
    if not isinstance(dependency, Mapping):
        return False
    if dependency.get("configured") is False:
        return False
    return dependency.get("ok") is False


def _dependency_problem(data: SiloSnapshot) -> bool:
    """Return True when postgres or redis is configured and unhealthy."""
    health = _health_mapping(data)
    if health is None:
        return False
    return _dep_unhealthy(health.get("postgres")) or _dep_unhealthy(health.get("redis"))


def _dependency_attrs(data: SiloSnapshot) -> dict[str, Any] | None:
    """Return postgres and redis health attributes."""
    health = _health_mapping(data)
    if health is None:
        return None
    postgres = health.get("postgres")
    redis = health.get("redis")
    pg_map = postgres if isinstance(postgres, Mapping) else {}
    redis_map = redis if isinstance(redis, Mapping) else {}
    return {
        "postgres_ok": pg_map.get("ok"),
        "postgres_latency_ms": pg_map.get("latency_ms"),
        "redis_ok": redis_map.get("ok"),
        "redis_latency_ms": redis_map.get("latency_ms"),
    }


def _backup_problem(data: SiloSnapshot) -> bool:
    """Return True when backups are enabled and the destination or last run failed."""
    backups = data.backups
    if backups is None or backups.get("enabled") is not True:
        return False
    if backups.get("destination_available") is False:
        return True
    last_run = backups.get("last_run")
    status = last_run.get("status") if isinstance(last_run, Mapping) else None
    return status not in (None, "complete", "running")


@dataclass(frozen=True, kw_only=True)
class SiloBinarySensorDescription(BinarySensorEntityDescription):
    """Describe a binary sensor derived from a SiloSnapshot."""

    value_fn: Callable[[SiloSnapshot], bool]
    available_fn: Callable[[SiloSnapshot], bool]
    attrs_fn: Callable[[SiloSnapshot], dict[str, Any] | None] | None = None


BINARY_SENSORS: tuple[SiloBinarySensorDescription, ...] = (
    SiloBinarySensorDescription(
        key="restart_required",
        translation_key="restart_required",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: bool(
            data.server_status is not None
            and data.server_status.get("restart_required")
        ),
        available_fn=lambda data: data.server_status is not None,
    ),
    SiloBinarySensorDescription(
        key="scanning",
        translation_key="scanning",
        device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=_is_scanning,
        available_fn=lambda data: data.autoscan_status is not None,
        attrs_fn=_scanning_attrs,
    ),
    SiloBinarySensorDescription(
        key="dependency_problem",
        translation_key="dependency_problem",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_dependency_problem,
        available_fn=lambda data: _health_mapping(data) is not None,
        attrs_fn=_dependency_attrs,
    ),
    SiloBinarySensorDescription(
        key="backup_problem",
        translation_key="backup_problem",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_backup_problem,
        available_fn=lambda data: data.backups is not None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create the server binary sensors."""
    runtime: SiloRuntimeData = entry.runtime_data
    async_add_entities(
        SiloBinarySensor(runtime, description) for description in BINARY_SENSORS
    )


class SiloBinarySensor(SiloServerEntity, BinarySensorEntity):
    """Binary sensor backed by a SiloSnapshot description."""

    entity_description: SiloBinarySensorDescription

    def __init__(
        self, runtime: SiloRuntimeData, description: SiloBinarySensorDescription
    ) -> None:
        """Initialize the binary sensor."""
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
    def is_on(self) -> bool | None:
        """Return the boolean state reported by the server."""
        data = self.coordinator.data
        if data is None or not self.entity_description.available_fn(data):
            return None
        return self.entity_description.value_fn(data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return optional extra state attributes for the binary sensor."""
        attrs_fn = self.entity_description.attrs_fn
        data = self.coordinator.data
        if (
            attrs_fn is None
            or data is None
            or not self.entity_description.available_fn(data)
        ):
            return None
        return attrs_fn(data)
