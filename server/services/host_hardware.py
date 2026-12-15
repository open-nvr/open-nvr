# Copyright (c) 2026 OpenNVR
# SPDX-License-Identifier: AGPL-3.0-or-later
"""What hardware the machine has, for the dashboard's Host resources.

``accelerator_usage`` answers "which accelerator is the detector running on
and how busy is it", so a GPU or NPU nobody uses never shows up there. This
answers the question before that one: what is in the box at all.

Everything is read from ``/proc`` and ``/sys``, which a container sees for
the whole host without any device being mapped into it. That is also the
limit: in a virtual machine (Docker Desktop's included) only what the
hypervisor passes through is visible, so an empty list means "not detected",
never "the machine has none".
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

_GPU_VENDORS = {"0x8086": "Intel GPU", "0x10de": "NVIDIA GPU", "0x1002": "AMD GPU"}
_NPU_VENDORS = {"0x8086": "Intel NPU", "0x1022": "AMD NPU"}


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace").strip("\x00\n ")
    except OSError:
        return ""


def _glob(root: Path, pattern: str) -> list[Path]:
    try:
        return sorted(root.glob(pattern))
    except OSError:
        return []


def _cpu_model(root: Path) -> str | None:
    for line in _read(root / "proc/cpuinfo").splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "model name" and value.strip():
            return " ".join(value.split())
    # ARM's cpuinfo has no model name; the SoC driver names the chip.
    return _read(root / "sys/devices/soc0/machine") or None


def _gpus(root: Path) -> list[str]:
    nvidia = []
    for info in _glob(root, "proc/driver/nvidia/gpus/*/information"):
        for line in _read(info).splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "Model" and value.strip():
                nvidia.append(value.strip())
    found = list(nvidia)
    for dev in _glob(root, "sys/bus/pci/devices/*"):
        # 0x03xxxx is a display controller. Unknown vendors are a server's
        # management video chip or a virtual screen, not a usable GPU.
        if not _read(dev / "class").startswith("0x03"):
            continue
        vendor = _read(dev / "vendor")
        if vendor == "0x10de" and nvidia:
            continue  # already listed by its model name
        if vendor in _GPU_VENDORS:
            found.append(_GPU_VENDORS[vendor])
    adreno = _read(root / "sys/class/kgsl/kgsl-3d0/gpu_model")
    if adreno:
        found.append(f"Qualcomm {adreno}")
    elif any(_glob(root, "sys/bus/platform/drivers/adreno/*.gpu")):
        found.append("Qualcomm Adreno GPU")
    return found


def _npus(root: Path) -> list[str]:
    found = []
    for dev in _glob(root, "sys/class/accel/accel*/device"):
        name = _NPU_VENDORS.get(_read(dev / "vendor"))
        if name:
            found.append(name)
    if not found:
        # Present but without its driver: PCI class 0x12 is a processing
        # accelerator.
        for dev in _glob(root, "sys/bus/pci/devices/*"):
            if _read(dev / "class").startswith("0x12"):
                name = _NPU_VENDORS.get(_read(dev / "vendor"))
                if name:
                    found.append(name)
    # The Hexagon is the SoC's compute DSP ("cdsp", "cdsp0", ...).
    if any(_read(p).startswith("cdsp") for p in _glob(root, "sys/class/remoteproc/*/name")):
        found.append("Qualcomm Hexagon NPU")
    return found


def _physical_cores() -> int | None:
    try:
        import psutil

        return psutil.cpu_count(logical=False)
    except Exception:  # noqa: BLE001 - optional detail
        return None


def detect(root: Path = Path("/")) -> dict[str, Any]:
    return {
        "cpu_model": _cpu_model(root),
        "cores": _physical_cores(),
        "threads": os.cpu_count(),
        "gpus": _gpus(root),
        "npus": _npus(root),
    }


@lru_cache(maxsize=1)
def _detected() -> dict[str, Any]:
    """Hardware does not change under a running core: read it once."""
    return detect()


def _devices(names: list[str], kind: str, accelerators: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One row per distinct device, marked when detection runs on it.

    ``accelerators`` is the live list from the detector. It also fills in a
    device this process cannot see (an NVIDIA card under Docker Desktop)."""
    rows = [{"name": n, "count": names.count(n), "in_use": False} for n in dict.fromkeys(names)]
    for acc in accelerators:
        if acc.get("kind") != kind:
            continue
        maker = str(acc.get("name") or "").split(" ")[0].lower()
        row = next((r for r in rows if maker and maker in r["name"].lower()), None)
        if row is None:
            row = {"name": acc.get("name"), "count": 1, "in_use": False}
            rows.append(row)
        row["in_use"] = True
    return rows


def describe(sample: dict[str, Any]) -> dict[str, Any]:
    """The hardware block of GET /system/resources for this sample."""
    hw = _detected()
    threads, cores = hw["threads"], hw["cores"]
    agent_threads = sample.get("cpu_count")
    if agent_threads and agent_threads != threads:
        # The agent counted the machine's CPUs and core sees a VM's share of
        # them, so core's physical count is the VM's too.
        threads, cores = agent_threads, None
    accelerators = sample.get("accelerators") or []
    return {
        "cpu_model": hw["cpu_model"],
        "cpu_cores": cores,
        "cpu_threads": threads,
        "gpus": _devices(hw["gpus"], "gpu", accelerators),
        "npus": _devices(hw["npus"], "npu", accelerators),
    }
