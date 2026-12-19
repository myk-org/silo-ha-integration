# Silo for Home Assistant

[![Tests](https://github.com/myk-org/silo-ha-integration/actions/workflows/tests.yml/badge.svg)](https://github.com/myk-org/silo-ha-integration/actions/workflows/tests.yml)
[![hassfest](https://github.com/myk-org/silo-ha-integration/actions/workflows/validate.yml/badge.svg)](https://github.com/myk-org/silo-ha-integration/actions/workflows/validate.yml)

Home Assistant custom integration for [Silo](https://siloserver.org/) media server. Exposes live playback clients as `media_player` entities with rich transcode telemetry, stream and library `sensor`s, operational `binary_sensor`s, per-library scan and backup `button`s, per-player `Send message` and `Terminate session` `button`s with a per-player `Message` draft `text` box, administrator services, and Home Assistant events for playback session transitions — updated in real time over a WebSocket when a realtime key is configured, with automatic polling fallback.

Forked from [`TheBarnHome/silo-ha-integration`](https://github.com/TheBarnHome/silo-ha-integration) with fixes for `series_title`/`media_item_id` payloads, per-`device_id` client separation, URL-decoded client names, preserved user renames across restarts, redacted session diagnostics, URL-encoded command paths, realtime event push, scoped API keys, and a reconfigure flow.

## What It Exposes

### Media players

One `media_player` per Silo client (`account` + `client` + `platform` + `device_id`):

- `playing` / `paused` / `idle`, title, series, season/episode, position, duration
- Accurate `position_updated_at` straight from the server, so Home Assistant extrapolates progress without drift
- Presigned poster artwork
- Episodes report the `tvshow` media content type, so Home Assistant's media player UI shows `<Series> S<season>E<episode>` under the episode title; for movies, `app_name` shows the client name
- Pause / resume / stop controls, enabled only for the commands the server advertises via `GET /api/v2/admin/sessions/command-capabilities`
- Linked via `via_device` to the Silo server hub device; hardware `model` and `serial_number` come from `/api/v2/admin/devices`
- Rich playback telemetry as attributes: `video_decision`, `audio_decision`, `transcode_audio`, `tone_map_mode`, `adaptation_reasons`, `subtitle`, `source_audio_language` / `source_audio_layout` / `source_audio_title`, `source_container`, source/target codecs and bitrates, `client_ip`, `stream_location`, `device_name`, `node_display_name`, `transcode_hw_accel`, and more

### Text & per-player buttons

One `Message` text box per player, attached to the same device as its `media_player` and available while that player is playing or paused (when the server accepts message commands). It holds the draft text for that player and does **not** auto-send on Enter or blur. Press the player's `Send message` button to send the draft to that playing user via Silo and clear it; `Terminate session` (when the server advertises `terminate`) revokes playback authority immediately.

### Sensors

| Group | Entities |
| --- | --- |
| Streams | `Watching` (live session count, with stream breakdown and `realtime_connected` attributes), `Transcoding`, `Stream Bandwidth` (Mbps) |
| Per-player | On each player device: `Play method`, `Resolution`, `Bitrate`, `Stream location`, `Video codec`, `Audio`, `Subtitles`, plus diagnostic `Client IP` and `Transcode reason` |
| Library stats (optional) | `Movies`, `Shows`, `Files`, `Users`, `Storage` (auto-scaled in B/kB/MB/GB/TB, with raw `bytes` attribute) |
| Media requests | `Requests Pending`, `Requests In Progress`, `Requests Failed` |
| Diagnostics | `Errors (24h)`, `Warnings (24h)` (disabled by default), `GPU Sessions`, `GPU Video Busy`, `GPU VRAM Used`, `Transcode Scratch Used`, `Last Backup`, `Watch Provider Sync Errors` |

### Binary sensors & buttons

- `binary_sensor`: `Scanning`, `Restart Required`, `Dependency Problem`, `Backup Problem`
- `button`: one `Scan <Library>` per configured library, `Create Backup`, and per-player `Send message` and `Terminate session` (available while that player is playing or paused, when the server advertises the command; terminate revokes playback authority immediately)

### Services / Actions

| Service | What it does |
| --- | --- |
| `silo.send_message` | Display a message on a live session's player |
| `silo.terminate_session` | Revoke a live session's playback authority (harder than stop) |
| `silo.scan_library` | Trigger a library, subtree, or single-file scan (accepts a library ID **or** name) |
| `silo.approve_request` | Approve a pending media request |
| `silo.decline_request` | Decline a pending media request |
| `silo.run_task` | Run a scheduled administrator task immediately |
| `silo.create_backup` | Trigger an on-demand database backup |

### Home Assistant events

Playback session transitions fire events on the Home Assistant bus, ready for automations:

`silo_session_started` · `silo_session_stopped` · `silo_session_paused` · `silo_session_resumed`

Each payload carries `session_id`, `device_id`, `username`, `profile_name`, `client_label`, `client_ip`, `stream_location`, `media_type`, `media_title`, `series_title`, `season_number`, `episode_number`, `play_method`, `is_paused`, plus `config_entry_id` and `server_id` for multi-server setups.

## Real-Time Push & Scoped API Keys

Real-time updates and full admin coverage pull in opposite directions on Silo's API:

- The realtime ticket endpoint (`POST /api/v2/events/ws-ticket`) only accepts a **scoped key with `admin:monitor:read`**.
- Several admin endpoints (`/admin/stats`, `/admin/backups`, `/admin/autoscan/status`, `/libraries`, `/scan`, request approvals, tasks) only accept an **unscoped administrator key**.

A single key therefore can't do both. For the **full feature set — real-time WebSocket push (`local_push`) plus every sensor, binary sensor, button, and action** — enter an **unscoped administrator key** as **API Key** and an optional **scoped `admin:monitor:read` key** as **Realtime API Key** (at setup or via **Reconfigure**). The integration uses each key for the endpoints that accept it.

Single-key setups still work:

- **Unscoped key only** — every sensor and action, updated via polling (no realtime push, since the ticket endpoint rejects unscoped keys).
- **Scoped key only** (`admin:monitor:read` + `admin:sessions:control`) — realtime push plus monitoring and playback controls; admin endpoints that need an unscoped key won't work.

Whenever the WebSocket is unavailable, the integration **automatically falls back to polling**; nothing breaks, updates are just less instant.

Bursts of incoming events are debounced into a single refresh.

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

## Requirements

- **Silo** serving native `/api/v2`
- **Home Assistant 2026.10+** (Python 3.14)
- A Silo API key — unscoped administrator for every sensor and action, and/or scoped (`admin:monitor:read` + `admin:sessions:control`) for realtime push and playback control (see [Real-Time Push](#real-time-push--scoped-api-keys))

## Installation (HACS)

1. In HACS: menu **⋮ → Custom repositories** → add `https://github.com/myk-org/silo-ha-integration`, category **Integration**.
2. Install **Silo** and restart Home Assistant.
3. Go to **Settings → Devices & Services → Add Integration → Silo**.

## Configuration & Reconfigure

| Field | Value |
| --- | --- |
| Server URL | Internal URL (e.g. `http://silo.local:8090` or `http://silo:8080`) or HTTPS URL |
| API Key | Silo → Admin → API Keys → unscoped administrator key (see [Real-Time Push](#real-time-push--scoped-api-keys)) |
| Realtime API Key | Optional scoped key with `admin:monitor:read` for real-time WebSocket push alongside the unscoped key — leave empty to poll only |
| Verify SSL certificate | Disable only for HTTP or self-signed certificates |

- **Reconfigure:** change the server URL, API keys, or TLS verification from the integration's **Reconfigure** menu without losing entities, automations, or history.
- **Stable server identity:** the config entry is keyed by the installation ID from `GET /api/v2/system/identity`, not the URL — point the entry at a new host and the device and entity registries migrate automatically.

Options (reload without restart):

- **Polling interval:** 2–300 s (default 10 s). A safety net while realtime push is active; lower it for near-instant automations when running polling-only.
- **Library stat sensors:** movies, shows, files, users, storage.
- **Included / ignored users:** comma-separated account usernames.

## Behavior & Notes

- **Stable entity IDs:** client version/build suffixes are stripped from generated names, and user-customized entity IDs and device names are preserved across restarts.
- **Per-device separation:** when Silo includes `device_id`, identical devices logged into the same account (e.g. two NVIDIA Shields) stay separate entities rather than merging.
- **Sequenced commands:** each command uses a UUID `command_id` and monotonic sequence number, retrying once above `X-Silo-Latest-Sequence` on `409 Conflict`.
- **Diagnostics:** **Settings → Devices & Services → Silo → Download diagnostics** redacts the API key plus session PII (`client_ip`, `username`, `profile_name`, `device_id`, `session_id`) and presigned `poster_url` tokens.

## Development

```bash
uv run --python 3.14 --with-requirements requirements_test.txt pytest tests -q
uv run --python 3.14 --with-requirements requirements_test.txt ruff check custom_components tests
uv run --python 3.14 --with-requirements requirements_test.txt ruff format --check custom_components tests
prek run --all-files
```

## License

MIT — see [LICENSE](LICENSE).
