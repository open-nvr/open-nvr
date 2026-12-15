# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""What hardware the box has (services/host_hardware), read from a fake
/proc and /sys."""
from __future__ import annotations

import pytest

from services import host_hardware as hh


def _put(root, path, text):
    p = root / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _pci(root, slot, cls, vendor):
    _put(root, f"sys/bus/pci/devices/{slot}/class", cls + "\n")
    _put(root, f"sys/bus/pci/devices/{slot}/vendor", vendor + "\n")


@pytest.fixture
def detected(monkeypatch):
    def use(**over):
        hw = {"cpu_model": "Test CPU", "cores": 4, "threads": 8, "gpus": [], "npus": [], **over}
        monkeypatch.setattr(hh, "_detected", lambda: hw)
    return use


def test_intel_box_with_gpu_and_npu(tmp_path):
    _put(tmp_path, "proc/cpuinfo", "processor\t: 0\nmodel name\t: Intel(R)  Core(TM) Ultra 7\n")
    _pci(tmp_path, "a", "0x030000", "0x8086")
    _pci(tmp_path, "b", "0x120000", "0x8086")
    _pci(tmp_path, "c", "0x020000", "0x8086")  # a network card is neither
    hw = hh.detect(tmp_path)
    assert hw["cpu_model"] == "Intel(R) Core(TM) Ultra 7"
    assert hw["gpus"] == ["Intel GPU"]
    assert hw["npus"] == ["Intel NPU"]


def test_npu_with_its_driver_is_not_counted_twice(tmp_path):
    _pci(tmp_path, "b", "0x120000", "0x8086")
    _put(tmp_path, "sys/class/accel/accel0/device/vendor", "0x8086\n")
    assert hh.detect(tmp_path)["npus"] == ["Intel NPU"]


def test_nvidia_is_named_by_its_driver_and_not_counted_twice(tmp_path):
    _pci(tmp_path, "a", "0x030200", "0x10de")
    _put(tmp_path, "proc/driver/nvidia/gpus/x/information", "Model: \t\t NVIDIA RTX A2000\nIRQ: 1\n")
    assert hh.detect(tmp_path)["gpus"] == ["NVIDIA RTX A2000"]


def test_server_management_video_is_not_a_gpu(tmp_path):
    _pci(tmp_path, "a", "0x030000", "0x102b")
    hw = hh.detect(tmp_path)
    assert hw["gpus"] == [] and hw["npus"] == []


def test_qualcomm_board(tmp_path):
    _put(tmp_path, "proc/cpuinfo", "processor\t: 0\nCPU part\t: 0xd4b\n")
    _put(tmp_path, "sys/devices/soc0/machine", "QCS8300\n")
    _put(tmp_path, "sys/class/remoteproc/remoteproc0/name", "adsp\n")
    _put(tmp_path, "sys/class/remoteproc/remoteproc1/name", "cdsp0\n")
    hw = hh.detect(tmp_path)
    assert hw["cpu_model"] == "QCS8300"
    assert hw["npus"] == ["Qualcomm Hexagon NPU"]


def test_nothing_readable(tmp_path):
    hw = hh.detect(tmp_path)
    assert (hw["cpu_model"], hw["gpus"], hw["npus"]) == (None, [], [])


def test_device_in_use_is_marked_and_idle_one_is_not(detected):
    detected(gpus=["Intel GPU", "NVIDIA RTX A2000", "NVIDIA RTX A2000"], npus=["Intel NPU"])
    out = hh.describe({"accelerators": [{"kind": "gpu", "name": "NVIDIA GPU"}]})
    assert out["gpus"] == [
        {"name": "Intel GPU", "count": 1, "in_use": False},
        {"name": "NVIDIA RTX A2000", "count": 2, "in_use": True},
    ]
    assert out["npus"] == [{"name": "Intel NPU", "count": 1, "in_use": False}]


def test_detector_device_core_cannot_see_is_added(detected):
    detected()
    out = hh.describe({"accelerators": [{"kind": "gpu", "name": "NVIDIA GPU"}]})
    assert out["gpus"] == [{"name": "NVIDIA GPU", "count": 1, "in_use": True}]


def test_host_agent_thread_count_wins_over_the_vm(detected):
    detected()
    assert hh.describe({})["cpu_cores"] == 4
    same = hh.describe({"cpu_count": 8})
    assert (same["cpu_cores"], same["cpu_threads"]) == (4, 8)
    vm = hh.describe({"cpu_count": 20})
    assert (vm["cpu_cores"], vm["cpu_threads"]) == (None, 20)


def test_resources_snapshot_carries_the_hardware(detected):
    from schemas import SystemMonitoringSettings
    from services.system_monitor_service import SystemMonitorService

    detected(npus=["Intel NPU"])
    snap = SystemMonitorService().snapshot(SystemMonitoringSettings())
    assert snap["hardware"]["npus"][0]["name"] == "Intel NPU"
