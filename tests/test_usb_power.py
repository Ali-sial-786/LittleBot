"""littlebot/hardware/usb_power.py on a pretended Raspberry Pi 5: its files under /sys, /proc and /dev in a folder."""

from __future__ import annotations

from pathlib import Path

import pytest

from littlebot.hardware import usb_power
from littlebot.hardware.usb_power import RULE_MISSING, UsbPower, UsbPowerError

RP1 = "devices/platform/axi/1000120000.pcie"
SPEAKER, MICROPHONE = "4150:4344 snd-usb-audio usbhid", "2886:0019 snd-usb-audio"
SCREEN, CAMERA = "0483:5750 usbhid", "32e4:9415 uvcvideo"


class Pi:
    """The two USB controllers of the RP1 chip: each has a hub for USB 2 (two sockets) and one for USB 3 (one port each
    in this pretended one), as the Pi 5 has them. The files are plain files, so a switch does nothing but remember."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.bus = root / "sys/bus/usb/devices"
        for name in ("sys/bus/usb/devices", "sys/class/net", "sys/class/block", "proc", "dev"):
            (root / name).mkdir(parents=True)
        (root / "proc/mounts").write_text("/dev/mmcblk0p2 / ext4 rw 0 0\nproc /proc proc rw 0 0\n")
        (root / "proc/swaps").write_text("Filename\tType\tSize\tUsed\tPriority\n/var/swap file 524272 0 -2\n")
        for number, controller, ports in ((1, 0, 2), (2, 0, 1), (3, 1, 2), (4, 1, 1)):
            hub = root / "sys" / RP1 / f"1f00{controller + 2}00000.usb/xhci-hcd.{controller}/usb{number}"
            self.hub(hub, number, ports)
        self.drive("mmcblk0p2", root / "sys/devices/platform/axi/1000fff000.mmc")
        for port, name in (("1-1", SPEAKER), ("1-2", MICROPHONE), ("3-1", SCREEN), ("3-2", CAMERA)):
            self.plug(port, name)
        self.link(root / "sys/class/net/wlan0", root / "sys/devices/platform/axi/1001100000.mmc/net/wlan0")

    def link(self, at: Path, to: Path) -> None:
        to.mkdir(parents=True, exist_ok=True)
        if not at.is_symlink():
            at.symlink_to(to)

    def hub(self, path: Path, number: int, ports: int) -> None:
        for port in range(1, ports + 1):
            switch = path / f"{number}-0:1.0/usb{number}-port{port}/disable"
            switch.parent.mkdir(parents=True)
            switch.write_text("0\n")
        self.link(self.bus / f"usb{number}", path)
        self.link(self.bus / f"{number}-0:1.0", path / f"{number}-0:1.0")

    def path(self, port: str) -> Path:
        return (self.bus / f"usb{port.split('-')[0]}").resolve() / port

    def plug(self, port: str, name: str) -> Path:
        """``name``: as UsbPower.devices() says it: maker, product and drivers."""
        number, *drivers = name.split()
        at = self.path(port)
        self.link(self.bus / port, at)
        (at / "idVendor").write_text(number.split(":")[0] + "\n")
        (at / "idProduct").write_text(number.split(":")[1] + "\n")
        for i, driver in enumerate(drivers):
            self.drive_with(port, i, driver)
        return at

    def drive_with(self, port: str, i: int, driver: str) -> None:
        interface = self.path(port) / f"{port}:1.{i}"
        interface.mkdir(exist_ok=True)
        self.link(interface / "driver", self.root / "sys/bus/usb/drivers" / driver)

    def unplug(self, port: str) -> None:
        (self.bus / port).unlink()
        for link in self.path(port).glob("*/driver"):
            link.unlink()

    def drive(self, name: str, on: Path) -> None:
        self.link(self.root / "sys/class/block" / name, on / "block" / name)
        (self.root / "dev" / name).touch()

    def switches(self) -> list[Path]:
        return sorted(self.root.glob(f"sys/{RP1}/*/*/usb*/*-0:1.0/*/disable"))

    def states(self) -> set[str]:
        return {f.read_text().strip() for f in self.switches()}


@pytest.fixture
def pi(tmp_path) -> Pi:
    return Pi(tmp_path)


class Clock:
    def __init__(self) -> None:
        self.t = 100.0
        self.then = {}  # after so many seconds: this happens

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s
        for at in [a for a in self.then if self.t - 100.0 >= a]:
            self.then.pop(at)()


def usb(pi: Pi, clock: Clock | None = None, *, pi5: bool = True) -> UsbPower:
    clock = clock or Clock()
    return UsbPower(root=pi.root, pi5=lambda: pi5, sleep=clock.sleep, clock=clock)


def test_all_sockets_go_off_and_on_again_and_it_knows_what_was_there(pi):
    u = usb(pi)
    assert len(pi.switches()) == 6 and u.why_not() is None and not u.is_off()
    assert u.off() == sorted([SPEAKER, MICROPHONE, SCREEN, CAMERA])
    assert pi.states() == {"1"} and u.is_off()
    assert u.on() is True and pi.states() == {"0"} and not u.is_off()
    assert u.on() is False  # they are on already


def test_a_controller_that_is_not_behind_the_sockets_is_left_alone(pi):
    """A USB card in the PCIe slot has nothing to do with the Pi's own four sockets."""
    card = pi.root / "sys/devices/platform/axi/1000110000.pcie/pci0000:00/0000:01:00.0/usb5"
    pi.hub(card, 5, 4)
    pi.plug("5-1", "046d:c52b")
    u = usb(pi)
    assert "046d:c52b" not in u.off()
    assert {f.read_text().strip() for f in card.glob("*/*/disable")} == {"0"} and pi.states() == {"1"}


def test_only_a_raspberry_pi_5_can_do_it(pi):
    u = usb(pi, pi5=False)
    assert "Raspberry Pi 5" in (u.why_not() or "")
    with pytest.raises(UsbPowerError, match="Raspberry Pi 5"):
        u.off()
    assert u.on() is False and u.devices() == [] and not u.is_off() and pi.states() == {"0"}


def test_a_linux_without_these_switches(pi):
    for f in pi.switches():
        f.unlink()
    assert "no switch" in (usb(pi).why_not() or "") and not usb(pi).is_off()


def test_it_needs_the_rule_that_the_installer_puts_in_place(pi, monkeypatch):
    monkeypatch.setattr(usb_power.os, "access", lambda path, how: False)
    assert usb(pi).why_not() == RULE_MISSING and "scripts/install_pi.sh" in RULE_MISSING
    assert pi.states() == {"0"}


@pytest.mark.parametrize("how", ["mounted", "swap", "encrypted", "by its name"])
def test_a_usb_drive_that_is_in_use_keeps_its_power(pi, how):
    pi.drive("sda1", pi.plug("2-1", "0781:5588") / "2-1:1.0/host0")
    assert usb(pi).why_not() is None  # it is only plugged in
    mounts, swaps, dev = pi.root / "proc/mounts", pi.root / "proc/swaps", pi.root / "dev"
    if how == "mounted":
        mounts.write_text(mounts.read_text() + "/dev/sda1 /media/usb vfat rw 0 0\n")
    elif how == "swap":
        swaps.write_text(swaps.read_text() + "/dev/sda1 partition 524272 0 -2\n")
    elif how == "encrypted":  # /dev/mapper/films is dm-0, which lies on sda1
        (dev / "mapper").mkdir()
        (dev / "dm-0").touch()
        (dev / "mapper/films").symlink_to("../dm-0")
        (pi.root / "sys/class/block/dm-0/slaves/sda1").mkdir(parents=True)
        mounts.write_text(mounts.read_text() + "/dev/mapper/films /media/films ext4 rw 0 0\n")
    else:
        (dev / "disk").mkdir()
        (dev / "disk/films").symlink_to("../sda1")
        mounts.write_text(mounts.read_text() + "/dev/disk/films /media/films ext4 rw 0 0\n")
    assert usb(pi).why_not() == "a USB drive is in use"
    with pytest.raises(UsbPowerError):
        usb(pi).off()
    assert pi.states() == {"0"}


def test_the_network_must_not_go_with_them(pi):
    """Through a USB adapter: without it nobody could wake LittleBot up any more."""
    pi.link(pi.root / "sys/class/net/eth1", pi.plug("4-1", "0bda:8153") / "4-1:1.0/net/eth1")
    assert usb(pi).why_not() == "the network goes through a USB adapter"


def test_a_switch_that_fails_leaves_none_of_them_off(pi):
    bad = pi.switches()[-1]
    bad.unlink()
    bad.mkdir()  # (writing to it fails, whoever does it)
    with pytest.raises(UsbPowerError, match="it didn't work"):
        usb(pi).off()
    assert {f.read_text().strip() for f in pi.switches()[:-1]} == {"0"}


def test_a_device_that_turns_up_on_the_other_side_of_its_socket(pi):
    """One look isn't enough: a port can be on again after all of them were switched off."""
    clock = Clock()
    u = usb(pi, clock)
    real, did = usb_power.UsbPower.is_off, []

    def once_on_again(self):
        if not did:
            did.append(1)
            pi.switches()[0].write_text("0")
        return real(self)

    u.is_off = once_on_again.__get__(u)
    assert len(u.off()) == 4 and pi.states() == {"1"}


def test_waking_up_waits_until_everything_is_back(pi, caplog):
    clock = Clock()
    u = usb(pi, clock)
    there = u.off()
    for port in ("1-1", "1-2", "3-1", "3-2"):
        pi.unplug(port)
    clock.then = {1.0: lambda: [pi.plug(p, n) for p, n in (("1-1", SPEAKER), ("3-1", SCREEN), ("3-2", CAMERA))],
                  3.0: lambda: pi.plug("1-2", MICROPHONE.split()[0]),
                  4.0: lambda: pi.drive_with("1-2", 0, "snd-usb-audio")}  # until then it is no microphone yet
    with caplog.at_level("INFO", logger="littlebot.hardware.usb_power"):
        u.restore(there)
    assert pi.states() == {"0"} and "everything is back" in caplog.text
    assert 3.9 < clock.t - 100.0 - usb_power.SETTLE_S < 4.5  # and then a moment for the sound server


def test_waking_up_goes_on_without_what_is_gone(pi, caplog):
    clock = Clock()
    u = usb(pi, clock)
    there = u.off()
    pi.unplug("3-2")
    u.restore(there, wait_s=15.0)
    assert 15.0 <= clock.t - 100.0 - usb_power.SETTLE_S < 16.0 and f"1 device: {CAMERA} not back" in caplog.text
    # two of the same kind: one of them isn't both
    assert usb_power._missing([CAMERA, CAMERA], [CAMERA]) == [CAMERA]


def test_an_ordinary_start_touches_nothing_and_waits_for_nothing(pi):
    clock = Clock()
    usb(pi, clock).restore()
    assert clock.t == 100.0 and pi.states() == {"0"}


def test_a_usb_socket_left_off_by_a_crash_is_on_after_the_next_start(pi):
    usb(pi).off()
    usb(pi).restore()
    assert pi.states() == {"0"}
