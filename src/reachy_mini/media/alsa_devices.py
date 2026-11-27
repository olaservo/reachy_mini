"""Audio device selection through ALSA alone, for a Wireless without PipeWire.

The other route resolves a selection to a PipeWire node and plays through
``pulsesink``. OS images from v1.1.0 no longer install PipeWire, so on those a
selection resolves here instead: a USB card to its ``sysdefault`` PCM (dmix and
dsnoop, so the daemon and a local app can share it), and a Bluetooth speaker to
its BlueALSA PCM. Both are opened with ``alsasink`` / ``alsasrc``.

Device names are the ALSA card description (``aplay -l``) or the Bluetooth
device alias. A name persisted by the PipeWire route still resolves: PipeWire
names a card after its description plus a profile ("USB Advanced Audio Device
Analog Stereo"), and matching is by substring either way.

No GStreamer import: this is used by the daemon routes, the media server and
the SDK audio backend, and is unit-testable from parsed command output.
"""

import logging
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Literal

from reachy_mini.media.audio_utils import has_reachymini_asoundrc

logger = logging.getLogger(__name__)

Direction = Literal["input", "output"]

BUILTIN_CARD_NAME = "Reachy Mini Audio"
BUILTIN_PCM = {"output": "reachymini_audio_sink", "input": "reachymini_audio_src"}
BACKEND_ALSA = "alsa"
BACKEND_PIPEWIRE = "pipewire"

_CMD_TIMEOUT = 4
# HDMI outputs of the CM4. Nothing is plugged into them on a robot.
_IGNORED_CARD_PREFIXES = ("vc4hdmi",)
_CARD_RE = re.compile(r"^card\s+\d+:\s+(\S+)\s+\[([^\]]+)\]", re.MULTILINE)


@dataclass(frozen=True)
class AlsaDevice:
    """A selectable device and the ALSA PCM that opens it."""

    name: str
    pcm: str
    aec: bool


def alsa_backend_active() -> bool:
    """Whether device selection goes through ALSA on this host.

    Only on a Wireless (Linux with the Reachy ``~/.asoundrc``). There, the
    ``audio_backend`` key of the daemon config decides when set to ``alsa`` or
    ``pipewire``; otherwise ALSA is used when no PipeWire or PulseAudio server
    is installed.
    """
    if platform.system() != "Linux" or not has_reachymini_asoundrc():
        return False

    from reachy_mini.daemon.startup_app_config import get_audio_backend

    forced = get_audio_backend()
    if forced == BACKEND_ALSA:
        return True
    if forced == BACKEND_PIPEWIRE:
        return False
    return shutil.which("pipewire") is None and shutil.which("pulseaudio") is None


def _run(cmd: list[str]) -> str:
    """Return a command's stdout, or an empty string when it cannot run."""
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=_CMD_TIMEOUT, check=True
        ).stdout
    except (subprocess.SubprocessError, FileNotFoundError, OSError) as e:
        logger.debug("alsa-devices: %s failed: %s", cmd[0], e)
        return ""


def parse_cards(listing: str, direction: Direction) -> list[AlsaDevice]:
    """Parse ``aplay -l`` / ``arecord -l`` output into devices, one per card."""
    devices: list[AlsaDevice] = []
    seen: set[str] = set()
    for card_id, description in _CARD_RE.findall(listing):
        if card_id in seen or card_id.startswith(_IGNORED_CARD_PREFIXES):
            continue
        seen.add(card_id)
        if BUILTIN_CARD_NAME in description:
            devices.append(AlsaDevice(description, BUILTIN_PCM[direction], aec=True))
        else:
            devices.append(
                AlsaDevice(description, f"sysdefault:CARD={card_id}", aec=False)
            )
    return devices


def parse_bluealsa_pcms(listing: str) -> list[AlsaDevice]:
    """Parse ``bluealsa-aplay -L`` output into A2DP playback devices.

    Each PCM is a line such as ``bluealsa:DEV=XX:XX:XX:XX:XX:XX,PROFILE=a2dp,
    SRV=org.bluealsa`` followed by indented lines, the first of which starts
    with the device alias ("JBL Clip 5, trusted audio-card, playback").
    """
    devices: list[AlsaDevice] = []
    lines = listing.splitlines()
    for i, line in enumerate(lines):
        if not line.startswith("bluealsa:") or "PROFILE=a2dp" not in line:
            continue
        detail = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if "playback" not in detail:
            continue
        name = detail.split(",", 1)[0].strip()
        if name:
            devices.append(AlsaDevice(name, line.strip(), aec=False))
    return devices


def list_alsa_devices(direction: Direction) -> list[AlsaDevice]:
    """List the devices that can be selected for a direction."""
    if direction == "input":
        return parse_cards(_run(["arecord", "-l"]), "input")
    devices = parse_cards(_run(["aplay", "-l"]), "output")
    devices += parse_bluealsa_pcms(_run(["bluealsa-aplay", "-L"]))
    unique: dict[str, AlsaDevice] = {}
    for device in devices:
        unique.setdefault(device.name, device)
    return list(unique.values())


def _matches(selected: str, name: str) -> bool:
    sel, lowered = selected.lower(), name.lower()
    return sel in lowered or lowered in sel


def resolve_alsa_pcm(direction: Direction, selected: str) -> str | None:
    """Return the PCM for a selected device name, or None when it is absent."""
    devices = list_alsa_devices(direction)
    for device in devices:
        if device.name == selected:
            return device.pcm
    for device in devices:
        if _matches(selected, device.name):
            return device.pcm
    return None


def selected_alsa_pcm(direction: Direction, selected: str | None) -> str | None:
    """Return the PCM to open for a selection, when the ALSA route handles it.

    None means the caller keeps its own path: nothing is selected, or this host
    selects devices through PipeWire. A selected device that is absent (a
    Bluetooth speaker that is off) gets the built-in alias, so playback and
    capture keep working.
    """
    if selected is None or not alsa_backend_active():
        return None
    pcm = resolve_alsa_pcm(direction, selected)
    if pcm is None:
        logger.warning(
            "Selected %s %r not found; using the built-in %s.",
            direction,
            selected,
            BUILTIN_PCM[direction],
        )
        return BUILTIN_PCM[direction]
    return pcm
