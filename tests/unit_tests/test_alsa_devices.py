"""Tests for audio device selection through ALSA (no PipeWire)."""

import pytest

from reachy_mini.media import alsa_devices
from reachy_mini.media.alsa_devices import AlsaDevice

# `aplay -l` on a Wireless with a SABRENT USB card plugged in.
APLAY_L = """**** List of PLAYBACK Hardware Devices ****
card 0: Audio [Reachy Mini Audio], device 0: USB Audio [USB Audio]
  Subdevices: 0/1
  Subdevice #0: subdevice #0
card 1: Device [USB Advanced Audio Device], device 0: USB Audio [USB Audio]
  Subdevices: 1/1
  Subdevice #0: subdevice #0
card 2: vc4hdmi0 [vc4-hdmi-0], device 0: MAI PCM i2s-hifi-0 [MAI PCM i2s-hifi-0]
card 3: vc4hdmi1 [vc4-hdmi-1], device 0: MAI PCM i2s-hifi-0 [MAI PCM i2s-hifi-0]
"""

ARECORD_L = """**** List of CAPTURE Hardware Devices ****
card 0: Audio [Reachy Mini Audio], device 0: USB Audio [USB Audio]
card 1: Device [USB Advanced Audio Device], device 0: USB Audio [USB Audio]
"""

# `bluealsa-aplay -L` with one speaker and one headset connected.
BLUEALSA_L = """bluealsa:DEV=18:90:67:D5:78:27,PROFILE=a2dp,SRV=org.bluealsa
    JBL Clip 5, trusted audio-card, playback
    A2DP (SBC): S16_LE 2 channels 48000 Hz
bluealsa:DEV=AA:BB:CC:DD:EE:FF,PROFILE=sco,SRV=org.bluealsa
    Headset, trusted audio-headset, playback
    SCO (CVSD): S16_LE 1 channel 8000 Hz
bluealsa:DEV=AA:BB:CC:DD:EE:FF,PROFILE=sco,SRV=org.bluealsa
    Headset, trusted audio-headset, capture
    SCO (CVSD): S16_LE 1 channel 8000 Hz
"""

JBL_PCM = "bluealsa:DEV=18:90:67:D5:78:27,PROFILE=a2dp,SRV=org.bluealsa"


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Serve canned output for aplay, arecord and bluealsa-aplay."""
    outputs = {"aplay": APLAY_L, "arecord": ARECORD_L, "bluealsa-aplay": BLUEALSA_L}
    monkeypatch.setattr(alsa_devices, "_run", lambda cmd: outputs.get(cmd[0], ""))
    return outputs


@pytest.fixture
def wireless(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """A Linux host with the Reachy asoundrc, no forced backend, no PipeWire."""
    state: dict[str, object] = {"forced": None, "installed": set()}
    monkeypatch.setattr(alsa_devices.platform, "system", lambda: "Linux")
    monkeypatch.setattr(alsa_devices, "has_reachymini_asoundrc", lambda: True)
    monkeypatch.setattr(
        "reachy_mini.daemon.startup_app_config.get_audio_backend",
        lambda: state["forced"],
    )
    monkeypatch.setattr(
        alsa_devices.shutil,
        "which",
        lambda name: name if name in state["installed"] else None,  # type: ignore[operator]
    )
    return state


def test_output_cards_skip_hdmi_and_mark_the_builtin_card() -> None:
    assert alsa_devices.parse_cards(APLAY_L, "output") == [
        AlsaDevice("Reachy Mini Audio", "reachymini_audio_sink", aec=True),
        AlsaDevice("USB Advanced Audio Device", "sysdefault:CARD=Device", aec=False),
    ]


def test_input_cards_use_the_capture_alias_for_the_builtin_card() -> None:
    assert alsa_devices.parse_cards(ARECORD_L, "input")[0] == AlsaDevice(
        "Reachy Mini Audio", "reachymini_audio_src", aec=True
    )


def test_bluealsa_lists_a2dp_playback_only() -> None:
    assert alsa_devices.parse_bluealsa_pcms(BLUEALSA_L) == [
        AlsaDevice("JBL Clip 5", JBL_PCM, aec=False)
    ]


def test_outputs_include_cards_and_bluetooth(commands: dict[str, str]) -> None:
    names = [device.name for device in alsa_devices.list_alsa_devices("output")]

    assert names == ["Reachy Mini Audio", "USB Advanced Audio Device", "JBL Clip 5"]


def test_inputs_are_cards_only(commands: dict[str, str]) -> None:
    names = [device.name for device in alsa_devices.list_alsa_devices("input")]

    assert names == ["Reachy Mini Audio", "USB Advanced Audio Device"]


def test_listing_survives_a_missing_bluealsa(commands: dict[str, str]) -> None:
    commands["bluealsa-aplay"] = ""

    names = [device.name for device in alsa_devices.list_alsa_devices("output")]

    assert names == ["Reachy Mini Audio", "USB Advanced Audio Device"]


@pytest.mark.parametrize(
    ("selected", "pcm"),
    [
        ("USB Advanced Audio Device", "sysdefault:CARD=Device"),
        # A name persisted by the PipeWire route.
        ("USB Advanced Audio Device Analog Stereo", "sysdefault:CARD=Device"),
        ("Reachy Mini Audio Analog Stereo", "reachymini_audio_sink"),
        ("JBL Clip 5", JBL_PCM),
        ("Some Other Speaker", None),
    ],
)
def test_resolving_an_output(
    commands: dict[str, str], selected: str, pcm: str | None
) -> None:
    assert alsa_devices.resolve_alsa_pcm("output", selected) == pcm


def test_alsa_is_used_when_no_sound_server_is_installed(
    wireless: dict[str, object],
) -> None:
    assert alsa_devices.alsa_backend_active() is True


def test_pipewire_is_kept_when_installed(wireless: dict[str, object]) -> None:
    wireless["installed"] = {"pipewire"}

    assert alsa_devices.alsa_backend_active() is False


def test_the_config_key_forces_a_backend(wireless: dict[str, object]) -> None:
    wireless["installed"] = {"pipewire"}
    wireless["forced"] = "alsa"
    assert alsa_devices.alsa_backend_active() is True

    wireless["installed"] = set()
    wireless["forced"] = "pipewire"
    assert alsa_devices.alsa_backend_active() is False


def test_alsa_is_not_used_off_the_wireless(
    wireless: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(alsa_devices, "has_reachymini_asoundrc", lambda: False)

    assert alsa_devices.alsa_backend_active() is False


def test_no_selection_leaves_the_caller_on_its_own_path(
    wireless: dict[str, object], commands: dict[str, str]
) -> None:
    assert alsa_devices.selected_alsa_pcm("output", None) is None


def test_a_selection_is_left_alone_on_the_pipewire_route(
    wireless: dict[str, object], commands: dict[str, str]
) -> None:
    wireless["installed"] = {"pipewire"}

    assert alsa_devices.selected_alsa_pcm("output", "JBL Clip 5") is None


def test_a_selected_device_resolves_to_its_pcm(
    wireless: dict[str, object], commands: dict[str, str]
) -> None:
    assert alsa_devices.selected_alsa_pcm("output", "JBL Clip 5") == JBL_PCM


def test_an_absent_selected_device_falls_back_to_the_builtin_alias(
    wireless: dict[str, object], commands: dict[str, str]
) -> None:
    commands["bluealsa-aplay"] = ""

    assert (
        alsa_devices.selected_alsa_pcm("output", "JBL Clip 5")
        == "reachymini_audio_sink"
    )
    assert (
        alsa_devices.selected_alsa_pcm("input", "Gone Mic") == "reachymini_audio_src"
    )


def test_the_route_lists_alsa_devices(
    wireless: dict[str, object], commands: dict[str, str]
) -> None:
    from reachy_mini.daemon.app.routers import audio_devices

    devices = audio_devices.list_audio_devices("Audio/Sink")

    assert [(device.name, device.aec) for device in devices] == [
        ("Reachy Mini Audio", True),
        ("USB Advanced Audio Device", False),
        ("JBL Clip 5", False),
    ]
