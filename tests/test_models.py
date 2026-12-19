"""Tests for the session models."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from custom_components.silo.models import (
    SiloDeviceInfo,
    SiloLibrary,
    SiloSession,
    SiloSnapshot,
)

from . import data


def test_key_is_stable_across_client_versions():
    """A client update must not rename the entity."""
    first = SiloSession.from_payload(
        data.movie_session(client_version="1.4.2", client_label="Silo Web 1.4.2")
    )
    second = SiloSession.from_payload(
        data.movie_session(client_version="1.5.0", client_label="Silo Web 1.5.0")
    )

    assert first is not None
    assert second is not None
    assert first.client_key == second.client_key
    assert first.platform == "macos"
    assert first.display_name == "tristan · Silo Web (macOS)"


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        # A client app update must not rename the entity.
        (data.iphone_session(), "Tristan · Silo iPhone (iOS)"),
        # A label that already names the platform is not suffixed again.
        (
            data.movie_session(
                username="tristan",
                device_id="dev-1",
                device_platform="android-tv",
                client_name="Silo Android TV",
                client_label="Silo Android TV",
            ),
            "tristan · Silo Android TV",
        ),
        (
            data.movie_session(
                username="Tristan",
                device_id="dev-1",
                device_platform="iOS",
                client_name="Silo iPhone",
                client_label="Silo iPhone",
            ),
            "Tristan · Silo iPhone (iOS)",
        ),
        (
            data.movie_session(
                username="tristan", client_name="Silo", client_label="Silo"
            ),
            "tristan · Silo (macOS)",
        ),
    ],
)
def test_display_name_has_no_version_or_repeated_platform(payload, expected):
    """Display names drop version/build noise and never repeat the platform."""
    session = SiloSession.from_payload(payload)

    assert session is not None
    assert session.display_name == expected


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Silo iPhone 1.1.0 (build 68)", "Silo iPhone"),
        ("Silo iPhone 1.1.0", "Silo iPhone"),
        ("Silo (build 68)", "Silo"),
        ("Chrome 142", "Chrome"),
        ("Silo Web", "Silo Web"),
        ("Silo", "Silo"),
    ],
)
def test_version_and_build_suffixes_are_stripped(label, expected):
    """Every label flavour Silo reports loses its build noise."""
    from custom_components.silo.models import strip_version

    assert strip_version(label) == expected


def test_two_accounts_never_share_an_entity():
    """The same device used by two accounts is two players."""
    first = SiloSession.from_payload(
        data.movie_session(user_id="7", username="tristan")
    )
    second = SiloSession.from_payload(
        data.movie_session(user_id="8", username="pauline")
    )

    assert first is not None
    assert second is not None
    assert first.client_key != second.client_key


@pytest.mark.parametrize(
    ("overrides", "platform"),
    [
        # A structured device_platform classifies without the labels.
        ({"device_platform": "android-tv"}, "android"),
        ({"device_platform": "Android TV"}, "android"),
        ({"device_platform": "iOS"}, "ios"),
        ({"device_platform": "iPadOS 26"}, "ios"),
        ({"device_platform": "Apple TV"}, "appletv"),
        ({"device_platform": "Fire TV"}, "firetv"),
        ({"device_platform": "macOS"}, "macos"),
        ({"device_platform": "Windows"}, "windows"),
        ({"device_platform": "Linux"}, "linux"),
        # Word-level match: "radios" is not iOS; the user agent wins.
        ({"device_platform": "radios"}, "macos"),
        # Without a device_platform the user agent classifies.
        ({"client_user_agent": data.WEB_USER_AGENT}, "macos"),
        ({"client_user_agent": data.TV_USER_AGENT}, "appletv"),
        (
            {
                "client_user_agent": (
                    "Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) "
                    "AppleWebKit/605.1.15 Version/26.0 Mobile/15E148 Safari/604.1"
                )
            },
            "ios",
        ),
        (
            {
                "client_user_agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "Chrome/142.0.0.0 Safari/537.36"
                )
            },
            "windows",
        ),
        (
            {
                "client_user_agent": (
                    "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 "
                    "Chrome/142.0.0.0 Mobile Safari/537.36"
                )
            },
            "android",
        ),
        ({"client_user_agent": "webOS.TV-2024/1.0"}, "webos"),
    ],
)
def test_platform_classification(overrides, platform):
    """The platform comes from device_platform, else the user agent."""
    session = SiloSession.from_payload(data.movie_session(**overrides))

    assert session is not None
    assert session.platform == platform


def test_unknown_agent_keeps_a_stable_fragment():
    """An unrecognized client keeps a deterministic identity fragment."""
    session = SiloSession.from_payload(
        data.movie_session(
            client_user_agent="SomePlayer/2.0", client_label="SomePlayer 2.0"
        )
    )

    assert session is not None
    assert re.fullmatch(r"[0-9a-f]{8}", session.platform)
    assert session.platform_label is None


def test_missing_fields_are_tolerated():
    """Only the two identifiers are required."""
    session = SiloSession.from_payload({"session_id": "1", "user_id": "2"})

    assert session is not None
    assert session.media_title is None
    assert session.position_seconds == 0.0
    assert session.is_paused is False
    assert session.updated_at is None


def test_payload_without_identifiers_is_ignored():
    """A row with no session identity cannot drive an entity."""
    assert SiloSession.from_payload({"media_title": "Dune"}) is None


def test_instants_are_parsed_as_utc():
    """RFC 3339 instants keep their instant and gain a UTC zone."""
    session = SiloSession.from_payload(data.movie_session())

    assert session is not None
    assert session.updated_at is not None
    assert session.updated_at.isoformat() == "2026-10-26T20:35:10.500000+00:00"
    assert session.started_at is not None
    assert session.started_at.utcoffset().total_seconds() == 0


def test_poster_is_absolutized_against_the_server():
    """Relative presigned posters are resolved, absolute ones kept."""
    relative = SiloSession.from_payload(data.movie_session())
    absolute = SiloSession.from_payload(
        data.movie_session(poster_url="https://cdn.example/x.jpg")
    )
    missing = SiloSession.from_payload(data.movie_session(poster_url=None))

    assert relative is not None
    assert absolute is not None
    assert missing is not None
    assert (
        relative.poster_url_absolute("http://silo.test/")
        == "http://silo.test/api/v2/images/poster/abc.jpg?exp=1&sig=x"
    )
    assert (
        absolute.poster_url_absolute("http://silo.test") == "https://cdn.example/x.jpg"
    )
    assert missing.poster_url_absolute("http://silo.test") is None


def test_episode_title_prefers_the_episode_name():
    """Plex parity: media_title is the episode, media_series_title the show."""
    session = SiloSession.from_payload(data.episode_session())

    assert session is not None
    assert session.title == "Qui est vivant ?"
    assert session.series_name == "Severance"
    assert session.season_number == 2
    assert session.episode_number == 3


@pytest.mark.parametrize(
    ("primary_key", "alternate_key"),
    [
        ("series_name", "series_title"),
        ("content_id", "media_item_id"),
    ],
)
def test_alternate_payload_keys_fill_in(primary_key, alternate_key):
    """The alternate key fills in when the primary one is absent."""
    payload = data.episode_session()
    del payload[primary_key]
    payload[alternate_key] = "the-alternate-value"

    session = SiloSession.from_payload(payload)

    assert session is not None
    assert getattr(session, primary_key) == "the-alternate-value"


def test_device_id_extends_the_client_key():
    """Two identical clients are distinguished when hardware reports an id."""
    first = SiloSession.from_payload(data.movie_session(device_id="front-room"))
    second = SiloSession.from_payload(data.movie_session(device_id="bedroom"))
    legacy = SiloSession.from_payload(data.movie_session())

    assert first is not None
    assert second is not None
    assert legacy is not None
    assert first.device_id == "front-room"
    assert first.client_key != second.client_key
    assert first.client_key.endswith(":front_room")
    # A payload without a device id keeps the pre-device key untouched.
    assert legacy.device_id is None
    assert legacy.client_key == "v1:7:silo_web:macos"  # pragma: allowlist secret


def test_client_names_are_url_decoded():
    """Silo percent-encodes its labels; entities need the plain text."""
    session = SiloSession.from_payload(
        data.movie_session(
            client_name="Plezy%20Android%20TV",
            client_label="Plezy%20Android%20TV%201.2.0",
            client_label_full="Plezy%20Android%20TV%201.2.0%20%28build%205%29",
        )
    )

    assert session is not None
    assert session.client_name == "Plezy Android TV"
    assert session.client_label == "Plezy Android TV 1.2.0"
    assert session.client_label_full == "Plezy Android TV 1.2.0 (build 5)"


def test_snapshot_keeps_the_newest_session_per_client():
    """Two sessions on one client do not fight over the entity."""
    older = SiloSession.from_payload(
        data.movie_session(session_id="1", started_at="2026-10-26T20:00:00.000Z")
    )
    newer = SiloSession.from_payload(
        data.movie_session(session_id="2", started_at="2026-10-26T21:00:00.000Z")
    )

    assert older is not None
    assert newer is not None
    snapshot = SiloSnapshot.build([older, newer], frozenset({"pause"}))

    assert len(snapshot.sessions) == 2
    assert snapshot.sessions_by_key[older.client_key].session_id == "2"
    assert snapshot.command_actions == frozenset({"pause"})


def test_playback_flags():
    """Transcode and stream location derive from the reported fields."""
    direct = SiloSession.from_payload(data.movie_session())
    transcode = SiloSession.from_payload(data.episode_session())
    assert direct is not None
    assert transcode is not None

    assert direct.is_transcoding is False
    assert direct.is_local is True
    assert direct.is_remote is False
    assert transcode.is_transcoding is True
    assert transcode.is_local is False
    assert transcode.is_remote is True


def test_transcode_and_source_fields_are_parsed():
    """The v0.4.0 stream detail fields survive the parse."""
    session = SiloSession.from_payload(
        data.episode_session(
            video_decision="transcode",
            audio_decision="transcode",
            transcode_audio=True,
            tone_map_mode="always",
            adaptation_reasons=["subtitle", " bandwidth ", ""],
            subtitle={"language": "fr", "codec": "srt", "forced": False},
            source_audio_language="fr",
            source_audio_layout="5.1",
            source_audio_title="Français 5.1",
            source_container="mkv",
        )
    )

    assert session is not None
    assert session.video_decision == "transcode"
    assert session.audio_decision == "transcode"
    assert session.transcode_audio is True
    assert session.tone_map_mode == "always"
    assert session.adaptation_reasons == ("subtitle", "bandwidth")
    assert session.subtitle == {"language": "fr", "codec": "srt", "forced": False}
    assert session.source_audio_language == "fr"
    assert session.source_audio_layout == "5.1"
    assert session.source_audio_title == "Français 5.1"
    assert session.source_container == "mkv"
    # The source fields stay None when the server reports none.
    bare = SiloSession.from_payload(data.movie_session())
    assert bare is not None
    assert bare.video_decision is None
    assert bare.transcode_audio is False
    assert bare.subtitle is None
    assert bare.source_container is None
    assert bare.adaptation_reasons == ()


def test_device_info_from_payload():
    """Device rows need both identifiers, and decode the optional names."""
    device = SiloDeviceInfo.from_payload(
        data.device_payload(device_id="front-room", device_platform="android-tv")
    )
    assert device is not None
    assert device.user_id == "7"
    assert device.device_id == "front-room"
    assert device.device_name == "Shield TV"
    assert device.device_platform == "android-tv"

    assert SiloDeviceInfo.from_payload({"user_id": "7"}) is None
    assert SiloDeviceInfo.from_payload({"device_id": "front-room"}) is None


def test_library_from_payload():
    """Libraries need an id and a name; ids arrive as strings or ints."""
    library = SiloLibrary.from_payload(data.library_payload())
    assert library is not None
    assert library.id == "3"
    assert library.name == "Movies"
    assert library.type == "movie"
    assert library.enabled is True
    assert library.last_scanned_at == datetime(2026, 10, 26, 18, 30, tzinfo=UTC)

    # Int ids are stringified; booleans are refused.
    int_id = SiloLibrary.from_payload(data.library_payload(library_id=3))
    assert int_id is not None
    assert int_id.id == "3"
    assert SiloLibrary.from_payload(data.library_payload(library_id=True)) is None

    disabled = SiloLibrary.from_payload(
        data.library_payload(library_id="4", name="Series", enabled=False)
    )
    assert disabled is not None
    assert disabled.enabled is False

    # A row without an id or a name cannot drive a scan button.
    assert SiloLibrary.from_payload({"id": "3"}) is None
    assert SiloLibrary.from_payload({"name": "Movies"}) is None
