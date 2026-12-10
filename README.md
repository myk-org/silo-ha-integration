# Silo for Home Assistant

[![Tests](https://github.com/myk-org/silo-ha-integration/actions/workflows/tests.yml/badge.svg)](https://github.com/myk-org/silo-ha-integration/actions/workflows/tests.yml)
[![hassfest](https://github.com/myk-org/silo-ha-integration/actions/workflows/validate.yml/badge.svg)](https://github.com/myk-org/silo-ha-integration/actions/workflows/validate.yml)

Home Assistant custom integration for [Silo](https://siloserver.org/) media server. Exposes live playback clients as `media_player` entities (with title, series, season/episode, progress, presigned poster art, transcode details, and pause/resume/stop controls) plus watching count and library stat sensors.

Forked from [`TheBarnHome/silo-ha-integration`](https://github.com/TheBarnHome/silo-ha-integration) with fixes for `series_title`/`media_item_id` payloads, per-`device_id` client separation, URL-decoded client names, preserving user-renamed entities across restarts, redacted session diagnostics, and URL-encoded command paths.

## What It Exposes

| Type | Entity | Details |
| --- | --- | --- |
| `media_player` | One per Silo client (`account` + `client` + `platform` + `device_id`) | `playing` / `paused` / `idle`, title, series, season/episode, position, duration, presigned poster, user, profile, device ID, client IP, play method, node, source/target codecs & bitrates, hardware transcoding |
| `sensor` | Watching | Live playback session count |
| `sensor` | Movies, Series, Files, Users, Storage | Silo dashboard library statistics (optional) |
| service | `silo.send_message` | Show a message on a live session's player |
| service | `silo.terminate_session` | Revoke playback authority for a live session (harder than stop) |
| service | `silo.scan_library` | Trigger a library, subtree, or file scan |

## Parity with Plex

Silo's admin playback API exposes live session state and five sequenced commands:

| Capability | Plex | Silo |
| --- | --- | --- |
| Live playback state, user, device, codecs | Yes | Yes |
| Title, series, season/episode, position, duration, poster | Yes | Yes |
| Pause / resume / stop | Yes | Yes |
| Display message on player | No | Yes (`silo.send_message`) |
| Revoke session authority | No | Yes (`silo.terminate_session`) |
| Seek / volume / next-previous / `play_media` / `browse_media` | Yes | Not exposed by Silo's admin API |

The integration enables only the commands advertised by `GET /api/v2/admin/sessions/command-capabilities`.

## Requirements

- **Silo** serving native `/api/v2`
- **Home Assistant 2026.10+** (Python 3.14)
- An **unscoped Silo administrator API key** (Silo's `/api/v2/admin/sessions` and control endpoints require admin access and currently have no narrower scope)

## Installation (HACS)

1. In HACS: menu **⋮ → Custom repositories** → add `https://github.com/myk-org/silo-ha-integration`, category **Integration**.
2. Install **Silo** and restart Home Assistant.
3. Go to **Settings → Devices & Services → Add Integration → Silo**.

## Configuration

| Field | Value |
| --- | --- |
| Server URL | Internal URL (e.g. `http://192.168.10.44:8090` or `http://silo:8080`) or HTTPS URL |
| API Key | Silo → Admin → API Keys → new **unscoped** admin key |
| Verify SSL certificate | Disable only for HTTP or self-signed certificates |

Options (reload without restart):

- **Polling interval:** 2–300 s (default 10 s; use 2 s for near-instant automations — Silo's WebSocket ticket endpoint does not accept API keys).
- **Library stat sensors:** movies, series, files, users, storage.
- **Included / ignored users:** comma-separated account usernames.

## Behavior & Notes

- **Stable entity IDs:** client version/build suffixes are stripped from generated names, and user-customized entity IDs and device names are preserved across restarts.
- **Per-device separation:** when Silo includes `device_id`, identical devices logged into the same account (e.g. two NVIDIA Shields) stay separate entities rather than merging.
- **Sequenced commands:** each command uses a UUID `command_id` and monotonic sequence number, retrying once above `X-Silo-Latest-Sequence` on `409 Conflict`.
- **Diagnostics:** **Settings → Devices & Services → Silo → Download diagnostics** redacts the API key plus session PII (`client_ip`, `username`, `profile_name`, `device_id`, `session_id`) and presigned `poster_url` tokens.

## Development

```bash
python3.14 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/python -m pytest tests -q
.venv/bin/ruff check custom_components tests
.venv/bin/ruff format --check custom_components tests
```

## License

MIT — see [LICENSE](LICENSE).
