"""Persisted daemon config.

Daemon-level choices that must outlive a restart, kept in a small JSON file in
the user's config dir: the startup app (launched on the robot's first wake-up),
the selected audio devices, and the speaker-EQ band gains. Persisting means a
choice survives reboots and app updates, stays per-user (not shared across OS
accounts on one machine), and can be set over the REST API instead of only via a
CLI flag.

Every setting is a key in one file, so the read-modify-write in :func:`_update`
is serialised under ``_LOCK``: without it, two settings written concurrently
would lose one of the two. The write itself goes to a temp file that is
atomically renamed into place, so a power loss mid-write (the robot is
hard-powered-off routinely) leaves the previous config intact rather than a
truncated one.
"""

import json
import logging
import os
import threading
from pathlib import Path

import platformdirs

logger = logging.getLogger(__name__)

_STARTUP_APP_KEY = "startup_app"
_AUDIO_INPUT_KEY = "selected_audio_input"
_AUDIO_OUTPUT_KEY = "selected_audio_output"
_AUDIO_BACKEND_KEY = "audio_backend"
_EQ_KEY = "speaker_eq_gains"
_TURN_KEY = "turn_enabled"
_FIRST_WAKE_UP_KEY = "first_wake_up_completed"
_TELEMETRY_KEY = "telemetry_enabled"
_NFC_KEY = "nfc_enabled"
_WEBRTC_LATENCY_KEY = "webrtc_latency_ms"
_WEBRTC_LATENCY_MAX_MS = 10_000
# equalizer-10bands accepts per-band gains in [-24, +12] dB.
_EQ_GAIN_MIN, _EQ_GAIN_MAX = -24.0, 12.0

# Serialises read-modify-write: all settings share one file.
_LOCK = threading.Lock()


def _is_valid_gain(value: object) -> bool:
    """Return True for a real number within the equalizer dB range.

    The range comparison also rejects NaN and infinities (they compare False)
    and oversized ints (exact int/float compare, so no OverflowError) without
    converting the value.
    """
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and _EQ_GAIN_MIN <= value <= _EQ_GAIN_MAX
    )


def _config_path() -> Path:
    """Path to the daemon config file in the user's config dir."""
    return Path(platformdirs.user_config_dir("reachy_mini")) / "daemon_config.json"


def _read() -> dict:  # type: ignore[type-arg]
    """Load the config dict, or {} if missing/unreadable (best-effort)."""
    path = _config_path()
    try:
        with path.open() as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as e:
        logger.warning(f"Ignoring unreadable daemon config {path}: {e}")
        return {}


def _get_str(key: str) -> str | None:
    """Return a persisted string setting, or None if unset or not a string."""
    value = _read().get(key)
    return value if isinstance(value, str) else None


def _update(key: str, value: object | None) -> None:
    """Read-modify-write a single config key; ``None`` clears it.

    Other keys are preserved. May raise OSError on a write error; callers
    that must never raise (e.g. the daemon command loop) wrap it themselves.
    """
    with _LOCK:
        config = _read()
        if value is None:
            config.pop(key, None)
        else:
            config[key] = value

        path = _config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temp file and atomically rename: a crash mid-write then
        # leaves the old config in place, not a half-written one. fsync before
        # the rename so the bytes are durable before the rename that exposes them.
        tmp = path.with_name(f"{path.name}.tmp")
        with tmp.open("w") as f:
            json.dump(config, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)


def _set_str(key: str, value: str | None) -> None:
    """Persist a string setting; a falsy value clears the key."""
    _update(key, value or None)


def get_startup_app() -> str | None:
    """Return the persisted startup app name, or None if unset."""
    return _get_str(_STARTUP_APP_KEY)


def set_startup_app(name: str | None) -> None:
    """Persist the startup app name; a falsy name clears it."""
    _set_str(_STARTUP_APP_KEY, name)


def get_selected_audio_input() -> str | None:
    """Return the persisted audio input device name, or None for the default."""
    return _get_str(_AUDIO_INPUT_KEY)


def set_selected_audio_input(name: str | None) -> None:
    """Persist the audio input device name; a falsy name clears the selection."""
    _set_str(_AUDIO_INPUT_KEY, name)


def get_selected_audio_output() -> str | None:
    """Return the persisted audio output device name, or None for the default."""
    return _get_str(_AUDIO_OUTPUT_KEY)


def set_selected_audio_output(name: str | None) -> None:
    """Persist the audio output device name; a falsy name clears the selection.

    Only the display name is stored: it round-trips through ``find_audio_device``
    to a PipeWire ``node.name``. An ALSA card index is deliberately never
    persisted — it shifts as USB devices come and go, so it is re-resolved from a
    live enumeration on each daemon start.
    """
    _set_str(_AUDIO_OUTPUT_KEY, name)


def get_audio_backend() -> str | None:
    """Return the forced audio selection backend ("alsa" or "pipewire"), or None.

    Unset means automatic: see ``reachy_mini.media.alsa_devices``.
    """
    return _get_str(_AUDIO_BACKEND_KEY)


def get_speaker_eq_gains() -> list[float] | None:
    """Return the 10 speaker-EQ band gains (dB), or None if unset/invalid.

    Invalid values (wrong length, non-numeric, NaN/inf, or outside the
    equalizer-10bands [-24, +12] dB range) are treated as unset so the caller
    falls back to its built-in default.
    """
    config = _read()
    if _EQ_KEY not in config:
        return None
    value = config[_EQ_KEY]
    if (
        isinstance(value, list)
        and len(value) == 10
        and all(_is_valid_gain(x) for x in value)
    ):
        return [float(x) for x in value]
    # Present but malformed: warn so the user knows their values were ignored.
    logger.warning(
        "Ignoring invalid '%s' in daemon config (need 10 finite dB gains in "
        "[%g, %g]); using the built-in defaults.",
        _EQ_KEY,
        _EQ_GAIN_MIN,
        _EQ_GAIN_MAX,
    )
    return None


def _get_bool(key: str) -> bool | None:
    """Return the boolean at `key`, or None when unset or malformed.

    A present-but-malformed value is warned about (so the user knows their
    hand-edited config was ignored) and treated as unset.
    """
    config = _read()
    if key not in config:
        return None
    value = config[key]
    if isinstance(value, bool):
        return value
    logger.warning(
        "Ignoring invalid '%s' in daemon config (need true or false); "
        "using the built-in default.",
        key,
    )
    return None


def get_turn_enabled() -> bool | None:
    """Return whether the media server should offer TURN relay candidates.

    Returns None if unset or malformed, so the caller keeps its default. A
    relay lets a remote consumer behind a restrictive NAT reach the robot;
    turning it off saves a background thread refreshing credentials on a
    robot that is only ever reached from its own network.
    """
    return _get_bool(_TURN_KEY)


def get_webrtc_latency_ms() -> int | None:
    """Return the WebRTC receive jitter-buffer latency (ms), or None if unset/invalid.

    Read by the SDK's WebRTC client, so it is the config file of the machine
    receiving the stream (laptop, or the robot for on-robot apps).
    """
    config = _read()
    if _WEBRTC_LATENCY_KEY not in config:
        return None
    value = config[_WEBRTC_LATENCY_KEY]
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 0 <= value <= _WEBRTC_LATENCY_MAX_MS
    ):
        return value
    logger.warning(
        "Ignoring invalid '%s' in daemon config (need an integer in [0, %d] ms); "
        "using the built-in default.",
        _WEBRTC_LATENCY_KEY,
        _WEBRTC_LATENCY_MAX_MS,
    )
    return None


def get_telemetry_enabled() -> bool | None:
    """Return whether anonymous telemetry is allowed, or None if unset.

    Privacy-safe: an unparseable file or a non-boolean value counts as False,
    so a typo made while opting out never turns telemetry on, and None (which
    lets the caller write the default) only means the key is really absent.
    """
    try:
        config = json.loads(_config_path().read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return False
    if not isinstance(config, dict):
        return False
    if _TELEMETRY_KEY not in config:
        return None
    value = config[_TELEMETRY_KEY]
    return value if isinstance(value, bool) else False


def set_telemetry_enabled(enabled: bool) -> None:
    """Persist the telemetry choice. May raise OSError."""
    _update(_TELEMETRY_KEY, bool(enabled))


def get_nfc_enabled() -> bool:
    """Return whether the NFC reader is switched on (default: True)."""
    return _get_bool(_NFC_KEY) is not False


def set_nfc_enabled(enabled: bool) -> bool:
    """Persist the NFC reader switch. Returns False on a write error."""
    try:
        _update(_NFC_KEY, bool(enabled))
        return True
    except OSError as e:
        logger.warning(f"Could not persist the NFC reader switch: {e}")
        return False


def get_first_wake_up_completed() -> bool:
    """Return True if the first wake-up setup wizard has been completed.

    Robot-wide, persistent flag (not per-session): the mobile / desktop apps
    run a one-time, post-connection hardware diagnostic wizard, and gate it on
    this so it only ever shows once, whichever client connects. Defaults to
    False (wizard pending) when unset or malformed, so a config problem can
    never trap the daemon command loop.
    """
    return _get_bool(_FIRST_WAKE_UP_KEY) is True


def set_first_wake_up_completed(is_completed: bool) -> bool:
    """Persist the first wake-up completion flag. Returns True on success.

    Fail-safe: a write error is logged and reported as False instead of
    raising, so a storage problem can't break the daemon command loop.
    """
    try:
        _update(_FIRST_WAKE_UP_KEY, bool(is_completed))
        return True
    except OSError as e:
        logger.warning(f"Could not persist first-wake-up flag: {e}")
        return False
