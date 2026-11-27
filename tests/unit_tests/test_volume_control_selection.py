"""Tests for how VolumeControl follows the selected audio device."""

from dataclasses import dataclass, field

from reachy_mini.daemon.app.routers.volume_control import (
    AudioDevice,
    AudioDeviceType,
    VolumeControl,
)

BUILTIN = "Reachy Mini Audio Analog Stereo"


@dataclass
class FakeVolumeControl(VolumeControl):
    """A VolumeControl over an in-memory device list."""

    outputs: list[str] = field(default_factory=lambda: [BUILTIN])
    selected_output: str | None = None
    resolutions: int = 0

    def _selected_targets(self) -> tuple[str | None, str | None]:
        return None, self.selected_output

    def _get_input_output_devices(
        self, input_target: str | None, output_target: str | None
    ) -> tuple[AudioDevice, AudioDevice]:
        self.resolutions += 1
        match = self._find_device(dict(enumerate(self.outputs)), output_target)
        assert match is not None
        return (
            AudioDevice(0, BUILTIN, AudioDeviceType.INPUT),
            AudioDevice(match[0], match[1], AudioDeviceType.OUTPUT),
        )

    def set_output_volume(self, volume: int) -> bool:
        return True

    def get_output_volume(self) -> int:
        return 0

    def set_input_volume(self, volume: int) -> bool:
        return True

    def get_input_volume(self) -> int:
        return 0


def test_resolved_devices_are_cached() -> None:
    vc = FakeVolumeControl()

    assert vc.output_device.name == BUILTIN
    assert vc.output_device.name == BUILTIN
    assert vc.resolutions == 1


def test_a_new_selection_is_resolved() -> None:
    vc = FakeVolumeControl(outputs=[BUILTIN, "JBL Clip 5"])
    assert vc.output_device.name == BUILTIN

    vc.selected_output = "JBL Clip 5"

    assert vc.output_device.name == "JBL Clip 5"


def test_a_selected_device_that_connects_later_is_picked_up() -> None:
    vc = FakeVolumeControl(selected_output="JBL Clip 5")
    assert vc.output_device.name == BUILTIN

    vc.outputs.append("JBL Clip 5")

    assert vc.output_device.name == "JBL Clip 5"
    assert vc.output_device.name == "JBL Clip 5"
    assert vc.resolutions == 2
