"""Tests for the integration-wide Silo services."""

from __future__ import annotations

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from . import data


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _call(hass: HomeAssistant, service: str, data: dict) -> None:
    await hass.services.async_call("silo", service, data, blocking=True)


async def test_scan_library_by_id(hass: HomeAssistant, silo, mock_config_entry):
    """A raw library id is scanned as-is."""
    await _setup(hass, mock_config_entry)

    await _call(hass, "scan_library", {"library_id": "3", "path": "/media/films"})

    assert silo.scan_calls == [{"library_id": "3", "path": "/media/films"}]


async def test_scan_library_by_name_is_case_insensitive(
    hass: HomeAssistant, silo, mock_config_entry
):
    """A library name resolves to its id, whatever the case."""
    silo.libraries = [data.library_payload(library_id="3", name="Movies")]
    await _setup(hass, mock_config_entry)

    await _call(hass, "scan_library", {"library_id": "movies"})

    assert silo.scan_calls == [{"library_id": "3"}]


async def test_scan_library_falls_back_to_the_api(
    hass: HomeAssistant, silo, mock_config_entry
):
    """A snapshot without libraries resolves the name through the API."""
    await _setup(hass, mock_config_entry)
    # The coordinator cached an empty library list at setup; the server
    # reports one now, so the service falls back to a direct fetch.
    silo.libraries = [data.library_payload(library_id="3", name="Movies")]

    await _call(hass, "scan_library", {"library_id": "MOVIES"})

    assert silo.scan_calls == [{"library_id": "3"}]


async def test_scan_library_unknown_name_is_passed_through(
    hass: HomeAssistant, silo, mock_config_entry
):
    """An unresolvable name is sent to the server, which refuses it."""
    silo.libraries = [data.library_payload(library_id="3", name="Movies")]
    silo.scan_status = 404
    await _setup(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError, match="Silo library scan failed"):
        await _call(hass, "scan_library", {"library_id": "unknown"})

    assert silo.scan_calls == [{"library_id": "unknown"}]


async def test_scan_library_reports_errors(
    hass: HomeAssistant, silo, mock_config_entry
):
    """A server error surfaces as a Home Assistant error."""
    silo.scan_status = 500
    await _setup(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError, match="Silo library scan failed"):
        await _call(hass, "scan_library", {"library_id": "3"})


@pytest.mark.parametrize(
    ("service", "calls"),
    [
        ("approve_request", "approve_calls"),
        ("decline_request", "decline_calls"),
    ],
)
async def test_request_actions(
    hass: HomeAssistant, silo, mock_config_entry, service, calls
):
    """Approve and decline forward the id and the optional reason."""
    await _setup(hass, mock_config_entry)

    await _call(hass, service, {"request_id": "42", "reason": "ok"})

    assert getattr(silo, calls) == [("42", {"reason": "ok"})]


@pytest.mark.parametrize(
    ("service", "calls"),
    [
        ("approve_request", "approve_calls"),
        ("decline_request", "decline_calls"),
    ],
)
async def test_request_actions_refuse_an_empty_id(
    hass: HomeAssistant, silo, mock_config_entry, service, calls
):
    """An empty request id is a validation error, not a server call."""
    await _setup(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError, match="must not be empty"):
        await _call(hass, service, {"request_id": "  "})

    assert getattr(silo, calls) == []


@pytest.mark.parametrize(
    ("service", "calls"),
    [
        ("approve_request", "approve_calls"),
        ("decline_request", "decline_calls"),
    ],
)
async def test_request_actions_report_a_missing_request(
    hass: HomeAssistant, silo, mock_config_entry, service, calls
):
    """An unknown request id surfaces as a validation error."""
    silo.request_status = 404
    await _setup(hass, mock_config_entry)

    with pytest.raises(ServiceValidationError):
        await _call(hass, service, {"request_id": "42"})


async def test_run_task(hass: HomeAssistant, silo, mock_config_entry):
    """Run task triggers a scheduled administrator task."""
    await _setup(hass, mock_config_entry)

    await _call(hass, "run_task", {"task_key": "library_cleanup"})

    assert silo.task_runs == ["library_cleanup"]


async def test_run_task_reports_errors(hass: HomeAssistant, silo, mock_config_entry):
    """A refused task surfaces as a Home Assistant error."""
    silo.task_status = 500
    await _setup(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError, match="Silo task run failed"):
        await _call(hass, "run_task", {"task_key": "library_cleanup"})


async def test_create_backup_service(hass: HomeAssistant, silo, mock_config_entry):
    """The backup service triggers an on-demand database backup."""
    await _setup(hass, mock_config_entry)

    await _call(hass, "create_backup", {})

    assert silo.backup_calls == 1


async def test_create_backup_service_reports_errors(
    hass: HomeAssistant, silo, mock_config_entry
):
    """A failed backup surfaces as a Home Assistant error."""
    silo.backup_status = 500
    await _setup(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError, match="Silo backup creation failed"):
        await _call(hass, "create_backup", {})
